use std::{collections::HashSet, net::IpAddr, path::Path, time::Duration};

use axum::{Json, extract::State};
use rusqlite::{Connection, TransactionBehavior, params};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};

use crate::{ApiError, ApiResult, App, files::normalize_jar_name};

#[derive(Serialize)]
pub struct Server {
    pub ip: String,
    pub name: String,
    pub jars: Vec<Value>,
    pub status: Option<String>,
}

#[derive(Deserialize)]
pub struct ServerDraft {
    #[serde(default)]
    ip: String,
    #[serde(default)]
    old_ip: String,
    #[serde(default)]
    name: String,
    jars: Option<Vec<Value>>,
}

#[derive(Deserialize)]
pub struct ServerAddress {
    #[serde(default)]
    ip: String,
}

pub fn jar_name(value: &Value) -> Option<&str> {
    value
        .as_str()
        .or_else(|| value.get("name").and_then(Value::as_str))
}

fn normalize_ip(input: &str) -> Option<String> {
    let input = input.trim();
    let (address, scope) = match input.split_once('%') {
        Some((address, scope)) if !scope.is_empty() && !scope.contains('%') => {
            (address, Some(scope))
        }
        Some(_) => return None,
        None => (input, None),
    };
    match address.parse::<IpAddr>().ok()? {
        IpAddr::V4(ip) => scope.is_none().then(|| ip.to_string()),
        IpAddr::V6(ip) => {
            let mut normalized = if ip.to_ipv4_mapped().is_some() {
                let segments = ip.segments();
                format!("::ffff:{:x}:{:x}", segments[6], segments[7])
            } else {
                ip.to_string()
            };
            if let Some(scope) = scope {
                normalized.push('%');
                normalized.push_str(scope);
            }
            Some(normalized)
        }
    }
}

pub async fn query<T: Send + 'static>(
    app: App,
    action: impl FnOnce(&mut Connection) -> ApiResult<T> + Send + 'static,
) -> ApiResult<T> {
    tokio::task::spawn_blocking(move || {
        let mut connection =
            connect(&app.home.join("data/deploy.db")).map_err(ApiError::internal)?;
        action(&mut connection)
    })
    .await
    .map_err(ApiError::internal)?
}

fn connect(path: &Path) -> rusqlite::Result<Connection> {
    let connection = Connection::open(path)?;
    connection.busy_timeout(Duration::from_secs(5))?;
    connection.pragma_update(None, "foreign_keys", true)?;
    Ok(connection)
}

pub fn all_servers(connection: &Connection) -> ApiResult<Vec<Server>> {
    let mut statement = connection
        .prepare("SELECT ip, name, jars, status FROM servers ORDER BY ip")
        .map_err(ApiError::internal)?;
    let mut rows = statement.query([]).map_err(ApiError::internal)?;
    let mut servers = Vec::new();
    while let Some(row) = rows.next().map_err(ApiError::internal)? {
        let jars: String = row.get(2).map_err(ApiError::internal)?;
        servers.push(Server {
            ip: row.get(0).map_err(ApiError::internal)?,
            name: row.get(1).map_err(ApiError::internal)?,
            jars: serde_json::from_str(&jars).map_err(ApiError::internal)?,
            status: row.get(3).map_err(ApiError::internal)?,
        });
    }
    Ok(servers)
}

pub async fn servers(State(app): State<App>) -> ApiResult<Json<Vec<Server>>> {
    query(app, |conn| all_servers(conn)).await.map(Json)
}

pub async fn add_server(
    State(app): State<App>,
    Json(draft): Json<ServerDraft>,
) -> ApiResult<Json<Value>> {
    save_server(app, draft, false).await
}

pub async fn update_server(
    State(app): State<App>,
    Json(draft): Json<ServerDraft>,
) -> ApiResult<Json<Value>> {
    save_server(app, draft, true).await
}

async fn save_server(app: App, draft: ServerDraft, update: bool) -> ApiResult<Json<Value>> {
    let ip =
        normalize_ip(&draft.ip).ok_or_else(|| ApiError::bad_request("服务器地址必须是合法IP"))?;
    if update && draft.old_ip.is_empty() {
        return Err(ApiError::bad_request("服务器地址必须是合法IP"));
    }
    let jars = draft.jars.unwrap_or_default();
    let names = jars
        .iter()
        .map(|jar| {
            jar_name(jar)
                .map(normalize_jar_name)
                .ok_or_else(|| ApiError::bad_request("JAR配置缺少文件名"))
        })
        .collect::<ApiResult<HashSet<_>>>()?;
    let jars_json = serde_json::to_string(&jars).map_err(ApiError::internal)?;
    query(app, move |conn| {
        let tx = conn.transaction_with_behavior(TransactionBehavior::Immediate).map_err(ApiError::internal)?;
        let servers = all_servers(&tx)?;
        if update && !servers.iter().any(|server| server.ip == draft.old_ip) {
            return Err(ApiError::bad_request(format!("服务器 {} 不存在", draft.old_ip)));
        }
        let peers = servers.iter().filter(|server| !update || server.ip != draft.old_ip);
        if peers.clone().any(|server| server.ip == ip) {
            return Err(ApiError::bad_request(format!("服务器 {ip} 已存在")));
        }
        for server in peers {
            for name in server.jars.iter().filter_map(jar_name).map(normalize_jar_name) {
                if names.contains(&name) {
                    return Err(ApiError::bad_request(format!(
                        "{name} 已归属服务器 {}，一个JAR包只能归属一台服务器", server.ip
                    )));
                }
            }
        }
        let name = draft.name.trim();
        if update {
            tx.execute("UPDATE servers SET ip=?, name=?, jars=?, updated_at=datetime('now','localtime') WHERE ip=?",
                params![ip, name, jars_json, draft.old_ip])
        } else {
            tx.execute("INSERT INTO servers (ip, name, jars, updated_at) VALUES (?, ?, ?, datetime('now','localtime'))",
                params![ip, name, jars_json])
        }.map_err(ApiError::internal)?;
        tx.commit().map_err(ApiError::internal)?;
        Ok(Json(json!({"success": true})))
    }).await
}

pub async fn delete_server(
    State(app): State<App>,
    Json(address): Json<ServerAddress>,
) -> ApiResult<Json<Value>> {
    if address.ip.is_empty() {
        return Err(ApiError::bad_request("未指定服务器IP"));
    }
    query(app, move |conn| {
        let changed = conn
            .execute("DELETE FROM servers WHERE ip=?", [&address.ip])
            .map_err(ApiError::internal)?;
        if changed == 0 {
            return Err(ApiError::not_found(format!("服务器不存在: {}", address.ip)));
        }
        Ok(Json(json!({"success": true})))
    })
    .await
}

pub async fn history(State(app): State<App>) -> ApiResult<Json<Vec<Value>>> {
    query(app, |conn| {
        let mut stmt = conn
            .prepare(
                "SELECT id, servers, jars, success_count, fail_count, skip_count,
            duration_seconds, status, created_at FROM deploy_history ORDER BY id DESC LIMIT 50",
            )
            .map_err(ApiError::internal)?;
        let mut rows = stmt.query([]).map_err(ApiError::internal)?;
        let mut history = Vec::new();
        while let Some(row) = rows.next().map_err(ApiError::internal)? {
            let decode = |index| {
                let encoded: String = row.get(index).map_err(ApiError::internal)?;
                serde_json::from_str::<Value>(&encoded).map_err(ApiError::internal)
            };
            history.push(json!({
                "id": row.get::<_, i64>(0).map_err(ApiError::internal)?,
                "servers": decode(1)?,
                "jars": decode(2)?,
                "success_count": row.get::<_, Option<i64>>(3).map_err(ApiError::internal)?,
                "fail_count": row.get::<_, Option<i64>>(4).map_err(ApiError::internal)?,
                "skip_count": row.get::<_, Option<i64>>(5).map_err(ApiError::internal)?,
                "duration_seconds": row.get::<_, Option<i64>>(6).map_err(ApiError::internal)?,
                "status": row.get::<_, Option<String>>(7).map_err(ApiError::internal)?,
                "created_at": row.get::<_, Option<String>>(8).map_err(ApiError::internal)?,
            }));
        }
        Ok(Json(history))
    })
    .await
}

#[cfg(test)]
mod tests {
    use super::normalize_ip;

    #[test]
    fn ip_normalization_matches_python_storage_keys() {
        assert_eq!(
            normalize_ip(" ::FFFF:192.0.2.1 ").as_deref(),
            Some("::ffff:c000:201")
        );
        assert_eq!(
            normalize_ip("fe80:0::1%eth0").as_deref(),
            Some("fe80::1%eth0")
        );
        assert_eq!(normalize_ip("192.0.2.1%eth0"), None);
    }
}
