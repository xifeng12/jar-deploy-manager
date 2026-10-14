import logging
import threading
import uuid
from collections import deque
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path

from .engine import BeX5DeployService, RecoveryError
from .host_keys import UnknownHostKeyError, host_key_name, save_confirmed_key
from .storage import ConfigStore


MODE_NAMES = {1: "仅前端", 2: "仅模型", 3: "前端 + 模型", 4: "单文件", 0: "连接测试"}


class BusyError(RuntimeError):
    pass


class BeX5Runtime:
    def __init__(self, socketio, paths):
        self.socketio = socketio
        self.paths = paths
        self.upload_dir = paths.bex5 / "uploads"
        self.upload_dir.mkdir(parents=True, exist_ok=True)
        paths.bex5_logs.mkdir(parents=True, exist_ok=True)
        self.config = ConfigStore(paths.bex5 / "settings.json")
        self.lock = threading.RLock()
        self.logs = deque(maxlen=500)
        self.log_sequence = 0
        self.instance_id = uuid.uuid4().hex
        self.state = {"instance_id": self.instance_id, "status": "idle", "operation_id": None, "mode": None,
                      "revision": 0, "cancel_requested": False, "error": None, "host_key": None}
        self.pending_host_key = None
        self.file_logger = logging.Logger("bex5")
        self.log_handler = RotatingFileHandler(
            paths.bex5_logs / "bex5-deploy.log", maxBytes=10 * 1024 * 1024,
            backupCount=5, encoding="utf-8",
        )
        self.log_handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        self.file_logger.addHandler(self.log_handler)
        self.engine = BeX5DeployService(self, paths.bex5 / "known_hosts")

    def emit(self, event, data):
        if event == "log":
            with self.lock:
                self.log_sequence += 1
                data = {"id": self.log_sequence, "operation_id": self.state["operation_id"],
                        "message": data["message"], "level": data.get("status", "info")}
                self.logs.append(data)
                self.file_logger.log(
                    {"error": logging.ERROR, "warning": logging.WARNING}.get(data["level"], logging.INFO),
                    "[%s] %s", data["operation_id"] or "system", data["message"],
                )
        try:
            self.socketio.emit(event, data, namespace="/bex5")
        except Exception:
            self.file_logger.exception("发送 BeX5 状态失败")

    def status(self):
        with self.lock:
            return {**self.state, "logs": list(self.logs)}

    def save_config(self, data, importing=False, overwrite=False):
        with self.lock:
            if self.state["status"] == "running":
                raise BusyError("BeX5 任务运行中，请结束后再修改连接配置")
            if importing:
                saved = self.config.import_legacy(data, overwrite)
            else:
                saved = self.config.save(data)
            self.clear_host_key()
            return saved

    def clear_host_key(self):
        self.pending_host_key = None
        self.state.update(host_key=None, revision=self.state["revision"] + 1)

    def confirm_host_key(self, data):
        with self.lock:
            if self.state["status"] == "running":
                raise BusyError("BeX5 任务执行期间不能确认主机密钥")
            challenge = self.pending_host_key
            if (not isinstance(data, dict) or challenge is None
                    or data.get("operation_id") != self.state["operation_id"]
                    or data.get("fingerprint") != challenge.fingerprint
                    or host_key_name(self.config.load()) != challenge.hostname):
                raise ValueError("主机指纹确认已失效或不匹配，请重新测试连接")
            save_confirmed_key(self.engine.known_hosts, challenge)
            self.clear_host_key()
            self.engine.log(f"已确认 SSH 主机 {challenge.hostname} 的指纹 {challenge.fingerprint}；请重新测试连接")
            self.emit("operation_done", dict(self.state))

    def reserve(self, mode, task_id=None):
        with self.lock:
            if self.state["status"] == "running":
                raise BusyError("已有 BeX5 更新或连接测试正在执行")
            config = self.config.load()
            self.config.validate(config)
            self.engine.config = config.copy()
            self.engine.cancel_event.clear()
            self.pending_host_key = None
            self.logs.clear()
            self.state = {
                "instance_id": self.instance_id,
                "status": "running", "operation_id": uuid.uuid4().hex, "mode": mode,
                "scope": MODE_NAMES[mode], "revision": self.state["revision"] + 1,
                "cancel_requested": False, "error": None, "host_key": None, "scheduled_task_id": task_id,
                "started_at": datetime.now().isoformat(), "finished_at": None,
            }
            self.emit("operation_started", dict(self.state))
            return self.state["operation_id"]

    def finish(self, operation_id, status, error=None):
        with self.lock:
            if self.state["operation_id"] != operation_id:
                raise RuntimeError("BeX5 操作标识不匹配")
            self.state.update(status=status, error=error, finished_at=datetime.now().isoformat(),
                              revision=self.state["revision"] + 1)
            result = dict(self.state)
            self.emit("operation_done", result)
            return result

    def run(self, operation_id, mode, files, remote_paths=(), cleanup=False):
        status, error = "completed", None
        try:
            if self.engine.cancel_event.is_set():
                status = "cancelled"
            elif mode == 0:
                if not self.engine.test_connection():
                    raise RuntimeError("连接测试失败，请查看 BeX5 日志")
            elif mode == 1:
                self.engine.deploy_frontend_only(files["dist_zip"])
            elif mode == 2:
                self.engine.deploy_model_only(files["model_zip"])
            elif mode == 3:
                self.engine.deploy_full(files["dist_zip"], files["model_zip"])
            elif mode == 4:
                pairs = [(files[f"single_{index}"], path) for index, path in enumerate(remote_paths)]
                if not pairs or len(pairs) != len(files):
                    raise ValueError("单文件任务的文件与目标路径不匹配")
                self.engine.deploy_single_files(pairs)
            else:
                raise ValueError("无效的 BeX5 更新范围")
            if self.engine.cancel_event.is_set():
                status = "cancelled"
        except UnknownHostKeyError as exc:
            status = "cancelled" if self.engine.cancel_event.is_set() else "failed"
            error = str(exc)
            if status == "failed":
                with self.lock:
                    self.pending_host_key = exc
                    self.state["host_key"] = exc.public()
        except RecoveryError as exc:
            status, error = "failed", str(exc)
        except Exception as exc:
            status = "cancelled" if self.engine.cancel_event.is_set() else "failed"
            error = str(exc)
        finally:
            if error:
                self.engine.log(error, "warning" if status == "cancelled" else "error")
            if cleanup:
                self.remove_uploads(files)
        return self.finish(operation_id, status, error)

    def start(self, mode, files, remote_paths=()):
        operation_id = self.reserve(mode)
        try:
            worker = threading.Thread(
                target=self.run, args=(operation_id, mode, files, remote_paths),
                kwargs={"cleanup": True}, name=f"bex5-{operation_id}",
            )
            worker.start()
        except Exception:
            self.finish(operation_id, "failed", "无法启动 BeX5 任务")
            raise
        return operation_id

    def cancel(self):
        with self.lock:
            if self.state["status"] != "running":
                return False
            self.state.update(cancel_requested=True, revision=self.state["revision"] + 1)
            self.engine.cancel()
            self.emit("operation_started", dict(self.state))
            return True

    def remove_uploads(self, files):
        root = self.upload_dir.resolve()
        for key, value in list(files.items()):
            path = Path(value).resolve()
            if not path.is_relative_to(root):
                self.engine.log("拒绝清理 BeX5 上传目录之外的文件", "error")
                continue
            try:
                path.unlink(missing_ok=True)
                files.pop(key, None)
            except OSError as exc:
                self.engine.log(f"临时文件清理失败: {path.name}: {exc}", "warning")

    def close(self):
        self.log_handler.close()
