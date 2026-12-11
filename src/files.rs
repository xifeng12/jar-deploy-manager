use std::{collections::HashMap, path::Path as FsPath, sync::LazyLock, time::UNIX_EPOCH};

use axum::{
    Json,
    body::Body,
    extract::{Multipart, Path, Query, Request, State},
    http::{HeaderValue, header},
    response::{IntoResponse, Response},
};
use regex::Regex;
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use tokio::{
    fs,
    io::{AsyncWriteExt, BufWriter},
};
use tower_http::services::ServeFile;
use unicode_normalization::UnicodeNormalization;

use crate::{ApiError, ApiResult, App, database};

static COPY_SUFFIX: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"(?i)(?:\s*\(\d+\))+(\.jar)\z").expect("valid JAR copy suffix regex")
});

pub fn normalize_jar_name(name: &str) -> String {
    let normalized: String = name.nfkc().collect();
    let basename = normalized
        .rsplit(['/', '\\'])
        .next()
        .unwrap_or_default()
        .trim();
    COPY_SUFFIX.replace(basename, "$1").into_owned()
}

fn is_jar(name: &str) -> bool {
    name.to_lowercase().ends_with(".jar")
}

fn is_filename(name: &str) -> bool {
    !name.is_empty() && name != "." && name != ".." && !name.contains(['/', '\\', '\0'])
}

fn jar_core(name: &str, config: &HashMap<String, String>) -> Vec<String> {
    let setting = |name, default| config.get(name).map_or(default, String::as_str);
    let jar_prefix = setting("jar_prefix", "land-");
    let jar_suffix = setting("jar_suffix", "-biz.jar");
    let script_prefix = setting("script_prefix", "shell-");
    let script_suffix = setting("script_suffix", ".sh");
    let name = normalize_jar_name(name);
    let name = name
        .strip_prefix(jar_prefix)
        .or_else(|| name.strip_prefix(script_prefix))
        .unwrap_or(&name);
    let name = [jar_suffix, script_suffix, ".jar"]
        .into_iter()
        .find_map(|suffix| {
            if suffix.is_empty() {
                Some("")
            } else {
                name.strip_suffix(suffix)
            }
        })
        .unwrap_or(name);
    name.split(['-', '.'])
        .filter(|part| !part.is_empty())
        .map(str::to_lowercase)
        .collect()
}

async fn resolve_jar_name(app: App, upload: String) -> ApiResult<String> {
    database::query(app, move |conn| {
        let mut settings = conn
            .prepare("SELECT key, value FROM settings")
            .map_err(ApiError::internal)?;
        let config = settings
            .query_map([], |row| Ok((row.get(0)?, row.get(1)?)))
            .map_err(ApiError::internal)?
            .collect::<rusqlite::Result<HashMap<String, String>>>()
            .map_err(ApiError::internal)?;
        let target = jar_core(&normalize_jar_name(&upload), &config);
        let mut candidates = database::all_servers(conn)?
            .into_iter()
            .flat_map(|server| server.jars)
            .filter_map(|jar| database::jar_name(&jar).map(str::to_owned))
            .filter(|name| is_filename(name) && is_jar(name) && jar_core(name, &config) == target)
            .collect::<Vec<_>>();
        candidates.sort_unstable();
        candidates.dedup();
        if candidates.len() == 1 {
            return Ok(candidates.remove(0));
        }
        Err(ApiError::bad_request("JAR名称未在服务器配置中唯一匹配"))
    })
    .await
}

#[derive(Serialize)]
pub struct Jar {
    name: String,
    size: u64,
    modified: f64,
}

pub async fn jars(State(app): State<App>) -> ApiResult<Json<Vec<Jar>>> {
    let mut entries = fs::read_dir(app.home.join("jars"))
        .await
        .map_err(ApiError::internal)?;
    let mut jars = Vec::new();
    while let Some(entry) = entries.next_entry().await.map_err(ApiError::internal)? {
        let name = entry.file_name().to_string_lossy().into_owned();
        if !is_jar(&name)
            || !entry
                .file_type()
                .await
                .map_err(ApiError::internal)?
                .is_file()
        {
            continue;
        }
        let metadata = entry.metadata().await.map_err(ApiError::internal)?;
        jars.push(Jar {
            name,
            size: metadata.len(),
            modified: modified_time(&metadata)?,
        });
    }
    Ok(Json(jars))
}

fn modified_time(metadata: &std::fs::Metadata) -> ApiResult<f64> {
    let modified = metadata.modified().map_err(ApiError::internal)?;
    Ok(match modified.duration_since(UNIX_EPOCH) {
        Ok(time) => time.as_secs_f64(),
        Err(error) => -error.duration().as_secs_f64(),
    })
}

pub async fn upload_jar(
    State(app): State<App>,
    mut multipart: Multipart,
) -> ApiResult<Json<Value>> {
    while let Some(mut field) = multipart
        .next_field()
        .await
        .map_err(|_| ApiError::bad_request("上传文件格式错误"))?
    {
        if field.name() != Some("file") {
            continue;
        }
        let uploaded = field
            .file_name()
            .filter(|name| !name.is_empty())
            .ok_or_else(|| ApiError::bad_request("No file selected"))?;
        if !is_jar(uploaded) {
            return Err(ApiError::bad_request("Only .jar files allowed"));
        }
        let name = resolve_jar_name(app.clone(), uploaded.to_owned()).await?;
        let directory = app.home.join("jars");
        let temporary = tempfile::NamedTempFile::new_in(&directory).map_err(ApiError::internal)?;
        let file = fs::File::from_std(temporary.reopen().map_err(ApiError::internal)?);
        let mut writer = BufWriter::with_capacity(512 * 1024, file);
        while let Some(bytes) = field
            .chunk()
            .await
            .map_err(|_| ApiError::bad_request("上传文件不完整"))?
        {
            writer.write_all(&bytes).await.map_err(ApiError::internal)?;
        }
        writer.flush().await.map_err(ApiError::internal)?;
        let file = writer.into_inner();
        file.sync_all().await.map_err(ApiError::internal)?;
        drop(file);
        temporary
            .persist(directory.join(&name))
            .map_err(ApiError::internal)?;
        return Ok(Json(json!({"success": true, "name": name})));
    }
    Err(ApiError::bad_request("No file provided"))
}

#[derive(Deserialize)]
pub struct JarQuery {
    filename: Option<String>,
}

pub async fn delete_jar_query(
    State(app): State<App>,
    Query(query): Query<JarQuery>,
    json: Option<Json<JarQuery>>,
) -> ApiResult<Json<Value>> {
    let name = query
        .filename
        .or_else(|| json.and_then(|Json(body)| body.filename))
        .unwrap_or_default();
    delete_jar(State(app), Path(name)).await
}

pub async fn delete_jar(
    State(app): State<App>,
    Path(name): Path<String>,
) -> ApiResult<Json<Value>> {
    if name.is_empty() {
        return Err(ApiError::bad_request("未指定文件名"));
    }
    if !is_filename(&name) {
        return Err(ApiError::bad_request("非法路径"));
    }
    if !is_jar(&name) {
        return Err(ApiError::bad_request("只能删除JAR文件"));
    }
    fs::remove_file(app.home.join("jars").join(&name))
        .await
        .map_err(|error| ApiError::file(error, &format!("文件不存在: {name}")))?;
    Ok(Json(json!({"success": true, "deleted": name})))
}

async fn require_regular_file(path: &FsPath, error_message: &str) -> ApiResult<()> {
    let metadata = fs::symlink_metadata(path)
        .await
        .map_err(|error| ApiError::file(error, error_message))?;
    if !metadata.is_file() {
        return Err(ApiError::not_found(error_message));
    }
    Ok(())
}

fn attachment_header(name: &str) -> ApiResult<HeaderValue> {
    let is_token = |b: u8| b.is_ascii_alphanumeric() || b"!#$%&'*+-.^`_|~".contains(&b);
    let ascii: String = name
        .nfkd()
        .filter(char::is_ascii)
        .filter(|c| !c.is_control())
        .collect();
    let ascii = if ascii.bytes().all(is_token) {
        ascii
    } else {
        format!("\"{}\"", ascii.replace('\\', "\\\\").replace('"', "\\\""))
    };
    let mut disposition = format!("attachment; filename={ascii}");
    if !name.is_ascii() {
        let encoded = name
            .bytes()
            .map(|b| {
                if is_token(b) && !b"%'*".contains(&b) {
                    (b as char).to_string()
                } else {
                    format!("%{b:02X}")
                }
            })
            .collect::<String>();
        disposition.push_str(&format!("; filename*=UTF-8''{encoded}"));
    }
    HeaderValue::from_str(&disposition).map_err(ApiError::internal)
}

pub async fn download_jar(
    State(app): State<App>,
    Path(name): Path<String>,
    request: Request,
) -> ApiResult<Response> {
    if !is_filename(&name) || !is_jar(&name) {
        return Err(ApiError::not_found("JAR文件不存在"));
    }
    let path = app.home.join("jars").join(&name);
    require_regular_file(&path, "JAR文件不存在").await?;
    let mut response = ServeFile::new(path)
        .try_call(request)
        .await
        .map_err(ApiError::internal)?
        .map(Body::new);
    if response.status().is_success() || response.status() == axum::http::StatusCode::NOT_MODIFIED {
        let headers = response.headers_mut();
        headers.insert(header::CONTENT_DISPOSITION, attachment_header(&name)?);
        headers.insert(header::CACHE_CONTROL, HeaderValue::from_static("no-cache"));
    }
    Ok(response)
}

pub async fn logs(State(app): State<App>) -> ApiResult<Json<Vec<String>>> {
    let mut entries = fs::read_dir(app.home.join("logs"))
        .await
        .map_err(ApiError::internal)?;
    let mut files = Vec::new();
    while let Some(entry) = entries.next_entry().await.map_err(ApiError::internal)? {
        let name = entry.file_name().to_string_lossy().into_owned();
        if name.ends_with(".log")
            && entry
                .file_type()
                .await
                .map_err(ApiError::internal)?
                .is_file()
        {
            let metadata = entry.metadata().await.map_err(ApiError::internal)?;
            files.push((modified_time(&metadata)?, name));
        }
    }
    files.sort_by(|a, b| b.0.total_cmp(&a.0));
    Ok(Json(files.into_iter().map(|(_, name)| name).collect()))
}

pub async fn view_log(State(app): State<App>, Path(name): Path<String>) -> ApiResult<Response> {
    use axum::http::StatusCode;
    use tokio::io::AsyncReadExt;
    let missing = || {
        (
            StatusCode::NOT_FOUND,
            Json(json!({"error": "Log file not found"})),
        )
            .into_response()
    };
    if !is_filename(&name) || !name.ends_with(".log") {
        return Ok(missing());
    }
    let path = app.home.join("logs").join(&name);
    match require_regular_file(&path, "Log file not found").await {
        Ok(()) => {}
        Err(error) if error.0 == StatusCode::NOT_FOUND => return Ok(missing()),
        Err(error) => return Err(error),
    };
    let mut file = fs::File::open(path).await.map_err(ApiError::internal)?;
    let mut content = String::new();
    file.read_to_string(&mut content)
        .await
        .map_err(ApiError::internal)?;
    Ok(Json(json!({"content": content.replace("\r\n", "\n").replace('\r', "\n")})).into_response())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn jar_normalization_preserves_legacy_case_and_strips_copies() {
        assert_eq!(
            normalize_jar_name(r"C:\\Downloads\\ｌａｎｄ-test （２）(3).JAR"),
            "land-test.JAR"
        );
        assert_eq!(normalize_jar_name("app (2).zip"), "app (2).zip");
        assert_eq!(
            normalize_jar_name("first(2).release.jar"),
            "first(2).release.jar"
        );
        assert_eq!(
            jar_core("land-Foo.Bar-biz.jar", &HashMap::new()),
            ["foo", "bar"]
        );
    }
}
