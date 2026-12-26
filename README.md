# 部署管理平台（JAR + BeX5）

本地部署工具，提供“JAR 后端”和“BeX5 更新”两个功能区。程序优先使用 `http://127.0.0.1:18527`。如果端口已被占用，系统会分配空闲端口。程序会在控制台显示实际地址，并自动在浏览器中打开。各功能区的配置、日志、取消信号和定时任务独立。

## 启动 WSL 版

- Windows 双击 `F:\agent2\projects\deploy\start.bat`。脚本启动 Ubuntu-24.04 中的 `/home/deploy/start.sh` 并打开浏览器。
- 同一运行目录下再次双击 `start.bat`，已有实例会用实际监听地址打开浏览器。即使端口自动切换，也不会重复启动服务或定时任务。
- WSL 中运行 `cd /home/deploy && ./start.sh`。加上 `--no-browser` 可关闭自动打开浏览器的功能，`start.bat` 也支持此参数。按 Ctrl+C 结束服务。
- WSL 版由 Rust（Axum）提供 HTTP 入口、静态资源、服务器登记、JAR 文件管理、本地日志和部署历史。SSH、JAR 部署与回滚、BeX5、定时任务和 Socket.IO 由同一进程树内的 Python 服务处理。
- `DEPLOY_HOME` 指定运行数据目录，默认使用项目目录。`DEPLOY_PORT` 可指定首选端口，被占用时同样自动切换。复制现有运行数据时，同时复制 `data/.config-key`，它用于解密 WSL 凭据。

## Windows 便携版

下载 [Windows x64 便携包](https://github.com/xifeng12/jar-deploy-manager/releases/download/v0.2.2/jar-deploy-manager-windows-x64-v0.2.2.zip)，完整解压到 Windows 本地磁盘，双击 `jar-deploy-manager.exe`。首次启动会在 EXE 同级目录创建 `data/`、`jars/`、`logs/`、`scheduled_tasks.json` 与 `known_hosts`；可用 `DEPLOY_HOME` 指定另一运行目录。

同一 Windows 会话中，使用同一运行目录再次启动 EXE 时，原进程会在浏览器中打开它实际监听的地址。传入 `--no-browser` 时不打开页面。选择不同的 `DEPLOY_HOME` 可以同时运行独立实例。关闭原控制台窗口会停止本地服务。

无需安装 Python、WSL 或系统级 rsync。升级前请关闭旧版并备份运行目录，完整更新 EXE 和 `_internal` 文件夹。请勿将 SQLite 运行数据放在 WSL 共享路径上，以免发生文件锁错误。

## 配置

在“JAR 设置”中选择直连或单级跳板机模式。目标服务器端口可单独配置，两个端点都默认使用账号密码，也可分别启用本地私钥路径和可选口令。

主机密钥策略默认“首次接受并记录”：首次连接写入应用 `known_hosts`，后续变化会被拒绝；“仅已知主机”只接受系统或应用 `known_hosts` 中已有的主机密钥。

Windows 便携版使用 DPAPI 加密密码和私钥口令。WSL 启动脚本从 `data/.config-key` 加载 Fernet 密钥，也可通过 `DEPLOY_CONFIG_KEY` 显式提供同一密钥。新运行目录首次启动时会生成密钥。

从 Windows 迁移已有数据时，先把 SQLite 一致性备份和 BeX5 配置复制到 WSL，再在原 Windows 用户的 WSL 中运行 `.venv/bin/python scripts/migrate_windows_credentials.py`。脚本将 WSL 副本中的 DPAPI 凭据转换为 Fernet。如果原 Windows 用户无法解密相应凭据，请在 WSL 应用的设置页重新保存。

## JAR 增量上传和耗时日志

手动部署、定时部署和后台预上传共用同一上传流程。首次部署直接全量上传。后续更新在目标机可用 `rsync` 时优先增量传输。直连和跳板机均支持，跳板机无需安装 rsync。

- Windows x64 便携版内置 [rsync-windows](https://github.com/nuket/rsync-windows/tree/v3.5.0-gdeeda96f)，使用已认证的 SSH 连接。客户端缺失、增量传输失败或文件大小不符时自动回退到 SFTP 全量上传。
- WSL/Linux 使用本机的 rsync 和 OpenSSH 8.4+，增量上传失败时依次尝试 SSH 直传和 SFTP。

增量上传以已校验备份的独立副本为基础。请在目标目录为临时副本和 rsync 生成的新文件预留空间，另计备份。程序不会直接对正式 JAR 或备份运行 rsync。

部署日志记录连接、预检、备份、上传、校验、替换、重启脚本、进程验证、部署间隔和总耗时。rsync 的新传和复用字节数按文件内容计算，不含协议开销。上传合计包含准备和失败回退时间。多机并发和后台预上传会使部分阶段重叠，整体耗时以日志中的“总耗时”为准。

## 部署安全边界

每个 JAR 只能归属一台服务器。部署、重启和回滚互斥执行；停止请求会等当前单项完成或恢复后结束，不代表已立即停止远端命令。

已有 JAR 必须备份并校验成功后才允许替换。上传先写同目录临时文件，再通过 SFTP 原子重命名替换，服务器必须支持 OpenSSH 的 `posix-rename` 扩展。重启要求脚本返回零且检测到新的存活 JAR 进程；这不是应用接口健康检查。

启动失败会尝试从保留的备份恢复并验证重启；断网、磁盘或权限错误可能阻止自动恢复，应根据日志手动检查。首次部署没有旧版本可恢复。进程中断后的运行中定时任务标记为“已中断”，不会自动重放。

## BeX5 使用与迁移

切换到“BeX5 更新”，打开“BeX5 设置”保存单服务器连接配置，点击“测试已保存的连接”。首次连接若主机尚未登记，页面会显示 SSH 主机名、算法与 SHA256 指纹；通过服务器管理员等可信渠道核对后，点击“确认并信任此主机”，再重新测试连接。确认只记录密钥，不会自动部署。BeX5 继续使用旧工具的远端目录 `/home/Bex5_v3.9` 和清缓存地址约定；系统已知主机和 `DEPLOY_HOME/data/bex5/known_hosts` 中已确认的密钥均可使用，密钥变化时仍拒绝连接。BeX5 不继承 JAR 的首次接受策略。

- 压缩包表单只选 `dist.zip` 时更新前端，只选 `model.zip` 时更新模型，同时选择时执行全量流程。提交前显示本次范围，立即更新和定时任务共用校验。
- 单文件更新支持多个文件和各自的相对目标路径；沿用不停服、不备份、更新版本号并清缓存的流程。浏览器下载产生的数字后缀会被规范化，重复目标路径被拒绝。
- 清缓存请求直接访问约定的内网地址，不继承系统或环境变量中的 HTTP 代理；保留 30 秒超时和 HTTP 错误检查。
- BeX5 内部更新、连接测试与定时任务互斥；停止后会等待清理或恢复完成才解除占用。JAR 任务可独立执行。若两者操作同一远端服务，需自行协调执行时间。
- 设置中的“导入旧 BeX5 配置”只读取所选 `settings.json` 的连接字段。已有配置需要确认覆盖；旧 DPAPI 密码必须由原 Windows 用户解密，失败时不写入，需手动重新配置。
- 原 BeX5 工具保留，旧定时任务和上传文件不会迁移。请在新应用中重建任务；进程重启后，运行中的任务标记失败，过期任务不会重放。

BeX5 配置、上传文件、任务文件分别位于 `DEPLOY_HOME/data/bex5/settings.json`、`DEPLOY_HOME/data/bex5/uploads/`、`DEPLOY_HOME/data/bex5/scheduled_tasks.json`，日志位于 `DEPLOY_HOME/logs/bex5/`。JAR 的原有数据位置保持不变。BeX5 接口统一为 `/api/bex5`，实时事件使用 `/bex5` Socket.IO 命名空间，只允许本机访问和主应用的来源端口。

## 在 WSL 构建

安装 Python 3.12、Node.js 及 Rust 工具链后运行以下命令。

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
npm ci
npm run build
cargo build --release --locked
./start.sh
```

## 开发验证

```bash
.venv/bin/python -m pip install pytest playwright
.venv/bin/python -m pytest -q
cargo test --locked
npm run build
```

`data/`、`jars/`、`logs/` 和 `known_hosts` 是本地运行数据。

测试使用临时 `DEPLOY_HOME` 和模拟 SSH，不会访问实际部署服务器。`scripts/check_jar_selection.py`、`scripts/check_health_ui.py`、`scripts/check_bex5_ui.py` 可在已安装 Python Playwright/Chromium 的开发环境中检查构建后的界面；它们拦截所有请求，不启动真实部署。`scripts/check_bex5_http.py` 在临时运行目录启动本机随机端口，验证真实 HTTP、Socket.IO 命名空间隔离及取消流程，部署引擎使用模拟实现。

Windows 便携版项目的 PyInstaller 入口为 `app.py`，打包脚本位于 `scripts/build_windows.ps1`。打包时会从上游下载固定版本的 rsync x64 压缩包并校验 SHA-256，离线构建时可用 `RSYNC_WINDOWS_ARCHIVE` 指定同一压缩包。随附客户端的许可证和源码地址见 `_internal/rsync/COPYING.txt` 与 `_internal/rsync/SOURCE.txt`。
