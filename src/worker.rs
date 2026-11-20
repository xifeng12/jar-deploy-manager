use std::{net::Ipv4Addr, path::Path, process::Stdio, time::Duration};

use anyhow::{Context, Result, ensure};
use axum::{
    body::Body,
    extract::Request,
    http::{HeaderMap, HeaderName, HeaderValue, StatusCode, Uri, header},
    response::Response,
};
use hyper_util::{
    client::legacy::{Client, connect::HttpConnector},
    rt::{TokioExecutor, TokioIo},
};
use tokio::{
    io::{AsyncBufReadExt, BufReader, copy_bidirectional},
    process::{Child, Command},
    time::timeout,
};
use uuid::Uuid;

use crate::{ApiError, ApiResult};

const WORKER_TOKEN: &str = "x-deploy-worker-token";

#[derive(Clone)]
pub struct Backend {
    client: Client<HttpConnector, Body>,
    port: u16,
    token: HeaderValue,
}

pub async fn start(root: &Path, home: &Path, public_port: u16) -> Result<(Backend, Child)> {
    let python = std::env::var_os("DEPLOY_PYTHON")
        .map(std::path::PathBuf::from)
        .unwrap_or_else(|| root.join(".venv/bin/python"));
    let token = Uuid::new_v4().simple().to_string();
    let mut child = Command::new(&python)
        .arg(root.join("scripts/deployment_worker.py"))
        .current_dir(root)
        .env("DEPLOY_HOME", home)
        .env("DEPLOY_PUBLIC_PORT", public_port.to_string())
        .env("DEPLOY_WORKER_TOKEN", &token)
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .kill_on_drop(true)
        .spawn()
        .with_context(|| format!("Cannot start Python worker using {}", python.display()))?;
    let stdout = child.stdout.take().context("No worker output pipe")?;
    let mut lines = BufReader::new(stdout).lines();
    let port = timeout(Duration::from_secs(30), async {
        while let Some(line) = lines.next_line().await? {
            if let Some(port) = line.strip_prefix("DEPLOY_WORKER_READY=") {
                return port.parse::<u16>().context("Invalid worker port");
            }
            eprintln!("{line}");
        }
        anyhow::bail!("Worker stopped before announcing its port")
    })
    .await
    .context("Deployment worker startup timed out")??;
    ensure!(port > 0, "Invalid worker port");
    tokio::spawn(async move {
        while let Ok(Some(line)) = lines.next_line().await {
            eprintln!("{line}");
        }
    });
    let client = Client::builder(TokioExecutor::new()).build_http();
    Ok((
        Backend {
            client,
            port,
            token: HeaderValue::from_str(&token)?,
        },
        child,
    ))
}

fn remove_hop_headers(headers: &mut HeaderMap) {
    let names: Vec<HeaderName> = headers
        .get_all(header::CONNECTION)
        .iter()
        .filter_map(|value| value.to_str().ok())
        .flat_map(|value| value.split(','))
        .filter_map(|name| HeaderName::from_bytes(name.trim().as_bytes()).ok())
        .collect();
    for name in names {
        headers.remove(name);
    }
    for name in [
        "connection",
        "upgrade",
        "proxy-connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailer",
        "transfer-encoding",
    ] {
        headers.remove(name);
    }
}

fn websocket_headers(headers: &mut HeaderMap) {
    headers.insert(header::CONNECTION, HeaderValue::from_static("upgrade"));
    headers.insert(header::UPGRADE, HeaderValue::from_static("websocket"));
}

pub async fn proxy(backend: Backend, mut request: Request) -> ApiResult<Response> {
    let path = request.uri().path();
    let socket = matches!(path, "/socket.io" | "/socket.io/");
    let worker_api = matches!(
        path,
        "/api/config"
            | "/api/discover-jars"
            | "/api/deploy"
            | "/api/deploy/status"
            | "/api/deploy/cancel"
            | "/api/test-connection"
            | "/api/rollback"
            | "/api/restart"
            | "/api/browse-dir"
            | "/api/list-log-files"
            | "/api/download-logs"
            | "/api/scheduled-tasks"
    ) || path.starts_with("/api/scheduled-tasks/")
        || path.starts_with("/api/bex5/");
    if !socket && !worker_api {
        return Err(ApiError::not_found("接口不存在"));
    }
    let websocket = socket
        && request
            .headers()
            .get(header::UPGRADE)
            .is_some_and(|value| value.as_bytes().eq_ignore_ascii_case(b"websocket"));
    let client_upgrade = websocket.then(|| hyper::upgrade::on(&mut request));
    let path_and_query = request.uri().path_and_query().map_or("/", |pq| pq.as_str());
    let uri = Uri::builder()
        .scheme("http")
        .authority(format!("{}:{}", Ipv4Addr::LOCALHOST, backend.port))
        .path_and_query(path_and_query)
        .build()
        .map_err(ApiError::internal)?;
    *request.uri_mut() = uri;
    let headers = request.headers_mut();
    remove_hop_headers(headers);
    headers.remove(header::HOST);
    headers.remove("forwarded");
    headers.remove("x-forwarded-for");
    headers.remove("x-forwarded-host");
    headers.remove("x-forwarded-proto");
    headers.insert(WORKER_TOKEN, backend.token);
    if websocket {
        websocket_headers(headers);
    }

    let mut response = backend.client.request(request).await.map_err(|error| {
        eprintln!("Deployment worker request failed: {error}");
        ApiError(StatusCode::BAD_GATEWAY, "部署服务暂时不可用".into())
    })?;
    remove_hop_headers(response.headers_mut());
    if response.status() == StatusCode::SWITCHING_PROTOCOLS {
        let client_upgrade = client_upgrade
            .ok_or_else(|| ApiError(StatusCode::BAD_GATEWAY, "实时连接升级失败".into()))?;
        let worker_upgrade = hyper::upgrade::on(&mut response);
        websocket_headers(response.headers_mut());
        tokio::spawn(async move {
            if let Ok((client, worker)) = tokio::try_join!(client_upgrade, worker_upgrade) {
                let _ =
                    copy_bidirectional(&mut TokioIo::new(client), &mut TokioIo::new(worker)).await;
            }
        });
    }
    Ok(response.map(Body::new))
}
