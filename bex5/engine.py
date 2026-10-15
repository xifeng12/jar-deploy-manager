import os
import re
import paramiko
import time
import requests
import logging
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from crypto_utils import decrypt
from runtime_paths import get_runtime_paths
from .host_keys import RequireHostKeyConfirmation, UnknownHostKeyError

logger = logging.getLogger(__name__)

BEX5_BASE = '/home/Bex5_v3.9'
TOMCAT_BIN = f'{BEX5_BASE}/apache-tomcat/bin'
TOMCAT_APPS = f'{BEX5_BASE}/apache-tomcat/webapps'
MODEL_DIR = f'{BEX5_BASE}/model'
COMPILE_DIR = f'{BEX5_BASE}/tools/compile'
SERVER_XML = f'{BEX5_BASE}/conf/server.xml'
CLEAR_CACHE_URL = 'http://172.17.160.48:18080/x5/UI2/clearCache?ui=/UI2'
SFTP_IO_TIMEOUT = 300


def normalize_single_path(remote_path):
    dirname, basename = remote_path.rsplit('/', 1)
    clean = re.sub(r'(?:\(\d+\))+(?=\.)', '', basename)
    return f'{dirname}/{clean}'


class RecoveryError(RuntimeError):
    pass



class BeX5DeployService:
    def __init__(self, socketio, known_hosts=None):
        self.socketio = socketio
        self.known_hosts = known_hosts if known_hosts is not None else get_runtime_paths().bex5 / 'known_hosts'
        self.config = {}
        self.cancel_event = threading.Event()
        self.deploy_lock = threading.Lock()
        self._ssh_lock = threading.Lock()
        self._active_ssh = set()
        self._ssh = None

    def cancel(self):
        """外部调用：终止当前部署"""
        self.cancel_event.set()
        self._close_all_ssh()
        self.log('⚠ 收到停止指令，正在中断...', 'warning')

    def _track_ssh(self, ssh, primary=False):
        with self._ssh_lock:
            self._active_ssh.add(ssh)
            if primary:
                self._ssh = ssh

    def _close_ssh(self, ssh):
        if not ssh:
            return
        with self._ssh_lock:
            self._active_ssh.discard(ssh)
            if self._ssh is ssh:
                self._ssh = None
        try:
            ssh.close()
        except Exception:
            pass

    def _close_all_ssh(self):
        with self._ssh_lock:
            clients = list(self._active_ssh)
            self._active_ssh.clear()
            self._ssh = None
        for ssh in clients:
            try:
                ssh.close()
            except Exception:
                pass

    def _is_cancelled(self):
        return self.cancel_event.is_set()

    def _check_cancel(self):
        if self._is_cancelled():
            self.log('✗ 操作已取消', 'warning')
            return True
        return False

    def log(self, msg, status='info'):
        logger.log({'error': logging.ERROR, 'warning': logging.WARNING}.get(status, logging.INFO), msg)
        self.socketio.emit('log', {'message': msg, 'status': status})

    def _get_creds(self):
        host = self.config.get('host', '')
        port = int(self.config.get('port', 22))
        user = self.config.get('user', 'root')
        pwd = self.config.get('password', '')
        if pwd and not pwd.startswith('********'):
            pwd = decrypt(pwd)
        return host, port, user, pwd

    def _ssh_connect(self, track=True):
        host, port, user, pwd = self._get_creds()
        ssh = paramiko.SSHClient()
        try:
            ssh.load_system_host_keys()
            if self.known_hosts.exists():
                ssh.load_host_keys(str(self.known_hosts))
            ssh.set_missing_host_key_policy(RequireHostKeyConfirmation())
            ssh.connect(host, port=port, username=user, password=pwd, timeout=30,
                        look_for_keys=False, allow_agent=False)
        except paramiko.BadHostKeyException as error:
            ssh.close()
            raise RuntimeError(f'SSH 主机 {host}:{port} 的密钥与已记录值不同，连接已拒绝。请核实服务器身份，不能直接重新信任。') from error
        except Exception:
            ssh.close()
            raise
        self._track_ssh(ssh, primary=track)
        return ssh

    def _ssh_exec(self, ssh, cmd, timeout=300, quiet=False):
        self.log(f'  $ {cmd}')
        start = time.time()
        stdin, stdout, stderr = ssh.exec_command(cmd, timeout=timeout)
        # 一次性读取全部输出（高效，不会有轮询延迟）
        out = stdout.read().decode(errors='replace').strip()
        err = stderr.read().decode(errors='replace').strip()
        code = stdout.channel.recv_exit_status()
        elapsed = int(time.time() - start)

        if quiet:
            # 静默模式：不逐行输出，只显示摘要
            out_lines = out.split('\n') if out else []
            err_lines = err.split('\n') if err else []
            noisy_lines = out_lines + err_lines
            if code != 0:
                for line in out_lines:
                    self.log(f'    {line}', 'error')
                for line in err_lines:
                    self.log(f'    [stderr] {line}', 'error')
                self.log(f'  ✗ 执行失败 ({elapsed}s, {len(noisy_lines)} 行, 退出码 {code})', 'error')
            else:
                for line in noisy_lines:
                    if any(kw in line.lower() for kw in ('error', 'fail', 'exception', 'warning')):
                        self.log(f'    {line}', 'warning')
                err_count = sum(1 for l in noisy_lines if 'error' in l.lower() or 'fail' in l.lower() or 'warning' in l.lower())
                self.log(f'  ✓ 完成 ({elapsed}s, {len(noisy_lines)} 行, {err_count} 处警告)')
        else:
            for line in out.split('\n'):
                if line.strip():
                    self.log(f'    {line}')
            for line in err.split('\n'):
                if line.strip():
                    self.log(f'    [stderr] {line}', 'warning')

        if code != 0:
            raise RuntimeError(f'命令执行失败 (退出码 {code}, 耗时 {elapsed}s)')
        return out

    def _sftp_put(self, ssh, local_path, remote_path):
        size = os.path.getsize(local_path)
        fname = os.path.basename(local_path)
        self.log(f'  ↑ 上传 {fname} ({size:,} bytes)')
        sftp = None
        try:
            sftp = ssh.open_sftp()
            try:
                sftp.get_channel().settimeout(SFTP_IO_TIMEOUT)
            except Exception:
                pass
            sftp.put(local_path, remote_path)
        finally:
            if sftp:
                try:
                    sftp.close()
                except Exception:
                    pass
        self.log(f'  ✓ 上传完成')

    def _sftp_put_with_new_ssh(self, local_path, remote_path, idx, total):
        ssh = None
        try:
            if self._is_cancelled():
                raise RuntimeError('操作已取消')
            ssh = self._ssh_connect(track=False)
            if self._is_cancelled():
                raise RuntimeError('操作已取消')
            self.log(f'  ↑ [{idx}/{total}] {os.path.basename(local_path)} -> {remote_path}')
            self._sftp_put(ssh, local_path, remote_path)
            return idx, remote_path
        finally:
            self._close_ssh(ssh)

    def _get_mtime_ts(self, ssh, remote_path):
        """获取远程文件/文件夹最后修改时间，作为备份后缀"""
        stdin, stdout, stderr = ssh.exec_command(
            f"stat -c %Y {remote_path} 2>/dev/null")
        epoch = stdout.read().decode().strip()
        if epoch and epoch.lstrip('-').isdigit():
            return datetime.fromtimestamp(int(epoch)).strftime('%Y%m%d_%H%M')
        return datetime.now().strftime('%Y%m%d_%H%M')  # 取不到则用当前时间

    def _bump_version(self, ssh):
        cur = self._ssh_exec(
            ssh, f"grep -oP '<version>\\K[0-9]+(?=</version>)' {SERVER_XML}"
        ).strip()
        if not cur:
            raise RuntimeError('无法读取 server.xml 中的版本号')
        new = str(int(cur) + 1)
        self.log(f'  版本号: {cur} → {new}')
        self._ssh_exec(
            ssh, f"sed -i 's|<version>{cur}</version>|<version>{new}</version>|' {SERVER_XML}"
        )
        verified = self._ssh_exec(
            ssh, f"grep -oP '<version>\\K[0-9]+(?=</version>)' {SERVER_XML}"
        ).strip()
        if verified != new:
            raise RuntimeError(f'版本号校验失败，期望 {new}，实际 {verified or "为空"}')
        self.log(f'  验证: {verified}')
        return new

    def _clear_cache(self):
        self.log(f'  GET {CLEAR_CACHE_URL}')
        try:
            with requests.Session() as session:
                session.trust_env = False
                resp = session.get(CLEAR_CACHE_URL, timeout=30)
                resp.raise_for_status()
                self.log(f'  ✓ 清缓存 HTTP {resp.status_code}')
        except requests.RequestException as e:
            self.log(f'  ✗ 清缓存失败: {e}', 'error')
            raise RuntimeError(f'清缓存失败: {e}') from e

    def _require_local_files(self, *paths):
        missing = [str(path) for path in paths if not path or not os.path.isfile(path)]
        if missing:
            raise ValueError(f'部署文件不存在: {", ".join(missing)}')

    def _recover_deployment(self, backups):
        self.log('检测到部署失败，开始恢复备份并启动 Tomcat...', 'warning')
        recovery_ssh = None
        try:
            recovery_ssh = self._ssh_connect(track=False)
            failed_suffix = datetime.now().strftime('%Y%m%d_%H%M%S')
            for current_path, backup_path in reversed(backups):
                command = (
                    f'if [ -e {backup_path} ]; then '
                    f'if [ -e {current_path} ]; then mv {current_path} {current_path}_failed_{failed_suffix}; fi; '
                    f'mv {backup_path} {current_path}; fi'
                )
                self._ssh_exec(recovery_ssh, command, quiet=True)
            self._ssh_exec(recovery_ssh, f'cd {TOMCAT_BIN} && ./startup.sh')
            self.log('✓ 已恢复原版本并启动 Tomcat', 'success')
        finally:
            self._close_ssh(recovery_ssh)

    # ==================== 模式一：仅前端 ====================
    def deploy_frontend_only(self, local_dist_zip):
        self._require_local_files(local_dist_zip)
        if not self.deploy_lock.acquire(blocking=False):
            raise RuntimeError('另一个部署正在进行中，请稍后重试')
        ssh = None
        tomcat_stopped = False
        backups = []
        try:
            self.log('=' * 50)
            self.log('模式一：仅前端更新')
            self.log('=' * 50)
            ssh = self._ssh_connect()
            if self._is_cancelled():
                raise RuntimeError('操作已取消')
            self.log('[1/5] 停止 Tomcat...')
            self._ssh_exec(ssh, f'cd {TOMCAT_BIN} && ./shutdown.sh')
            tomcat_stopped = True
            time.sleep(5)
            if self._check_cancel():
                raise RuntimeError('操作已取消')

            self.log('[2/5] 备份 land-query（改名）...')
            ts = self._get_mtime_ts(ssh, f'{TOMCAT_APPS}/land-query')
            backup_path = f'{TOMCAT_APPS}/land-query_{ts}'
            self._ssh_exec(ssh, f'cd {TOMCAT_APPS} && mv land-query land-query_{ts}')
            backups.append((f'{TOMCAT_APPS}/land-query', backup_path))
            if self._check_cancel():
                raise RuntimeError('操作已取消')

            self.log('[3/5] 上传 dist.zip 并解压...')
            self._sftp_put(ssh, local_dist_zip, f'{TOMCAT_APPS}/dist.zip')
            if self._check_cancel():
                raise RuntimeError('操作已取消')
            self._ssh_exec(ssh, f'cd {TOMCAT_APPS} || exit $?; unzip -q dist.zip; rc=$?; if [ $rc -gt 1 ]; then exit $rc; fi; test -d dist && mv dist land-query && rm -f dist.zip', quiet=True)
            if self._check_cancel():
                raise RuntimeError('操作已取消')

            self.log('[4/5] 修改版本号...')
            self._bump_version(ssh)
            if self._check_cancel():
                raise RuntimeError('操作已取消')

            self.log('[5/5] 启动 Tomcat...')
            self._ssh_exec(ssh, f'cd {TOMCAT_BIN} && ./startup.sh')
            tomcat_stopped = False
            self.log('✓ 前端更新完成', 'success')
        except Exception as deploy_error:
            if tomcat_stopped:
                try:
                    self._recover_deployment(backups)
                except Exception as recovery_error:
                    self.log(f'✗ 自动恢复失败: {recovery_error}', 'error')
                    raise RecoveryError(f'{deploy_error}; 自动恢复失败: {recovery_error}') from recovery_error
            raise
        finally:
            self.deploy_lock.release()
            self._close_ssh(ssh)

    # ==================== 模式二：仅模型 ====================
    def deploy_model_only(self, local_model_zip):
        self._require_local_files(local_model_zip)
        if not self.deploy_lock.acquire(blocking=False):
            raise RuntimeError('另一个部署正在进行中，请稍后重试')
        ssh = None
        tomcat_stopped = False
        backups = []
        try:
            self.log('=' * 50)
            self.log('模式二：仅模型更新')
            self.log('=' * 50)
            ssh = self._ssh_connect()
            if self._is_cancelled():
                raise RuntimeError('操作已取消')
            self.log('[1/7] 停止 Tomcat...')
            self._ssh_exec(ssh, f'cd {TOMCAT_BIN} && ./shutdown.sh')
            tomcat_stopped = True
            time.sleep(5)
            if self._check_cancel():
                raise RuntimeError('操作已取消')

            self.log('[2/7] 备份 model（改名）...')
            ts = self._get_mtime_ts(ssh, f'{MODEL_DIR}')
            self._ssh_exec(ssh, f'cd {BEX5_BASE} && mv model model_{ts}')
            backups.append((MODEL_DIR, f'{BEX5_BASE}/model_{ts}'))
            if self._check_cancel():
                raise RuntimeError('操作已取消')

            self.log('[3/7] 上传 model.zip 并解压...')
            self._sftp_put(ssh, local_model_zip, f'{BEX5_BASE}/model.zip')
            if self._check_cancel():
                raise RuntimeError('操作已取消')
            self._ssh_exec(ssh, f'cd {BEX5_BASE} || exit $?; unzip -q model.zip; rc=$?; if [ $rc -gt 1 ]; then exit $rc; fi; test -d model && rm -f model.zip', quiet=True)
            if self._check_cancel():
                raise RuntimeError('操作已取消')

            self.log('[4/7] 编译 BIZ...')
            self._ssh_exec(ssh, f'cd {COMPILE_DIR} && echo | bash ./compileBIZ.sh', timeout=600, quiet=True)
            if self._check_cancel():
                raise RuntimeError('操作已取消')

            self.log('[5/7] 编译 UI...')
            self._ssh_exec(ssh, f'cd {COMPILE_DIR} && echo | bash ./compileUI.sh', timeout=600, quiet=True)
            if self._check_cancel():
                raise RuntimeError('操作已取消')

            self.log('[6/7] 修改版本号...')
            self._bump_version(ssh)
            if self._check_cancel():
                raise RuntimeError('操作已取消')

            self.log('[7/7] 启动 Tomcat + 清缓存...')
            self._ssh_exec(ssh, f'cd {TOMCAT_BIN} && ./startup.sh')
            tomcat_stopped = False
            if self._check_cancel():
                raise RuntimeError('操作已取消')
            time.sleep(10)
            self._clear_cache()
            self.log('✓ 模型更新完成', 'success')
        except Exception as deploy_error:
            if tomcat_stopped:
                try:
                    self._recover_deployment(backups)
                except Exception as recovery_error:
                    self.log(f'✗ 自动恢复失败: {recovery_error}', 'error')
                    raise RecoveryError(f'{deploy_error}; 自动恢复失败: {recovery_error}') from recovery_error
            raise
        finally:
            self.deploy_lock.release()
            self._close_ssh(ssh)

    # ==================== 模式三：全量更新 ====================
    def deploy_full(self, local_dist_zip, local_model_zip):
        self._require_local_files(local_dist_zip, local_model_zip)
        if not self.deploy_lock.acquire(blocking=False):
            raise RuntimeError('另一个部署正在进行中，请稍后重试')
        ssh = None
        tomcat_stopped = False
        backups = []
        try:
            self.log('=' * 50)
            self.log('模式三：全量更新（前端 + 模型）')
            self.log('=' * 50)
            ssh = self._ssh_connect()
            if self._is_cancelled():
                raise RuntimeError('操作已取消')
            self.log('[1/9] 停止 Tomcat...')
            self._ssh_exec(ssh, f'cd {TOMCAT_BIN} && ./shutdown.sh')
            tomcat_stopped = True
            time.sleep(5)
            if self._check_cancel():
                raise RuntimeError('操作已取消')

            self.log('[2/9] 备份 land-query（改名）...')
            ts1 = self._get_mtime_ts(ssh, f'{TOMCAT_APPS}/land-query')
            self._ssh_exec(ssh, f'cd {TOMCAT_APPS} && mv land-query land-query_{ts1}')
            backups.append((f'{TOMCAT_APPS}/land-query', f'{TOMCAT_APPS}/land-query_{ts1}'))
            if self._check_cancel():
                raise RuntimeError('操作已取消')

            self.log('[3/9] 备份 model（改名）...')
            ts2 = self._get_mtime_ts(ssh, f'{MODEL_DIR}')
            self._ssh_exec(ssh, f'cd {BEX5_BASE} && mv model model_{ts2}')
            backups.append((MODEL_DIR, f'{BEX5_BASE}/model_{ts2}'))
            if self._check_cancel():
                raise RuntimeError('操作已取消')

            self.log('[4/9] 上传 dist.zip + model.zip...')
            self._sftp_put(ssh, local_dist_zip, f'{TOMCAT_APPS}/dist.zip')
            self._sftp_put(ssh, local_model_zip, f'{BEX5_BASE}/model.zip')
            if self._check_cancel():
                raise RuntimeError('操作已取消')

            self.log('[5/9] 解压...')
            self._ssh_exec(ssh, f'cd {TOMCAT_APPS} || exit $?; unzip -q dist.zip; rc=$?; if [ $rc -gt 1 ]; then exit $rc; fi; test -d dist && mv dist land-query && rm -f dist.zip', quiet=True)
            self._ssh_exec(ssh, f'cd {BEX5_BASE} || exit $?; unzip -q model.zip; rc=$?; if [ $rc -gt 1 ]; then exit $rc; fi; test -d model && rm -f model.zip', quiet=True)
            if self._check_cancel():
                raise RuntimeError('操作已取消')

            self.log('[6/9] 编译 BIZ...')
            self._ssh_exec(ssh, f'cd {COMPILE_DIR} && echo | bash ./compileBIZ.sh', timeout=600, quiet=True)
            if self._check_cancel():
                raise RuntimeError('操作已取消')

            self.log('[7/9] 编译 UI...')
            self._ssh_exec(ssh, f'cd {COMPILE_DIR} && echo | bash ./compileUI.sh', timeout=600, quiet=True)
            if self._check_cancel():
                raise RuntimeError('操作已取消')

            self.log('[8/9] 修改版本号...')
            self._bump_version(ssh)
            if self._check_cancel():
                raise RuntimeError('操作已取消')

            self.log('[9/9] 启动 Tomcat + 清缓存...')
            self._ssh_exec(ssh, f'cd {TOMCAT_BIN} && ./startup.sh')
            tomcat_stopped = False
            if self._check_cancel():
                raise RuntimeError('操作已取消')
            time.sleep(10)
            self._clear_cache()
            self.log('✓ 全量更新完成', 'success')
        except Exception as deploy_error:
            if tomcat_stopped:
                try:
                    self._recover_deployment(backups)
                except Exception as recovery_error:
                    self.log(f'✗ 自动恢复失败: {recovery_error}', 'error')
                    raise RecoveryError(f'{deploy_error}; 自动恢复失败: {recovery_error}') from recovery_error
            raise
        finally:
            self.deploy_lock.release()
            self._close_ssh(ssh)

    # ==================== 模式四：单文件 ====================
    def _normalize_single_remote_path(self, remote_path):
        normalized = normalize_single_path(remote_path)
        if normalized != remote_path:
            self.log(f'  ⚠ 检测到 (数字) 后缀，自动更正: {remote_path} → {normalized}', 'warning')
        return normalized

    def deploy_single_file(self, local_file, remote_path):
        self.deploy_single_files([(local_file, remote_path)])

    def deploy_single_files(self, file_pairs):
        for local_file, _remote_path in file_pairs:
            self._require_local_files(local_file)
        if not self.deploy_lock.acquire(blocking=False):
            raise RuntimeError('另一个部署正在进行中，请稍后重试')
        ssh = None
        try:
            self.log('=' * 50)
            self.log(f'模式四：单文件更新（{len(file_pairs)} 个文件）')
            self.log('=' * 50)
            ssh = self._ssh_connect()
            if self._is_cancelled():
                raise RuntimeError('操作已取消')
            total = len(file_pairs)
            if total <= 0:
                raise RuntimeError('没有可上传的文件')
            normalized_pairs = [
                (local_file, self._normalize_single_remote_path(remote_path))
                for local_file, remote_path in file_pairs
            ]
            max_workers = min(4, total)
            self.log(f'[1/3] 并发上传 {total} 个文件（并发数 {max_workers}）...')
            executor = ThreadPoolExecutor(max_workers=max_workers)
            futures = []
            try:
                futures = [
                    executor.submit(self._sftp_put_with_new_ssh, local_file, remote_path, idx, total)
                    for idx, (local_file, remote_path) in enumerate(normalized_pairs, 1)
                ]
                for future in as_completed(futures):
                    idx, remote_path = future.result()
                    self.log(f'  ✓ [{idx}/{total}] 上传完成: {remote_path}', 'success')
                    if self._check_cancel(): return
            except Exception:
                self._close_all_ssh()
                for future in futures:
                    future.cancel()
                raise
            finally:
                executor.shutdown(wait=True, cancel_futures=True)

            self.log('[2/3] 修改版本号...')
            self._bump_version(ssh)
            if self._check_cancel(): return

            self.log('[3/3] 清缓存...')
            self._clear_cache()
            self.log('✓ 单文件更新完成', 'success')
        finally:
            self.deploy_lock.release()
            self._close_ssh(ssh)

    # ==================== 连接测试 ====================
    def test_connection(self):
        self.log('正在测试连接...')
        ssh = None
        try:
            host, port, user, pwd = self._get_creds()
            if not host:
                self.log('⚠ 请先配置服务器信息', 'warning')
                return False
            ssh = self._ssh_connect()
            if self._is_cancelled():
                raise RuntimeError('操作已取消')
            self._ssh_exec(ssh, 'echo SSH_OK && cat /etc/os-release | head -3')
            self.log('✓ 连接成功', 'success')
            return True
        except UnknownHostKeyError:
            raise
        except Exception as e:
            self.log(f'✗ 连接失败: {e}', 'error')
            return False
        finally:
            self._close_ssh(ssh)
