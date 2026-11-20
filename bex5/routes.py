import atexit
import ipaddress
import json
import os
import posixpath
import uuid
import zipfile
from datetime import datetime
from urllib.parse import urlsplit

from flask import Blueprint, abort, current_app, jsonify, request
from werkzeug.exceptions import BadRequest, RequestEntityTooLarge
from werkzeug.utils import secure_filename

from crypto_utils import SecretEncryptionError
from runtime_paths import get_runtime_paths
from .engine import normalize_single_path
from .scheduler import ScheduleTaskManager
from .service import BeX5Runtime, BusyError


def is_loopback(value):
    if value == "localhost":
        return True
    try:
        return ipaddress.ip_address(value or "").is_loopback
    except ValueError:
        return False


def allowed_origin(origin):
    if not origin:
        return True
    try:
        parsed = urlsplit(origin)
        return (parsed.scheme == "http" and is_loopback(parsed.hostname)
                and parsed.port in (int(os.environ.get("DEPLOY_PUBLIC_PORT", "5000")), 5173) and not parsed.username and not parsed.password)
    except ValueError:
        return False


def single_remote_paths(base, values):
    base = base.strip().replace("\\", "/").rstrip("/")
    if not base.startswith("/") or "\x00" in base or ".." in base.split("/"):
        raise ValueError("请输入有效的绝对模型根路径")
    result = []
    for value in values:
        if not isinstance(value, str):
            raise ValueError("文件目标路径格式错误")
        relative = value.strip().replace("\\", "/")
        if (not relative or relative.startswith("/") or relative.endswith("/")
                or ".." in relative.split("/") or "\x00" in relative or ":" in relative):
            raise ValueError("目标路径必须是模型根路径下的相对文件路径，不能包含 ..")
        relative = posixpath.normpath(relative)
        if relative == ".":
            raise ValueError("目标路径必须包含文件名")
        result.append(normalize_single_path(posixpath.join(posixpath.normpath(base), relative)))
    if len(result) != len(set(result)):
        raise ValueError("多个文件不能使用相同的目标路径")
    return result


def prepare_uploads(service, kind):
    uploads, remote_paths = [], []
    if kind == "archive":
        for key in ("dist_zip", "model_zip"):
            upload = request.files.get(key)
            if upload and upload.filename:
                if not upload.filename.lower().endswith(".zip"):
                    raise ValueError("前端和模型压缩包必须是 ZIP 文件")
                uploads.append((key, upload))
        if not uploads:
            raise ValueError("请至少选择一个前端或模型 ZIP 包")
        mode = 3 if len(uploads) == 2 else (1 if uploads[0][0] == "dist_zip" else 2)
    elif kind == "single":
        files = request.files.getlist("files")
        try:
            relative_paths = json.loads(request.form.get("rel_paths", "[]"))
        except json.JSONDecodeError:
            raise ValueError("目标路径格式错误") from None
        if not files or not isinstance(relative_paths, list) or len(files) != len(relative_paths):
            raise ValueError("请选择文件，并为每个文件填写对应的目标路径")
        remote_paths = single_remote_paths(request.form.get("base_path", ""), relative_paths)
        uploads = [(f"single_{index}", upload) for index, upload in enumerate(files)]
        mode = 4
    else:
        raise ValueError("无效的更新类型")

    names = [secure_filename(upload.filename or "") for _, upload in uploads]
    if not all(names):
        raise ValueError("文件名无效，请重新选择文件")
    saved = {}
    try:
        for (key, upload), name in zip(uploads, names):
            path = service.upload_dir / f"{uuid.uuid4().hex}_{name}"
            saved[key] = str(path)
            upload.save(path)
            if kind == "archive" and not zipfile.is_zipfile(path):
                raise ValueError("文件不是有效的 ZIP 压缩包")
        return mode, saved, remote_paths
    except Exception:
        service.remove_uploads(saved)
        raise


def register_bex5(app, socketio, recover=True):
    service = BeX5Runtime(socketio, get_runtime_paths())
    manager = ScheduleTaskManager(service)
    bp = Blueprint("bex5", __name__, url_prefix="/api/bex5")

    @bp.before_request
    def restrict_control_plane():
        if not is_loopback(request.remote_addr):
            abort(403)
        if request.method not in ("GET", "HEAD", "OPTIONS") and not allowed_origin(request.headers.get("Origin")):
            abort(403)
        if request.content_length and request.content_length > 1024 * 1024 * 1024:
            raise RequestEntityTooLarge()

    @bp.errorhandler(ValueError)
    @bp.errorhandler(SecretEncryptionError)
    @bp.errorhandler(BadRequest)
    def invalid_request(error):
        message = "请求格式错误" if isinstance(error, BadRequest) else str(error)
        return jsonify(success=False, error=message), 400

    @bp.errorhandler(BusyError)
    def busy(error):
        return jsonify(success=False, error=str(error), operation_status=service.status()), 409

    @bp.errorhandler(OSError)
    def storage_error(error):
        current_app.logger.exception("BeX5 文件操作失败")
        return jsonify(success=False, error="本地文件读写失败，请检查运行目录和日志"), 500

    @bp.errorhandler(RuntimeError)
    def operation_error(error):
        current_app.logger.exception("无法提交 BeX5 操作")
        return jsonify(success=False, error="无法提交 BeX5 操作，请查看日志"), 500

    @bp.errorhandler(RequestEntityTooLarge)
    def too_large(error):
        return jsonify(success=False, error="上传内容不能超过 1 GiB"), 413

    @bp.route("/config", methods=["GET", "POST"])
    def config():
        if request.method == "GET":
            return jsonify(service.config.public())
        data = request.get_json()
        return jsonify(success=True, config=service.save_config(data))

    @bp.post("/config/import")
    def import_config():
        upload = request.files.get("file")
        if not upload or not upload.filename:
            raise ValueError("请选择旧 BeX5 settings.json")
        payload = upload.read(65537)
        if len(payload) > 65536:
            raise ValueError("配置文件不能超过 64 KiB")
        try:
            data = json.loads(payload.decode("utf-8-sig"))
        except (UnicodeError, json.JSONDecodeError):
            raise ValueError("配置文件不是有效的 UTF-8 JSON") from None
        try:
            saved = service.save_config(data, importing=True, overwrite=request.form.get("overwrite") == "true")
        except FileExistsError as error:
            return jsonify(success=False, error=str(error), needs_confirmation=True), 409
        return jsonify(success=True, config=saved, msg="连接配置已导入；旧定时任务需手动重建")

    def start_upload(kind):
        mode, files, remote_paths = prepare_uploads(service, kind)
        try:
            operation_id = service.start(mode, files, remote_paths)
        except Exception:
            service.remove_uploads(files)
            raise
        return jsonify(success=True, operation_id=operation_id, msg="BeX5 更新已开始"), 202

    @bp.post("/deploy")
    def deploy():
        return start_upload("archive")

    @bp.post("/deploy/single")
    def deploy_single():
        return start_upload("single")

    @bp.get("/status")
    def status():
        return jsonify(service.status())

    @bp.post("/cancel")
    def cancel():
        cancelled = service.cancel()
        return jsonify(success=True, msg="已请求停止 BeX5 更新，正在等待清理或恢复" if cancelled else "当前没有运行中的 BeX5 任务")

    @bp.post("/test-connection")
    def test_connection():
        return jsonify(success=True, operation_id=service.start(0, {}), msg="正在测试 BeX5 连接"), 202

    @bp.post("/host-key/confirm")
    def confirm_host_key():
        service.confirm_host_key(request.get_json())
        return jsonify(success=True, msg="主机指纹已保存，请重新测试连接后再执行更新")

    @bp.route("/scheduled-tasks", methods=["GET", "POST"])
    def scheduled_tasks():
        if request.method == "GET":
            return jsonify(manager.get_tasks())
        scheduled_at = request.form.get("scheduled_at", "")
        if manager.parse_time(scheduled_at) <= datetime.now():
            raise ValueError("执行时间必须晚于当前时间")
        mode, files, remote_paths = prepare_uploads(service, request.form.get("kind", "archive"))
        try:
            task_id = manager.create_task(mode, request.form.get("name", "").strip(), files, remote_paths, scheduled_at)
        except Exception:
            service.remove_uploads(files)
            raise
        return jsonify(success=True, task_id=task_id), 201

    @bp.post("/scheduled-tasks/<task_id>/cancel")
    def cancel_task(task_id):
        try:
            manager.cancel_task(task_id)
        except KeyError:
            return jsonify(success=False, error="任务不存在"), 404
        return jsonify(success=True)

    @bp.delete("/scheduled-tasks/<task_id>")
    def delete_task(task_id):
        try:
            manager.delete_task(task_id)
        except KeyError:
            return jsonify(success=False, error="任务不存在"), 404
        return jsonify(success=True)

    @socketio.on("connect", namespace="/bex5")
    def connect(auth=None):
        return is_loopback(request.remote_addr) and allowed_origin(request.headers.get("Origin"))

    app.register_blueprint(bp)
    app.extensions["bex5"] = service
    app.extensions["bex5_scheduler"] = manager
    if recover:
        try:
            manager.recover()
        except (OSError, ValueError, KeyError, TypeError) as error:
            service.engine.log(f'BeX5 定时任务恢复失败，原任务文件已保留: {error}', 'error')
    atexit.register(manager.close)
    atexit.register(service.close)
    return service, manager
