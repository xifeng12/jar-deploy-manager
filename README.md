# 部署管理平台（JAR + BeX5）

本地 Windows 部署工具，通过同一个 Flask/React 应用提供“JAR 后端”和“BeX5 更新”两个功能区。启动后自动打开 `http://127.0.0.1:5000`；各功能区的配置、日志、取消信号和定时任务独立。

## Windows 便携版

下载 `jar-deploy-manager-windows-x64-v0.1.0.zip`，解压后双击 `jar-deploy-manager.exe`。首次启动会在 EXE 同级目录创建 `data/`、`jars/`、`logs/`、`scheduled_tasks.json` 与 `known_hosts`；可用 `DEPLOY_HOME` 指定另一运行目录。

发布包不需要 Python。关闭控制台窗口会停止本地服务。

## 配置

在“JAR 设置”中选择直连或单级跳板机模式。目标服务器端口可单独配置，两个端点都默认使用账号密码，也可分别启用本地私钥路径和可选口令。

主机密钥策略默认“首次接受并记录”：首次连接写入应用 `known_hosts`，后续变化会被拒绝；“仅已知主机”只接受系统或应用 `known_hosts` 中已有的主机密钥。

Windows 密码和私钥口令用 DPAPI 加密。其他系统需要提供 Fernet 格式的 `DEPLOY_CONFIG_KEY`；缺少该密钥时应用拒绝保存秘密配置。

DPAPI 凭据不能直接迁移到其他 Windows 用户或计算机；提示无法解密时，请在当前用户下重新保存密码/私钥口令，不要将此错误当作网络超时。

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

## 从源码运行

```powershell
python -m pip install -r requirements.txt
npm ci
npm run build
python app.py
```

## 开发验证

```powershell
python -m pytest -q
npm run build
```

本仓库不包含运行数据、JAR、日志、私钥、密码或容器配置。

测试使用临时 `DEPLOY_HOME` 和模拟 SSH，不会访问实际部署服务器。`scripts/check_jar_selection.py`、`scripts/check_health_ui.py`、`scripts/check_bex5_ui.py` 可在已安装 Python Playwright/Chromium 的开发环境中检查构建后的界面；它们拦截所有请求，不启动真实部署。`scripts/check_bex5_http.py` 在临时运行目录启动本机随机端口，验证真实 HTTP、Socket.IO 命名空间隔离及取消流程，部署引擎使用模拟实现。

现有 `app.py` 与 PyInstaller 打包入口继续使用，静态资源仍由 `static/` 整体收集。新增 `bex5` 模块通过正常 Python 导入纳入分析，`requests` 已加入依赖。本次源码集成未重新发布便携 EXE；已有旧版 ZIP 不包含这些新功能。
