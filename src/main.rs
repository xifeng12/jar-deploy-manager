mod database;
mod files;
mod worker;

use std::{env, io, net::Ipv4Addr, path::PathBuf};

use anyhow::{Context, Result};
use axum::{
    Json, Router,
    body::Body,
    extract::{DefaultBodyLimit, Request, State},
    http::{StatusCode, header},
    middleware::{self, Next},
    response::{IntoResponse, Response},
    routing::{get, post},
};
use serde_json::json;
use tokio::net::{TcpListener, UnixDatagram};
use tower_http::{
    services::{ServeDir, ServeFile},
    set_header::SetResponseHeaderLayer,
};

#[derive(Clone)]
struct App {
    home: PathBuf,
    port: u16,
}

struct ApiError(StatusCode, String);
type ApiResult<T> = std::result::Result<T, ApiError>;

impl ApiError {
    fn bad_request(message: impl Into<String>) -> Self {
        Self(StatusCode::BAD_REQUEST, message.into())
    }

    fn not_found(message: impl Into<String>) -> Self {
        Self(StatusCode::NOT_FOUND, message.into())
    }

    fn internal(error: impl std::fmt::Display) -> Self {
        eprintln!("Local API error: {error}");
        Self(
            StatusCode::INTERNAL_SERVER_ERROR,
            "本地数据读写失败，请检查服务日志".into(),
        )
    }

    fn file(error: io::Error, message: &str) -> Self {
        if error.kind() == io::ErrorKind::NotFound {
            Self::not_found(message)
        } else {
            Self::internal(error)
        }
    }
}

impl IntoResponse for ApiError {
    fn into_response(self) -> Response {
        (self.0, Json(json!({ "success": false, "error": self.1 }))).into_response()
    }
}

#[tokio::main]
async fn main() -> Result<()> {
    let root = env::var_os("DEPLOY_ROOT")
        .map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from(env!("CARGO_MANIFEST_DIR")));
    let home = env::var_os("DEPLOY_HOME")
        .map(PathBuf::from)
        .unwrap_or_else(|| root.clone());
    let home = if home.is_absolute() {
        home
    } else {
        env::current_dir()?.join(home)
    };
    let port = env::var("DEPLOY_PORT")
        .unwrap_or_else(|_| "18527".into())
        .parse::<u16>()
        .context("DEPLOY_PORT must be a port number")?;
    let listener = match TcpListener::bind((Ipv4Addr::LOCALHOST, port)).await {
        Err(error) if port != 0 && error.kind() == io::ErrorKind::AddrInUse => {
            eprintln!("端口 {port} 已被占用，自动分配空闲端口");
            TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).await
        }
        result => result,
    }
    .context("Cannot listen on the loopback interface")?;
    let port = listener.local_addr()?.port();
    for (base, relative) in [(&home, "data"), (&home, "jars"), (&home, "logs")] {
        tokio::fs::create_dir_all(base.join(relative)).await?;
    }

    let (backend, mut child) = worker::start(&root, &home, port).await?;
    let app = router(App { home, port }, root, backend);
    let url = format!("http://127.0.0.1:{port}");
    if let Some(path) = env::var_os("DEPLOY_REOPEN_SOCKET") {
        let socket = UnixDatagram::bind(path).context("Cannot listen for browser requests")?;
        tokio::spawn(handle_reopen(socket, url.clone()));
    }
    println!("部署管理平台 {url}");
    if !env::args_os().skip(1).any(|arg| arg == "--no-browser") {
        tokio::spawn(open_browser(url));
    }
    let server = std::future::IntoFuture::into_future(
        axum::serve(listener, app).with_graceful_shutdown(shutdown_signal()),
    );
    tokio::select! {
        result = server => result.context("HTTP server stopped")?,
        status = child.wait() => anyhow::bail!("Deployment worker exited: {}", status?),
    }
    child.kill().await?;
    Ok(())
}

async fn handle_reopen(socket: UnixDatagram, url: String) {
    let mut message = [0; 16];
    while let Ok(size) = socket.recv(&mut message).await {
        if &message[..size] == b"open" {
            tokio::spawn(open_browser(url.clone()));
        }
    }
}

async fn open_browser(url: String) {
    use tokio::process::Command;
    let status = if env::var_os("WSL_DISTRO_NAME").is_some() {
        Command::new("rundll32.exe")
            .args(["url.dll,FileProtocolHandler", &url])
            .status()
            .await
    } else {
        Command::new("xdg-open").arg(&url).status().await
    };
    if !status.is_ok_and(|status| status.success()) {
        eprintln!("请在浏览器打开 {url}");
    }
}

fn router(app: App, root: PathBuf, backend: worker::Backend) -> Router {
    Router::new()
        .route_service("/", ServeFile::new(root.join("static/react/index.html")))
        .nest_service("/static", ServeDir::new(root.join("static")))
        .route(
            "/api/health",
            get(|| async { Json(json!({"status": "ok"})) }),
        )
        .route(
            "/api/servers",
            get(database::servers)
                .post(database::add_server)
                .put(database::update_server)
                .delete(database::delete_server),
        )
        .route("/api/deploy/history", get(database::history))
        .route(
            "/api/jars",
            get(files::jars)
                .delete(files::delete_jar_query)
                .merge(post(files::upload_jar).layer(DefaultBodyLimit::disable())),
        )
        .route(
            "/api/jars/{filename}",
            get(files::download_jar).delete(files::delete_jar),
        )
        .route("/api/logs", get(files::logs))
        .route("/api/logs/{filename}", get(files::view_log))
        .fallback(move |request: Request<Body>| {
            let backend = backend.clone();
            async move { worker::proxy(backend, request).await }
        })
        .layer(SetResponseHeaderLayer::if_not_present(
            header::CACHE_CONTROL,
            header::HeaderValue::from_static("no-store"),
        ))
        .layer(middleware::from_fn_with_state(app.clone(), local_requests))
        .with_state(app)
}

async fn local_requests(State(app): State<App>, req: Request, next: Next) -> Response {
    let hosts = [
        format!("127.0.0.1:{}", app.port),
        format!("localhost:{}", app.port),
    ];
    let host = req
        .headers()
        .get(header::HOST)
        .and_then(|h| h.to_str().ok());
    let origin = req.headers().get(header::ORIGIN);
    let allowed_origin = origin.is_none_or(|origin| {
        hosts
            .iter()
            .any(|host| origin == format!("http://{host}").as_str())
            || origin == "http://localhost:5173"
            || origin == "http://127.0.0.1:5173"
    });
    let same_site = req
        .headers()
        .get("sec-fetch-site")
        .is_none_or(|v| v != "cross-site");
    if !hosts.iter().any(|value| Some(value.as_str()) == host) || !allowed_origin || !same_site {
        return ApiError(StatusCode::FORBIDDEN, "只允许从本机部署管理页面访问".into())
            .into_response();
    }
    next.run(req).await
}

async fn shutdown_signal() {
    use tokio::signal::{self, unix};
    if let Ok(mut terminate) = unix::signal(unix::SignalKind::terminate()) {
        tokio::select! {
            _ = signal::ctrl_c() => {},
            _ = terminate.recv() => {},
        }
    } else {
        let _ = signal::ctrl_c().await;
    }
}
