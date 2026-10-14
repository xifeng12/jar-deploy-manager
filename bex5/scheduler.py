import threading
import uuid
from datetime import datetime

from .service import BusyError
from .storage import read_json, write_json


class ScheduleTaskManager:
    def __init__(self, service):
        self.service = service
        self.path = service.paths.bex5 / "scheduled_tasks.json"
        self.lock = threading.RLock()
        self.timers = {}

    def load(self):
        tasks = read_json(self.path, [])
        if not isinstance(tasks, list):
            raise ValueError("BeX5 定时任务文件格式错误")
        return tasks

    def get_tasks(self):
        with self.lock:
            return [{key: value for key, value in task.items() if key != "files"} for task in self.load()]

    @staticmethod
    def parse_time(value):
        try:
            result = datetime.fromisoformat(value)
        except (TypeError, ValueError):
            raise ValueError("请选择有效的执行日期和时间") from None
        if result.tzinfo is not None:
            raise ValueError("执行时间必须使用本机时间")
        return result

    def notify(self):
        self.service.emit("scheduled_task_update", {})

    def create_task(self, mode, name, files, remote_paths, scheduled_at):
        scheduled = self.parse_time(scheduled_at)
        if scheduled <= datetime.now():
            raise ValueError("执行时间必须晚于当前时间")
        self.service.config.validate(self.service.config.load())
        task = {
            "id": uuid.uuid4().hex, "mode": mode, "name": name,
            "files": files.copy(), "remote_paths": list(remote_paths),
            "scheduled_at": scheduled.isoformat(), "status": "pending",
            "created_at": datetime.now().isoformat(), "executed_at": None,
            "error": None, "result": None,
        }
        with self.lock:
            tasks = self.load()
            tasks.append(task)
            write_json(self.path, tasks)
            try:
                self.schedule(task["id"], (scheduled - datetime.now()).total_seconds())
            except Exception:
                tasks.remove(task)
                write_json(self.path, tasks)
                raise
        self.notify()
        return task["id"]

    def schedule(self, task_id, delay):
        previous = self.timers.pop(task_id, None)
        if previous:
            previous.cancel()
        timer = threading.Timer(max(0, delay), self.execute, args=(task_id,))
        timer.daemon = True
        self.timers[task_id] = timer
        timer.start()

    def cancel_task(self, task_id):
        with self.lock:
            tasks = self.load()
            task = next((item for item in tasks if item["id"] == task_id), None)
            if not task:
                raise KeyError(task_id)
            if task["status"] != "pending":
                raise BusyError("仅可取消等待中的任务；运行中的更新请使用停止按钮")
            timer = self.timers.pop(task_id, None)
            if timer:
                timer.cancel()
            task.update(status="cancelled", error="用户取消")
            write_json(self.path, tasks)
            self.service.remove_uploads(task["files"])
            write_json(self.path, tasks)
        self.notify()

    def delete_task(self, task_id):
        with self.lock:
            tasks = self.load()
            task = next((item for item in tasks if item["id"] == task_id), None)
            if not task:
                raise KeyError(task_id)
            if task["status"] in ("running", "pending"):
                raise BusyError("请先取消等待中的任务，或等待运行结束后再删除")
            self.service.remove_uploads(task["files"])
            tasks.remove(task)
            write_json(self.path, tasks)
        self.notify()

    def execute(self, task_id):
        operation_id = None
        try:
            with self.lock:
                self.timers.pop(task_id, None)
                tasks = self.load()
                task = next((item for item in tasks if item["id"] == task_id), None)
                if not task or task["status"] != "pending":
                    return
                try:
                    operation_id = self.service.reserve(task["mode"], task_id)
                except BusyError:
                    since = self.parse_time(task.setdefault("waiting_since", datetime.now().isoformat()))
                    if (datetime.now() - since).total_seconds() >= 300:
                        task.update(status="failed", error="等待 BeX5 任务结束超时（5 分钟）")
                    else:
                        self.schedule(task_id, 5)
                    write_json(self.path, tasks)
                    self.notify()
                    return
                task.update(status="running", executed_at=datetime.now().isoformat())
                write_json(self.path, tasks)
            self.notify()
            result = self.service.run(operation_id, task["mode"], task["files"], task["remote_paths"])
            with self.lock:
                tasks = self.load()
                stored = next(item for item in tasks if item["id"] == task_id)
                stored.update(status=result["status"], error=result.get("error"), result=result)
                write_json(self.path, tasks)
                if result["status"] in ("completed", "cancelled"):
                    self.service.remove_uploads(stored["files"])
                    write_json(self.path, tasks)
            self.notify()
        except Exception as exc:
            self.service.engine.log(f"BeX5 定时任务失败: {exc}", "error")
            if operation_id:
                current = self.service.status()
                if current["operation_id"] == operation_id and current["status"] == "running":
                    self.service.finish(operation_id, "failed", str(exc))
            with self.lock:
                tasks = self.load()
                task = next((item for item in tasks if item["id"] == task_id), None)
                if task:
                    task.update(status="failed", error=str(exc))
                    write_json(self.path, tasks)
            self.notify()

    def recover(self):
        with self.lock:
            tasks = self.load()
            pending = []
            changed = False
            for task in tasks:
                if task["status"] == "running":
                    task.update(status="failed", error="服务重启，执行中断；请检查服务器后重新创建任务")
                    changed = True
                elif task["status"] == "pending":
                    try:
                        delay = (self.parse_time(task["scheduled_at"]) - datetime.now()).total_seconds()
                    except ValueError:
                        delay = -1
                    if delay <= 0:
                        task.update(status="expired", error="服务重启，执行时间已过或格式无效")
                        self.service.remove_uploads(task["files"])
                        changed = True
                    else:
                        task.pop("waiting_since", None)
                        pending.append((task["id"], delay))
            if changed:
                write_json(self.path, tasks)
            for task_id, delay in pending:
                self.schedule(task_id, delay)

    def close(self):
        with self.lock:
            for timer in self.timers.values():
                timer.cancel()
            self.timers.clear()
