import { useEffect, useId, useRef, useState } from 'react';
import { Theme } from '@astryxdesign/core/theme';
import { neutralTheme } from '@astryxdesign/theme-neutral/built';
import { Badge } from '@astryxdesign/core/Badge';
import { Button } from '@astryxdesign/core/Button';
import { IconButton } from '@astryxdesign/core/IconButton';
import { SegmentedControl, SegmentedControlItem } from '@astryxdesign/core/SegmentedControl';
import { Tab, TabList } from '@astryxdesign/core/TabList';
import BeX5Panel from './BeX5Panel.jsx';
import { Empty, Modal, ScheduleTimeInput, ToastContext, ToastStack, normalizeScheduleTime } from './Ui.jsx';

const settingsFields = [
  ['jar_dir', 'JAR包目录', 'text', '/opt/app/jars'],
  ['script_dir', '脚本目录', 'text', '/opt/app/scripts'],
  ['backup_dir', '备份目录', 'text', '/opt/app/backup'],
  ['log_dir', '日志目录', 'text', '/home/app/applog/'],
  ['jar_prefix', 'JAR前缀', 'text', 'land-'],
  ['jar_suffix', 'JAR后缀', 'text', '-biz.jar'],
  ['script_prefix', '脚本前缀', 'text', 'shell-'],
  ['script_suffix', '脚本后缀', 'text', '.sh'],
  ['start_wait', '启动等待(秒)', 'number', '10'],
  ['deploy_interval', '部署间隔(秒)', 'number', '30']
];

function getJarName(jar) {
  return typeof jar === 'string' ? jar : jar.name;
}

function normalizeJarName(name) {
  return String(name || '').normalize('NFKC').split(/[\\/]/).pop().replace(/(?:\s*\(\d+\))+(?=\.jar$)/i, '');
}

function formatSize(bytes) {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

function getLogSaveDirKey(jarName) {
  return `deploy-log-save-dir:${jarName || 'default'}`;
}

async function readActionResult(res) {
  const data = await res.json().catch(() => null);
  if (!res.ok || data?.success === false) {
    throw new Error(data?.error || `请求失败 (${res.status})`);
  }
  if (!data || typeof data !== 'object') throw new Error('服务返回了无效的数据');
  return data;
}

async function readList(path) {
  const data = await readActionResult(await fetch(path));
  if (!Array.isArray(data)) throw new Error('服务返回了无效的列表');
  return data;
}

function AuthFields({ prefix, title, settings, setSettings }) {
  const useKey = String(settings[`${prefix}_use_private_key`] || '') === 'true';
  const update = (key, value) => setSettings((data) => ({ ...data, [key]: value }));
  return (
    <section className="settings-auth-section">
      <strong>{title}</strong>
      <div className="settings-grid">
        <label className="form-field"><span>用户名</span><input className="form-control" value={settings[`${prefix}_user`] || ''} onChange={(e) => update(`${prefix}_user`, e.target.value)} /></label>
        <label className="form-field form-check form-switch"><span>使用私钥认证</span><input className="form-check-input" type="checkbox" checked={useKey} onChange={(e) => update(`${prefix}_use_private_key`, String(e.target.checked))} /></label>
        {useKey ? <><label className="form-field"><span>私钥路径</span><input className="form-control" value={settings[`${prefix}_key_path`] || ''} onChange={(e) => update(`${prefix}_key_path`, e.target.value)} /></label><label className="form-field"><span>私钥口令（可选）</span><input className="form-control" type="password" value={settings[`${prefix}_key_passphrase`] || ''} onChange={(e) => update(`${prefix}_key_passphrase`, e.target.value)} /></label></> : <label className="form-field"><span>密码</span><input className="form-control" type="password" value={settings[prefix === 'server' ? 'password' : 'jump_password'] || ''} onChange={(e) => update(prefix === 'server' ? 'password' : 'jump_password', e.target.value)} /></label>}
      </div>
    </section>
  );
}

export default function App() {
  const [darkMode, setDarkMode] = useState(() => {
    const saved = localStorage.getItem('darkMode');
    return saved === '1' || (!saved && window.matchMedia('(prefers-color-scheme: dark)').matches);
  });
  const [activeTab, setActiveTab] = useState('deploy');
  const [activeWorkspace, setActiveWorkspace] = useState('jar');
  const [bex5Visited, setBex5Visited] = useState(false);
  const [bex5SettingsOpen, setBex5SettingsOpen] = useState(false);
  const [servers, setServers] = useState([]);
  const [jars, setJars] = useState([]);
  const [selectedJars, setSelectedJars] = useState(new Set());
  const [serverSearch, setServerSearch] = useState('');
  const [connected, setConnected] = useState(false);
  const [logs, setLogs] = useState([]);
  const [history, setHistory] = useState([]);
  const [settings, setSettings] = useState({});
  const [settingsError, setSettingsError] = useState('');
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [settingsSaving, setSettingsSaving] = useState(false);
  const settingsFormId = useId();
  const [serverModalOpen, setServerModalOpen] = useState(false);
  const [serverDraft, setServerDraft] = useState({ old_ip: '', ip: '', name: '', jars: [] });
  const [manualJarName, setManualJarName] = useState('');
  const [scriptOptions, setScriptOptions] = useState([]);
  const [unmatchedScripts, setUnmatchedScripts] = useState([]);
  const [uploading, setUploading] = useState(false);
  const [uploadText, setUploadText] = useState('');
  const [busy, setBusy] = useState(false);
  const [busyAction, setBusyAction] = useState('');
  const [toasts, setToasts] = useState([]);
  const [scheduledTasks, setScheduledTasks] = useState([]);
  const [logHistoryOpen, setLogHistoryOpen] = useState(false);
  const [localLogFiles, setLocalLogFiles] = useState([]);
  const [logDownloadOpen, setLogDownloadOpen] = useState(false);
  const [logDownloadInfo, setLogDownloadInfo] = useState(null);
  const [logFiles, setLogFiles] = useState([]);
  const [selectedLogFiles, setSelectedLogFiles] = useState(new Set());
  const [logSaveDir, setLogSaveDir] = useState('');
  const [logLoading, setLogLoading] = useState(false);
  const [logDownloading, setLogDownloading] = useState(false);
  const [logConflicts, setLogConflicts] = useState([]);
  const [pendingLogDownload, setPendingLogDownload] = useState(null);
  const [scheduleDraft, setScheduleDraft] = useState({
    type: 'deploy',
    name: '',
    servers: [],
    jars: [],
    date: '',
    time: ''
  });
  const fileInputRef = useRef(null);
  const logRef = useRef(null);
  const serverSearchRef = useRef(null);
  const operationIdRef = useRef(null);
  const operationVersionRef = useRef(0);
  const connectionRequestsRef = useRef(new Map());

  useEffect(() => {
    document.body.classList.toggle('dark-mode', darkMode);
    localStorage.setItem('darkMode', darkMode ? '1' : '0');
    // 同步 <meta name="color-scheme">,让原生控件(滚动条/表单控件)跟随主题
    const saved = localStorage.getItem('darkMode');
    const meta = document.querySelector('meta[name="color-scheme"]');
    if (meta) meta.content = darkMode ? 'dark' : saved === '0' ? 'light' : 'light dark';
  }, [darkMode]);

  useEffect(() => {
    Promise.allSettled([loadSettings(), loadJars(), loadServers(), loadLogHistory(), loadScheduledTasks(), loadOperationStatus()])
      .then((results) => {
        if (results.some((result) => result.status === 'rejected')) {
          toast('部分数据加载失败，请刷新页面重试', 'error');
        }
      });
  }, []);

  useEffect(() => {
    if (!window.io) return;
    const socket = window.io();
    socket.on('connect', () => {
      setConnected(true);
      addLog('已连接到部署服务', 'success');
      loadOperationStatus().catch((error) => toast(error.message, 'error'));
    });
    socket.on('disconnect', () => setConnected(false));
    socket.on('connect_error', () => setConnected(false));
    socket.on('log', (data) => addLog(data.message, data.level));
    socket.on('operation_started', (data) => {
      operationVersionRef.current++;
      applyOperationStatus(data);
    });
    socket.on('operation_done', (data) => {
      operationVersionRef.current++;
      if (!operationIdRef.current || operationIdRef.current === data.operation_id) {
        applyOperationStatus(data);
      }
      loadLogHistory().catch((error) => toast(error.message, 'error'));
      const action = { deploy: '部署', restart: '重启', rollback: '回滚' }[data.operation] || '任务';
      const ending = data.status === 'cancelled' ? '已取消' : data.status === 'failed' ? '失败' : '完成';
      toast(`${action}${ending}：成功 ${data.success || 0}，失败 ${data.fail || 0}，跳过 ${data.skip || 0}`, data.status === 'failed' ? 'error' : data.status === 'cancelled' ? 'warning' : 'success');
    });
    socket.on('test_result', ({ ip, request_id: requestId, result }) => {
      if (connectionRequestsRef.current.get(ip) !== requestId) return;
      connectionRequestsRef.current.delete(ip);
      setServers((items) => items.map((server) => (
        server.ip === ip ? { ...server, _status: result.success ? 'ok' : 'fail' } : server
      )));
      toast(`${ip} ${result.message || (result.success ? '连接成功' : '连接失败')}`, result.success ? 'success' : 'error');
    });
    socket.on('download_done', (data) => {
      const message = data.fail
        ? `日志下载完成: 成功 ${data.success} 个, 失败 ${data.fail} 个`
        : `日志下载完成: ${data.success} 个文件全部成功`;
      setLogDownloading(false);
      addLog(message, data.fail ? 'warning' : 'success');
      toast(message, data.fail ? 'warning' : 'success');
    });
    const refreshTasks = () => loadScheduledTasks().catch((error) => toast(error.message, 'error'));
    socket.on('scheduled_task_created', refreshTasks);
    socket.on('scheduled_task_started', refreshTasks);
    socket.on('scheduled_task_done', refreshTasks);
    socket.on('scheduled_task_cancelled', refreshTasks);
    return () => socket.disconnect();
  }, []);

  useEffect(() => {
    if (logRef.current) logRef.current.scrollTop = logRef.current.scrollHeight;
  }, [logs]);

  function toast(message, type = 'info') {
    const id = Date.now() + Math.random();
    setToasts((items) => [{ id, message, type }, ...items]);
    setTimeout(() => setToasts((items) => items.filter((item) => item.id !== id)), 3200);
  }

  function addLog(message, level = 'info') {
    const time = new Date().toLocaleTimeString('zh-CN', { hour12: false });
    setLogs((items) => [...items, { message, level, time }]);
  }

  function applyOperationStatus(data) {
    const running = data.status === 'running';
    operationIdRef.current = running ? data.operation_id : null;
    setBusy(running);
    setBusyAction(running ? data.operation : '');
  }

  async function loadOperationStatus() {
    const version = operationVersionRef.current;
    const data = await readActionResult(await fetch('/api/deploy/status'));
    if (version === operationVersionRef.current) applyOperationStatus(data);
  }

  async function loadSettings() {
    const data = await readActionResult(await fetch('/api/config'));
    setSettings(data);
    return data;
  }

  async function saveSettings(event) {
    event.preventDefault();
    const mode = settings.connection_mode || 'direct';
    const payload = { ...settings, connection_mode: mode, server_port: settings.server_port || '22', jump_port: settings.jump_port || '22', host_key_policy: settings.host_key_policy || 'accept-new' };
    if (!payload.server_user?.trim() || (mode === 'jump' && (!payload.jump_host?.trim() || !payload.jump_user?.trim()))) {
      setSettingsError('请填写目标服务器账号；跳板模式还需要跳板机地址和账号');
      return;
    }
    setSettingsError('');
    setSettingsSaving(true);
    try {
      await readActionResult(await fetch('/api/config', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload)
      }));
      setSettingsOpen(false);
      toast('配置保存成功', 'success');
    } catch (error) {
      setSettingsError(error.message);
    } finally {
      setSettingsSaving(false);
    }
  }

  async function loadServers() {
    const data = await readList('/api/servers');
    setServers(data);
    return data;
  }

  async function loadJars() {
    const data = await readList('/api/jars');
    setJars(data);
    const existingJars = new Set(data.map(getJarName));
    setSelectedJars((prev) => new Set([...prev].filter((jar) => existingJars.has(jar))));
    setScheduleDraft((draft) => {
      const jars = draft.jars.filter((jar) => existingJars.has(jar));
      const relatedServers = new Set();
      jars.forEach((jar) => findServersForJar(jar).forEach((server) => relatedServers.add(server.ip)));
      return {
        ...draft,
        jars,
        servers: draft.servers.filter((ip) => relatedServers.has(ip))
      };
    });
    return data;
  }

  async function loadLogHistory() {
    const data = await readList('/api/deploy/history');
    setHistory(data);
  }

  async function loadScheduledTasks() {
    const data = await readList('/api/scheduled-tasks');
    setScheduledTasks(data);
  }

  async function openLogHistory() {
    setLogHistoryOpen(true);
    setLocalLogFiles([]);
    try {
      setLocalLogFiles(await readList('/api/logs'));
    } catch (error) {
      toast(error.message, 'error');
    }
  }

  async function viewLocalLog(filename) {
    try {
      const data = await readActionResult(await fetch(`/api/logs/${encodeURIComponent(filename)}`));
      setLogs(data.content ? data.content.split('\n').map((message) => ({ message, level: 'info' })) : []);
      setActiveTab('deploy');
      setLogHistoryOpen(false);
      toast('已加载日志文件', 'success');
    } catch (error) {
      toast(error.message, 'error');
    }
  }

  function getServerJarConfig(server, jarName) {
    return (server?.jars || []).find((jar) => getJarName(jar) === jarName);
  }

  async function openLogDownload(serverIp, jarName) {
    const server = servers.find((item) => item.ip === serverIp);
    const jarConfig = getServerJarConfig(server, jarName);
    const logDir = typeof jarConfig === 'object' ? jarConfig.log_dir : '';
    if (!logDir) {
      toast(`${jarName} 未配置日志目录，请先编辑服务器并自动获取`, 'warning');
      return;
    }

    setLogDownloadInfo({ serverIp, jarName, logDir });
    setLogSaveDir(localStorage.getItem(getLogSaveDirKey(jarName)) || '');
    setLogDownloadOpen(true);
    setLogFiles([]);
    setSelectedLogFiles(new Set());
    setLogConflicts([]);
    setPendingLogDownload(null);
    setLogLoading(true);
    const data = await fetch('/api/list-log-files', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ server_ip: serverIp, jar_name: jarName })
    }).then((res) => res.json()).catch(() => ({ success: false, error: '请求失败，请检查网络' }));
    setLogLoading(false);
    if (data.success) {
      setLogFiles(data.files || []);
    } else {
      toast(data.error || '获取日志列表失败', 'error');
    }
  }

  function toggleLogFile(relpath) {
    setSelectedLogFiles((prev) => {
      const next = new Set(prev);
      next.has(relpath) ? next.delete(relpath) : next.add(relpath);
      return next;
    });
  }

  function selectAllLogFiles() {
    setSelectedLogFiles(new Set(logFiles.map((file) => file.relpath)));
  }

  function clearLogFileSelection() {
    setSelectedLogFiles(new Set());
  }

  async function browseLogSaveDir() {
    try {
      const data = await readActionResult(await fetch('/api/browse-dir', { method: 'POST' }));
      if (data.folder) {
        setLogSaveDir(data.folder);
        if (logDownloadInfo?.jarName) {
          localStorage.setItem(getLogSaveDirKey(logDownloadInfo.jarName), data.folder);
        }
      }
    } catch (error) {
      toast(error.message, 'error');
    }
  }

  async function startLogDownload() {
    if (!logDownloadInfo) return;
    const filenames = Array.from(selectedLogFiles);
    if (!filenames.length) {
      toast('请选择要下载的日志文件', 'warning');
      return;
    }
    const saveDir = logSaveDir.trim();
    if (!saveDir) {
      toast('请选择或输入保存目录', 'warning');
      return;
    }
    localStorage.setItem(getLogSaveDirKey(logDownloadInfo.jarName), saveDir);
    const payload = { filenames, saveDir };
    setPendingLogDownload(payload);
    const data = await fetch('/api/download-logs', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        server_ip: logDownloadInfo.serverIp,
        jar_name: logDownloadInfo.jarName,
        filenames,
        save_dir: saveDir,
        check_only: true
      })
    }).then((res) => res.json()).catch(() => ({ conflicts: [], error: '文件检查失败' }));
    if (data.error) {
      toast(data.error, 'error');
      return;
    }
    if ((data.conflicts || []).length) {
      setLogConflicts(data.conflicts);
      return;
    }
    doLogDownload('rename', payload);
  }

  async function doLogDownload(mode, payload = pendingLogDownload) {
    if (!logDownloadInfo || !payload) return;
    const modeLabel = mode === 'overwrite' ? '覆盖' : mode === 'rename' ? '重命名' : '跳过';
    setLogConflicts([]);
    setPendingLogDownload(null);
    setLogDownloadOpen(false);
    setLogDownloading(true);
    setLogs([]);
    addLog(`📥 开始下载 ${payload.filenames.length} 个日志文件 (${modeLabel})...`, 'info');
    const data = await fetch('/api/download-logs', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        server_ip: logDownloadInfo.serverIp,
        jar_name: logDownloadInfo.jarName,
        filenames: payload.filenames,
        save_dir: payload.saveDir,
        mode
      })
    }).then((res) => res.json()).catch(() => ({ success: false, error: '下载请求失败，请检查后端服务' }));
    if (data.success) {
      toast('日志下载任务已提交，请查看日志区进度', 'info');
    } else {
      setLogDownloading(false);
      toast(data.error || '下载失败', 'error');
    }
  }

  async function stopDeploy() {
    if (!confirm('确定要停止当前部署吗？已在执行的步骤无法立即中止。')) return;
    addLog('⏹️ 正在发送停止请求...', 'warning');
    const data = await fetch('/api/deploy/cancel', { method: 'POST' }).then((res) => res.json()).catch(() => ({ success: false }));
    addLog(data.success ? '⏹️ 停止请求已发送' : '⏹️ 停止请求发送失败', data.success ? 'warning' : 'error');
  }

  function toggleSet(setter, value) {
    setter((prev) => {
      const next = new Set(prev);
      next.has(value) ? next.delete(value) : next.add(value);
      return next;
    });
  }

  function toggleServer(server) {
    const localNames = new Set(jars.map(getJarName));
    const names = (server.jars || []).map(getJarName).filter((name) => localNames.has(name));
    const deselect = selectedServers.has(server.ip);
    setSelectedJars((prev) => {
      const next = new Set(prev);
      names.forEach((name) => deselect ? next.delete(name) : next.add(name));
      return next;
    });
  }

  function findServersForJar(jarName, serverList = servers) {
    const targetName = normalizeJarName(jarName);
    return serverList.filter((server) => (
      (server.jars || []).some((jar) => normalizeJarName(getJarName(jar)) === targetName)
    ));
  }

  function applyJarLinkage(jarNames, serverList = servers, syncDeploySelection = true) {
    const names = Array.from(new Set(jarNames.map(normalizeJarName).filter(Boolean)));
    if (!names.length) return 0;

    const relatedServers = new Set();
    names.forEach((name) => {
      findServersForJar(name, serverList).forEach((server) => relatedServers.add(server.ip));
    });

    if (syncDeploySelection) {
      setSelectedJars((prev) => new Set([...prev, ...names]));
    }

    setScheduleDraft((draft) => ({
      ...draft,
      jars: names,
      servers: Array.from(relatedServers)
    }));
    return relatedServers.size;
  }

  function openScheduledTab() {
    setActiveTab('scheduled');
    loadScheduledTasks().catch((error) => toast(error.message, 'error'));
    if (!scheduleDraft.servers.length && !scheduleDraft.jars.length && jars.length) {
      applyJarLinkage(jars.map((jar) => jar.name), servers, false);
    }
  }

  function filteredServers() {
    const query = serverSearch.trim().toLowerCase();
    if (!query) return servers;
    return servers
      .map((server) => {
        if (server.ip.toLowerCase().includes(query) || (server.name || '').toLowerCase().includes(query)) return server;
        const matchedJars = (server.jars || []).filter((jar) => {
          const item = typeof jar === 'string' ? { name: jar, script: '' } : jar;
          return item.name.toLowerCase().includes(query) || (item.script || '').toLowerCase().includes(query);
        });
        return matchedJars.length ? { ...server, visibleJars: matchedJars } : null;
      })
      .filter(Boolean);
  }

  async function testConnection(ip) {
    const requestId = `${Date.now()}-${Math.random()}`;
    connectionRequestsRef.current.set(ip, requestId);
    setServers((items) => items.map((server) => (
      server.ip === ip ? { ...server, _status: 'testing' } : server
    )));
    toast(`正在测试 ${ip}...`, 'info');
    try {
      await readActionResult(await fetch('/api/test-connection', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ ip, request_id: requestId })
      }));
    } catch (error) {
      if (connectionRequestsRef.current.get(ip) !== requestId) return;
      connectionRequestsRef.current.delete(ip);
      setServers((items) => items.map((server) => (
        server.ip === ip ? { ...server, _status: 'fail' } : server
      )));
      toast(`${ip} ${error.message || '测试请求失败'}`, 'error');
    }
  }

  function testAllServers() {
    servers.forEach((server) => testConnection(server.ip));
  }

  async function restartServer(server) {
    const items = (server.jars || []).map((jar) => ({ server: server.ip, jar: getJarName(jar) }));
    if (!items.length) {
      toast(`${server.ip} 没有关联的JAR包`, 'warning');
      return;
    }
    if (!confirm(`确定重启 ${server.ip} 上的 ${items.length} 个服务吗？`)) return;
    await postRestart(items);
  }

  async function restartJar(ip, jarName) {
    if (!confirm(`确定重启 ${ip} 上的 ${jarName} 吗？`)) return;
    await postRestart([{ server: ip, jar: jarName }]);
  }

  async function restartJarForFile(jarName) {
    const related = findServersForJar(jarName);
    if (!related.length) {
      toast(`${jarName} 未关联任何服务器`, 'warning');
      return;
    }
    if (!confirm(`确定重启 ${related.length} 台服务器上的 ${jarName} 吗？`)) return;
    await postRestart(related.map((server) => ({ server: server.ip, jar: jarName })));
  }

  async function postRestart(items) {
    await submitOperation('restart', { items }, '重启请求已提交');
  }

  async function submitOperation(operation, payload, message) {
    if (busy) {
      toast('已有任务正在执行，请等待任务完成', 'warning');
      return;
    }
    operationVersionRef.current++;
    operationIdRef.current = 'pending';
    setBusy(true);
    setBusyAction(operation);
    try {
      await readActionResult(await fetch(`/api/${operation}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload)
      }));
      toast(message, 'success');
    } catch (error) {
      toast(error.message || '任务请求失败', 'error');
    } finally {
      await loadOperationStatus().catch(() => toast('无法获取任务状态，重新连接后将自动同步', 'warning'));
    }
  }

  async function startDeploy() {
    const selectedServerList = Array.from(selectedServers);
    const selectedJarList = Array.from(selectedJars);
    if (!selectedServerList.length || !selectedJarList.length) {
      toast('请选择服务器和JAR包', 'warning');
      return;
    }
    if (!confirm(`确定部署 ${selectedJarList.length} 个JAR到 ${selectedServerList.length} 台服务器吗？`)) return;
    await submitOperation('deploy', { servers: selectedServerList, jars: selectedJarList }, '部署请求已提交');
  }

  async function startRestart() {
    const items = selectedJarNames.flatMap((jar) => (
      findServersForJar(jar).map((server) => ({ server: server.ip, jar }))
    ));
    if (!items.length) {
      toast('请选择服务器和JAR包', 'warning');
      return;
    }
    if (!confirm(`确定重启 ${items.length} 个服务吗？`)) return;
    await postRestart(items);
  }

  async function uploadFiles(files) {
    const jarFiles = Array.from(files || []).filter((file) => file.name.toLowerCase().endsWith('.jar'));
    if (!jarFiles.length) {
      toast('请选择 .jar 文件', 'warning');
      return;
    }
    setUploading(true);
    let uploaded = 0;
    let failed = 0;
    const uploadedNames = [];
    let completed = 0;
    let nextIndex = 0;
    const concurrency = Math.min(4, jarFiles.length);

    async function uploadOne(file) {
      setUploadText(`上传中 ${completed}/${jarFiles.length}：${file.name}`);
      const form = new FormData();
      form.append('file', file);
      try {
        const res = await fetch('/api/jars', { method: 'POST', body: form });
        const data = await readActionResult(res);
        uploaded++;
        uploadedNames.push(normalizeJarName(data.name || file.name));
      } catch (error) {
        failed++;
        addLog(`JAR上传失败：${file.name} - ${error.message || '上传失败'}`, 'warning');
      } finally {
        completed++;
        setUploadText(`上传中 ${completed}/${jarFiles.length}`);
      }
    }

    async function uploadWorker() {
      while (nextIndex < jarFiles.length) {
        const file = jarFiles[nextIndex++];
        await uploadOne(file);
      }
    }

    await Promise.all(Array.from({ length: concurrency }, uploadWorker));
    setUploading(false);
    setUploadText('');
    let linkedServers;
    try {
      await loadJars();
      linkedServers = applyJarLinkage(uploadedNames, await loadServers());
    } catch (error) {
      toast(`已上传 ${uploaded} 个 JAR，刷新列表失败：${error.message}`, 'warning');
      return;
    }
    const suffix = linkedServers ? `，已自动关联 ${linkedServers} 台服务器` : '，暂无匹配服务器配置';
    toast(failed ? `上传成功 ${uploaded} 个，失败 ${failed} 个${suffix}` : `上传了 ${uploaded} 个JAR包${suffix}`, failed ? 'warning' : 'success');
  }

  async function deleteJars(names, confirmMessage) {
    const uniqueNames = Array.from(new Set(names)).filter((name) => jars.some((jar) => jar.name === name));
    if (!uniqueNames.length) {
      toast('请选择要删除的JAR包', 'warning');
      return;
    }
    if (confirmMessage && !confirm(confirmMessage)) return;

    const deletedNames = [];
    const failedNames = [];
    for (const name of uniqueNames) {
      try {
        const res = await fetch(`/api/jars/${encodeURIComponent(name)}`, { method: 'DELETE' });
        await readActionResult(res);
        deletedNames.push(name);
      } catch (error) {
        failedNames.push(`${name}: ${error.message || '删除失败'}`);
      }
    }

    await loadJars().catch((error) => toast(error.message, 'error'));
    if (deletedNames.length) {
      const deletedSet = new Set(deletedNames);
      setSelectedJars((prev) => new Set([...prev].filter((jar) => !deletedSet.has(jar))));
      setScheduleDraft((draft) => {
        const remainingJars = draft.jars.filter((jar) => !deletedSet.has(jar));
        const relatedServers = new Set();
        remainingJars.forEach((jar) => findServersForJar(jar).forEach((server) => relatedServers.add(server.ip)));
        return {
          ...draft,
          jars: remainingJars,
          servers: draft.servers.filter((ip) => relatedServers.has(ip))
        };
      });
    }

    if (failedNames.length) {
      toast(`删除成功 ${deletedNames.length} 个，失败 ${failedNames.length} 个`, deletedNames.length ? 'warning' : 'error');
      addLog(`JAR批量删除失败：${failedNames.join('；')}`, 'warning');
      return;
    }
    toast(deletedNames.length === 1 ? `删除成功：${deletedNames[0]}` : `已删除 ${deletedNames.length} 个JAR包`, 'success');
  }

  async function deleteJar(name) {
    await deleteJars([name], `确定删除 ${name} 吗？`);
  }

  async function deleteSelectedJars() {
    await deleteJars(selectedJarNames, `确定删除选中的 ${selectedJarNames.length} 个JAR包吗？`);
  }

  function toggleAllJars() {
    if (!jars.length) return;
    if (allJarsSelected) {
      setSelectedJars(new Set());
      return;
    }
    setSelectedJars(new Set(jars.map((jar) => jar.name)));
  }

  function openServerModal(server = null) {
    setScriptOptions([]);
    setUnmatchedScripts([]);
    setServerDraft(server
      ? { old_ip: server.ip, ip: server.ip, name: server.name || '', jars: (server.jars || []).map(normalizeServerJar) }
      : { old_ip: '', ip: '', name: '', jars: [] });
    setManualJarName('');
    setServerModalOpen(true);
  }

  function normalizeServerJar(jar) {
    return typeof jar === 'string'
      ? { name: jar, script: '', log_dir: '' }
      : { name: jar.name || '', script: jar.script || '', log_dir: jar.log_dir || '' };
  }

  function updateServerJar(index, patch) {
    setServerDraft((draft) => ({
      ...draft,
      jars: draft.jars.map((jar, i) => (i === index ? { ...jar, ...patch } : jar))
    }));
  }

  function removeServerJar(index) {
    setServerDraft((draft) => ({
      ...draft,
      jars: draft.jars.filter((_, i) => i !== index)
    }));
  }

  function addServerJar(name) {
    const trimmed = name.trim();
    if (!trimmed) return;
    setServerDraft((draft) => (
      draft.jars.some((jar) => jar.name === trimmed)
        ? draft
        : { ...draft, jars: [...draft.jars, { name: trimmed, script: '', log_dir: '' }] }
    ));
    setManualJarName('');
  }

  async function discoverServerJars() {
    if (!serverDraft.ip.trim()) {
      toast('请先输入服务器IP', 'warning');
      return;
    }
    toast('正在从服务器获取JAR包、脚本和日志目录...', 'info');
    const data = await fetch('/api/discover-jars', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ ip: serverDraft.ip.trim() })
    }).then(readActionResult).catch((error) => ({ error: error.message }));
    if (!data.success) {
      toast(data.error || '获取失败', 'error');
      return;
    }

    setScriptOptions((data.jars || []).map((jar) => jar.script).filter(Boolean));
    setUnmatchedScripts(data.unmatched_scripts || []);
    setServerDraft((draft) => {
      const byName = new Map(draft.jars.map((jar) => [jar.name, normalizeServerJar(jar)]));
      (data.jars || []).forEach((jar) => {
        const current = byName.get(jar.name) || { name: jar.name, script: '', log_dir: '' };
        byName.set(jar.name, {
          ...current,
          script: jar.script || current.script || '',
          log_dir: jar.log_dir || current.log_dir || ''
        });
      });
      return { ...draft, jars: Array.from(byName.values()) };
    });

    const needManual = (data.jars || []).filter((jar) => !jar.script).length;
    const unmatched = (data.unmatched_scripts || []).length;
    toast(`获取到 ${(data.jars || []).length} 个JAR，${needManual} 个需手动选择脚本，${unmatched} 个脚本未匹配`, needManual ? 'warning' : 'success');
  }

  async function saveServer() {
    const payload = {
      ...serverDraft,
      ip: serverDraft.ip.trim(),
      name: serverDraft.name.trim()
    };
    const method = serverDraft.old_ip ? 'PUT' : 'POST';
    try {
      await readActionResult(await fetch('/api/servers', {
        method,
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload)
      }));
      setServerModalOpen(false);
      await loadServers();
      toast('保存成功', 'success');
    } catch (error) {
      toast(error.message, 'error');
    }
  }

  async function deleteServerByIp(ip) {
    if (!ip || !confirm(`确定删除服务器 ${ip} 吗？`)) return;
    try {
      const res = await fetch('/api/servers', {
        method: 'DELETE',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ ip })
      });
      await readActionResult(res);
    } catch (error) {
      toast(error.message || '删除失败', 'error');
      return;
    }
    setServerModalOpen(false);
    toast('删除成功', 'success');
    await loadServers().catch((error) => toast(error.message, 'error'));
  }

  function setScheduleServers(values) {
    setScheduleDraft((draft) => ({ ...draft, servers: values }));
  }

  async function createScheduledTask() {
    if (!taskServers.length) {
      toast('请选择目标服务器', 'warning');
      return;
    }
    if (!taskJars.length) {
      toast('请先上传JAR包以自动关联定时任务', 'warning');
      return;
    }
    const time = normalizeScheduleTime(scheduleDraft.time);
    if (!scheduleDraft.date || !time) {
      toast('请选择日期，并输入有效时间，如 09:30', 'warning');
      return;
    }
    try {
      await readActionResult(await fetch('/api/scheduled-tasks', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          type: scheduleDraft.type,
          name: scheduleDraft.name,
          servers: taskServers.map((server) => server.ip),
          jars: taskJars,
          scheduled_at: `${scheduleDraft.date}T${time}:00`
        })
      }));
      setScheduleDraft((draft) => ({ ...draft, name: '', date: '', time: '' }));
      toast('定时任务创建成功', 'success');
      await loadScheduledTasks();
    } catch (error) {
      toast(error.message, 'error');
    }
  }

  async function deleteScheduledTask(taskId) {
    if (!confirm('确定删除或取消此定时任务？')) return;
    try {
      await readActionResult(await fetch(`/api/scheduled-tasks/${encodeURIComponent(taskId)}`, { method: 'DELETE' }));
      toast('任务已更新', 'success');
      await loadScheduledTasks();
    } catch (error) {
      toast(error.message, 'error');
    }
  }

  const visibleServers = filteredServers();
  const currentJarNames = jars.map((jar) => jar.name);
  const selectedJarNames = currentJarNames.filter((name) => selectedJars.has(name));
  const selectedServers = new Set(selectedJarNames.flatMap((name) => (
    findServersForJar(name).map((server) => server.ip)
  )));
  const allJarsSelected = currentJarNames.length > 0 && selectedJarNames.length === currentJarNames.length;
  const jarOptions = Array.from(new Set([
    ...jars.map((jar) => jar.name),
    ...servers.flatMap((server) => (server.jars || []).map(getJarName))
  ])).sort();
  const uploadedJars = new Set(scheduleDraft.jars);
  const scheduleServerOptions = servers.map((server) => ({
    ip: server.ip,
    jars: (server.jars || []).map((jar) => normalizeJarName(getJarName(jar))).filter((name) => uploadedJars.has(name))
  })).filter((server) => !uploadedJars.size || server.jars.length);
  const taskServers = scheduleServerOptions.filter((server) => scheduleDraft.servers.includes(server.ip));
  const selectedTaskJars = new Set(taskServers.flatMap((server) => server.jars));
  const taskJars = scheduleDraft.jars.filter((name) => selectedTaskJars.has(name));
  const availableScriptOptions = Array.from(new Set([...scriptOptions, ...unmatchedScripts])).sort();
  const pendingScheduled = scheduledTasks.filter((task) => task.status === 'pending').length;

  const content = (
    <div className="deployment-app">
      <header className="deployment-navbar">
        <div className="container">
          <div className="brand">
            <svg width="36" height="36" viewBox="0 0 36 36" fill="none" aria-hidden="true">
              <rect width="36" height="36" rx="10" fill="#355CF6" />
              <path d="m7 23 11 6 11-6M7 18l11 6 11-6" stroke="white" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" />
              <path d="m7 13 11-6 11 6-11 6z" fill="white" stroke="white" strokeWidth="1.5" strokeLinejoin="round" />
            </svg>
            部署管理平台
          </div>
          <SegmentedControl className="workspace-nav" label="功能区切换" size="lg" value={activeWorkspace} onChange={(value) => {
            if (value === 'bex5') setBex5Visited(true);
            setActiveWorkspace(value);
          }}>
            <SegmentedControlItem value="jar" label="JAR 后端" icon={<i className="bi bi-box-seam" aria-hidden="true" />} />
            <SegmentedControlItem value="bex5" label="BeX5 更新" icon={<i className="bi bi-window" aria-hidden="true" />} />
          </SegmentedControl>
          {!(settingsOpen || bex5SettingsOpen || serverModalOpen || logHistoryOpen || logDownloadOpen) && <ToastStack />}
          <div className="nav-tools">
            <IconButton id="darkModeToggle" label="深色模式" aria-pressed={darkMode} variant="ghost" size="lg"
              icon={<i className={`bi ${darkMode ? 'bi-sun' : 'bi-moon-stars'}`} aria-hidden="true" />}
              onClick={() => setDarkMode((value) => !value)} />
            <Button label={activeWorkspace === 'jar' ? 'JAR 设置' : 'BeX5 设置'} variant="secondary" size="lg"
              icon={<i className="bi bi-gear" aria-hidden="true" />} onClick={() => {
                if (activeWorkspace === 'jar') {
                  setSettingsError('');
                  setSettingsOpen(true);
                } else {
                  setBex5SettingsOpen(true);
                }
              }} />
          </div>
        </div>
      </header>

      <main className="container app-main" hidden={activeWorkspace !== 'jar'}>
        <div className="main-layout" data-panel={activeTab}>
          <section className="card servers-card">
            <div className="card-header">
              <h2><i className="bi bi-hdd-stack" aria-hidden="true" />服务器列表 <Badge label={visibleServers.length} /></h2>
              <div className="header-actions">
                <Button label="全部测试" variant="ghost" icon={<i className="bi bi-wifi" aria-hidden="true" />} onClick={testAllServers} />
                <Button label="添加" variant="secondary" icon={<i className="bi bi-plus-lg" aria-hidden="true" />} onClick={() => openServerModal()} />
              </div>
            </div>
            <div className="card-body">
              <div className="server-search-wrap">
                <i className="bi bi-search server-search-icon" />
                <input className="server-search-input" ref={serverSearchRef} aria-label="搜索服务器" value={serverSearch} onChange={(e) => setServerSearch(e.target.value)} placeholder="搜索服务器名称、IP、JAR 或脚本" />
                {serverSearch && <button type="button" className="server-search-clear" aria-label="清空搜索" onClick={() => {
                  setServerSearch('');
                  serverSearchRef.current.focus();
                }}><i className="bi bi-x-lg" aria-hidden="true" /></button>}
              </div>
              <div className="scroll-pane server-pane">
                {visibleServers.length === 0 ? <Empty icon="bi-hdd-network" text={serverSearch.trim() ? '没有匹配的服务器' : '暂无服务器，请点击添加'} /> : visibleServers.map((server) => (
                  <div key={server.ip} className={`server-item ${selectedServers.has(server.ip) ? 'selected' : ''}`} data-status={server._status || ''} onClick={() => toggleServer(server)}>
                    <div className="d-flex justify-content-between align-items-center">
                      <div className="d-flex align-items-center gap-2">
                        <input type="checkbox" className="form-check-input" aria-label={`选择服务器 ${server.ip}`} checked={selectedServers.has(server.ip)} onChange={() => toggleServer(server)} onClick={(e) => e.stopPropagation()} />
                        <span className="server-identity">
                          <span className="server-name-label" title={server.name}>{server.name || '未命名服务器'}</span>
                          <span className="ip-label">{server.ip}</span>
                        </span>
                        {server._status && <Badge variant={server._status === 'ok' ? 'success' : server._status === 'testing' ? 'warning' : 'error'}
                          label={server._status === 'ok' ? '在线' : server._status === 'testing' ? '测试中' : '离线'} />}
                      </div>
                      <div className="d-flex gap-1">
                        <ActionIcon type="restart" icon="bi-arrow-repeat" title="重启该服务器所有服务" onClick={(e) => { e.stopPropagation(); restartServer(server); }} />
                        <ActionIcon type="wifi" icon="bi-wifi" title="测试连接" onClick={(e) => { e.stopPropagation(); testConnection(server.ip); }} />
                        <ActionIcon type="edit" icon="bi-pencil" title="编辑" onClick={(e) => { e.stopPropagation(); openServerModal(server); }} />
                        <ActionIcon type="delete" icon="bi-trash3" title="删除" onClick={(e) => { e.stopPropagation(); deleteServerByIp(server.ip); }} />
                      </div>
                    </div>
                    {(server.jars || []).length > 0 && (
                      <div className="server-jars">
                        {(server.visibleJars || server.jars || []).map((jar) => {
                          const name = getJarName(jar);
                          const hasFile = jars.some((file) => file.name === name);
                          return (
                            <div key={name} className="server-jar-row">
                              <button type="button" className="jar-restart" title={`重启 ${name}`} onClick={(e) => { e.stopPropagation(); restartJar(server.ip, name); }}>
                                <i className="bi bi-arrow-repeat" aria-hidden="true" />
                                <span className="jar-name-text">{name}</span>
                                <span className={`jar-local-tag ${hasFile ? 'has' : 'missing'}`}>{hasFile ? '本地有' : '本地无'}</span>
                              </button>
                              <button type="button" className="jar-row-action" title="下载日志" aria-label={`下载日志 ${server.ip} ${name}`} onClick={(e) => { e.stopPropagation(); openLogDownload(server.ip, name); }}>
                                <i className="bi bi-file-earmark-arrow-down" aria-hidden="true" />
                              </button>
                            </div>
                          );
                        })}
                      </div>
                    )}
                  </div>
                ))}
              </div>
            </div>
          </section>

          <section className="card jars-card">
            <div className="card-header">
              <h2><i className="bi bi-box-seam" aria-hidden="true" />JAR 包列表 <Badge label={jars.length} /></h2>
              <div className="header-actions">
                <Button label={allJarsSelected ? '取消全选' : '全选'} variant="ghost" isDisabled={!jars.length} onClick={toggleAllJars} />
                <Button label={selectedJarNames.length ? `删除选中 (${selectedJarNames.length})` : '删除选中'} variant="ghost" className="delete-selected"
                  icon={<i className="bi bi-trash3" aria-hidden="true" />} isDisabled={!selectedJarNames.length} onClick={deleteSelectedJars} />
                <Button label="上传" variant="primary" icon={<i className="bi bi-upload" aria-hidden="true" />} isDisabled={uploading} onClick={() => fileInputRef.current?.click()} />
              </div>
              <input ref={fileInputRef} type="file" hidden multiple accept=".jar" onChange={async (e) => { await uploadFiles(e.target.files); e.target.value = ''; }} />
            </div>
            <div className="card-body scroll-pane jar-pane" onDragOver={(e) => e.preventDefault()} onDrop={(e) => { e.preventDefault(); uploadFiles(e.dataTransfer.files); }}>
              <button type="button" className="drop-zone" disabled={uploading} onClick={() => fileInputRef.current?.click()}>
                {uploading ? <><span className="spinner-border spinner-border-sm" />{uploadText || '上传中…'}</> : <>
                  <i className="bi bi-cloud-arrow-up" aria-hidden="true" />
                  <span>拖拽 JAR 包到此处，或<strong>点击上传</strong></span>
                </>}
              </button>
              {jars.map((jar) => {
                const related = servers.filter((server) => (server.jars || []).some((item) => getJarName(item) === jar.name));
                return (
                  <div key={jar.name} className={`jar-item ${selectedJars.has(jar.name) ? 'selected' : ''}`} onClick={() => toggleSet(setSelectedJars, jar.name)}>
                    <input type="checkbox" className="form-check-input" aria-label={`选择 ${jar.name}`} checked={selectedJars.has(jar.name)} onChange={() => toggleSet(setSelectedJars, jar.name)} onClick={(e) => e.stopPropagation()} />
                    <i className="bi bi-file-earmark-zip jar-file-icon" aria-hidden="true" />
                    <div className="flex-grow-1 overflow-hidden">
                      <div className="jar-name text-truncate" title={jar.name}>{jar.name}</div>
                      <div className="jar-meta">{formatSize(jar.size)} · {related.length ? related.map((server) => server.ip).join(', ') : '未关联服务器'}</div>
                    </div>
                    <ActionIcon type="restart" icon="bi-arrow-repeat" title="重启关联服务" onClick={(e) => { e.stopPropagation(); restartJarForFile(jar.name); }} />
                    <ActionIcon type="delete" icon="bi-trash3" title="删除JAR" onClick={(e) => { e.stopPropagation(); deleteJar(jar.name); }} />
                  </div>
                );
              })}
            </div>
          </section>
          <section className="card control-card">
            <div className="card-header panel-tabs-header">
              <TabList role="tablist" aria-label="部署操作" size="lg" value={activeTab} onChange={(value) => value === 'scheduled' ? openScheduledTab() : setActiveTab(value)}>
                <Tab id="deploy-tab" panelId="deploy-panel" value="deploy" icon={<i className="bi bi-play-circle" aria-hidden="true" />} label="部署控制" />
                <Tab id="history-tab" panelId="history-panel" value="history" icon={<i className="bi bi-clock-history" aria-hidden="true" />} label="历史记录" />
                <Tab id="scheduled-tab" panelId="scheduled-panel" value="scheduled" icon={<i className="bi bi-calendar-check" aria-hidden="true" />} label="定时任务"
                  endContent={pendingScheduled > 0 ? <Badge label={pendingScheduled} variant="info" /> : null} />
              </TabList>
              <span className="operation-progress me-3" role="status">{busy && <><span className="spinner-border spinner-border-sm" aria-hidden="true" />任务执行中</>}</span>
            </div>

            {activeTab === 'deploy' && (
              <div className="tab-panel deploy-panel" role="tabpanel" id="deploy-panel" aria-labelledby="deploy-tab">
                <div className="log-header">
                  <span><i className="bi bi-terminal" aria-hidden="true" />部署日志</span>
                  <span className="log-connection" data-connected={connected}>{connected ? '已连接' : '未连接'}</span>
                  <div className="log-header-actions">
                    <button type="button" onClick={openLogHistory} title="查看本地日志"><i className="bi bi-clock-history" aria-hidden="true" /> 历史</button>
                    <button type="button" onClick={() => setLogs([])} title="清空日志" aria-label="清空日志"><i className="bi bi-trash3" aria-hidden="true" /></button>
                  </div>
                </div>
                <div className="log-container" ref={logRef} tabIndex={0} aria-label="部署日志" role="log">
                  {logs.length ? logs.map((log, index) => <div key={index} className={`log-entry log-${log.level}`}>
                    {log.time && <time>{log.time}</time>}{log.message}
                  </div>) : <div className="log-info">等待部署…</div>}
                </div>
                <div className="deploy-actions">
                  <span className="selected-info">已选 <strong>{selectedServers.size}</strong> 台服务器 <span>·</span> <strong>{selectedJarNames.length}</strong> 个 JAR 包</span>
                  <div className="header-actions">
                    {busyAction === 'deploy' && <Button variant="destructive" size="lg" label="停止部署" icon={<i className="bi bi-stop-circle" aria-hidden="true" />} onClick={stopDeploy} />}
                    <Button variant="secondary" size="lg" label="重启服务" icon={<i className="bi bi-arrow-repeat" aria-hidden="true" />} isDisabled={busy || !selectedServers.size || !selectedJars.size} onClick={startRestart} />
                    <Button variant="primary" size="lg" label="开始部署" icon={<i className="bi bi-rocket-takeoff" aria-hidden="true" />} isDisabled={busy || !selectedServers.size || !selectedJars.size} onClick={startDeploy} />
                  </div>
                </div>
              </div>
            )}

            {activeTab === 'history' && (
              <div className="card-body scroll-pane history-pane tab-panel" role="tabpanel" id="history-panel" aria-labelledby="history-tab">
                {!history.length ? <Empty icon="bi-clock-history" text="暂无历史记录" /> : history.slice(0, 30).map((row) => {
                  const isOk = ['done', 'restart', 'completed'].includes(String(row.status || '').split(':').pop());
                  return (
                    <div className={`list-group-item history-card ${isOk ? 'is-ok' : 'is-fail'}`} key={row.id || row.created_at}>
                      <div className="d-flex justify-content-between align-items-center mb-1">
                        <strong className={isOk ? 'text-success' : 'text-danger'}>
                          <i className={`bi ${isOk ? 'bi-check-circle-fill' : 'bi-x-circle-fill'} me-1`} aria-hidden="true" />
                          {row.status}
                        </strong>
                        <small className="text-muted">{row.created_at || ''}</small>
                      </div>
                      <div className="small text-muted">服务器: {(row.servers || []).join(', ') || '-'}</div>
                      <div className="small text-muted">JAR: {(row.jars || []).join(', ') || '-'}</div>
                      <div className="small history-summary">成功 {row.success_count}，失败 {row.fail_count}，耗时 {row.duration_seconds || 0}s</div>
                    </div>
                  );
                })}
              </div>
            )}

            {activeTab === 'scheduled' && (
              <ScheduledPanel
                draft={scheduleDraft}
                setDraft={setScheduleDraft}
                serverOptions={scheduleServerOptions}
                taskJars={taskJars}
                setScheduleServers={setScheduleServers}
                createScheduledTask={createScheduledTask}
                tasks={scheduledTasks}
                deleteScheduledTask={deleteScheduledTask}
              />
            )}
          </section>
        </div>
      </main>

      {bex5Visited && <BeX5Panel active={activeWorkspace === 'bex5'} settingsOpen={bex5SettingsOpen} onOpenSettings={() => setBex5SettingsOpen(true)} onCloseSettings={() => setBex5SettingsOpen(false)} />}

      {settingsOpen && activeWorkspace === 'jar' && (
        <Modal
          title="JAR 设置"
          icon="bi-gear"
          onClose={() => setSettingsOpen(false)}
          footer={<><Button variant="secondary" onClick={() => setSettingsOpen(false)} label="取消" /><Button variant="primary" type="submit" form={settingsFormId} isDisabled={settingsSaving} label={settingsSaving ? '正在保存…' : '保存配置'} /></>}
        >
          <div role="alert">{settingsError && <p className="alert alert-danger py-2">{settingsError}</p>}</div>
          <form id={settingsFormId} onSubmit={saveSettings}>
            <div className="settings-grid">
              <label className="form-field"><span>连接方式</span><select className="form-select" data-initial-focus value={settings.connection_mode || 'direct'} onChange={(e) => setSettings((data) => ({ ...data, connection_mode: e.target.value }))}><option value="direct">直连</option><option value="jump">单级跳板</option></select></label>
              <label className="form-field"><span>目标服务器端口</span><input className="form-control" type="number" min="1" max="65535" value={settings.server_port ?? '22'} onChange={(e) => setSettings((data) => ({ ...data, server_port: e.target.value }))} /></label>
              <label className="form-field"><span>主机密钥策略</span><select className="form-select" value={settings.host_key_policy || 'accept-new'} onChange={(e) => setSettings((data) => ({ ...data, host_key_policy: e.target.value }))}><option value="accept-new">首次接受并记录</option><option value="strict">仅已知主机</option></select></label>
            </div>
            {settings.connection_mode === 'jump' && <div className="settings-grid"><label className="form-field"><span>跳板机地址</span><input className="form-control" value={settings.jump_host || ''} onChange={(e) => setSettings((data) => ({ ...data, jump_host: e.target.value }))} /></label><label className="form-field"><span>跳板机端口</span><input className="form-control" type="number" min="1" max="65535" value={settings.jump_port ?? '22'} onChange={(e) => setSettings((data) => ({ ...data, jump_port: e.target.value }))} /></label></div>}
            <AuthFields prefix="server" title="目标服务器认证" settings={settings} setSettings={setSettings} />
            {settings.connection_mode === 'jump' && <AuthFields prefix="jump" title="跳板机认证" settings={settings} setSettings={setSettings} />}
            <div className="settings-grid">
              {settingsFields.map(([key, label, type, placeholder]) => (
                <label className="form-field" key={key}>
                  <span>{label}</span>
                  <input className="form-control" type={type} placeholder={placeholder} value={settings[key] || ''} onChange={(e) => setSettings((data) => ({ ...data, [key]: e.target.value }))} />
                </label>
              ))}
            </div>
          </form>
        </Modal>
      )}

      {serverModalOpen && (
        <Modal
          title={serverDraft.old_ip ? '编辑服务器' : '添加服务器'}
          icon="bi-server"
          onClose={() => setServerModalOpen(false)}
          footer={<>{serverDraft.old_ip && <Button variant="destructive" className="me-auto" onClick={() => deleteServerByIp(serverDraft.old_ip)} label="删除" />}<Button variant="secondary" onClick={() => setServerModalOpen(false)} label="取消" /><Button variant="primary" onClick={saveServer} label="保存" /></>}
        >
          <div className="settings-grid mb-3">
            <label className="form-field">
              <span>服务器名称/用途</span>
              <input className="form-control" value={serverDraft.name} onChange={(e) => setServerDraft((draft) => ({ ...draft, name: e.target.value }))} placeholder="例如：GIS服务 / 查询服务 / 批处理服务" />
            </label>
            <label className="form-field">
              <span>服务器IP</span>
              <input className="form-control" data-initial-focus value={serverDraft.ip} onChange={(e) => setServerDraft((draft) => ({ ...draft, ip: e.target.value }))} placeholder="10.0.0.2" />
            </label>
          </div>
          <div className="jar-config-toolbar">
            <div className="uploaded-jar-strip">
              {jars.length ? jars.map((jar) => (
                <button type="button" className="jar-uploaded-badge" key={jar.name} onClick={() => addServerJar(jar.name)}>+ {jar.name}</button>
              )) : <span className="text-muted small">暂无已上传JAR包</span>}
            </div>
            <div className="jar-add-row">
              <input
                className="form-control form-control-sm"
                aria-label="JAR 包名"
                value={manualJarName}
                onChange={(e) => setManualJarName(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key !== 'Enter' || e.nativeEvent.isComposing || e.nativeEvent.keyCode === 229) return;
                  e.preventDefault();
                  addServerJar(manualJarName);
                }}
                placeholder="输入JAR包名后回车添加"
              />
              <button type="button" className="btn btn-sm btn-outline-primary" onClick={() => addServerJar(manualJarName)}>添加</button>
              <button type="button" className="btn btn-sm btn-outline-success" onClick={discoverServerJars}><i className="bi bi-search me-1" />自动获取</button>
            </div>
          </div>
          <div className="jar-config-list">
            {serverDraft.jars.length ? serverDraft.jars.map((jar, index) => (
              <div className="jar-config-card" key={`${jar.name}-${index}`}>
                <div className="jar-config-header">
                  <i className="bi bi-box-seam" />
                  <strong title={jar.name}>{jar.name}</strong>
                  <button type="button" className="action-icon delete" title="删除" onClick={() => removeServerJar(index)}><i className="bi bi-x-lg" /></button>
                </div>
                <label className="jar-config-field">
                  <span>脚本</span>
                  {availableScriptOptions.length && !jar.script ? (
                    <select className="form-select form-select-sm" value={jar.script} onChange={(e) => updateServerJar(index, { script: e.target.value })}>
                      <option value="">-- 选择脚本 --</option>
                      {availableScriptOptions.map((script) => <option key={script} value={script}>{script}</option>)}
                    </select>
                  ) : (
                    <input className="form-control form-control-sm" value={jar.script || ''} onChange={(e) => updateServerJar(index, { script: e.target.value })} placeholder="脚本文件名" />
                  )}
                </label>
                <label className="jar-config-field">
                  <span>日志</span>
                  <input className="form-control form-control-sm" value={jar.log_dir || ''} onChange={(e) => updateServerJar(index, { log_dir: e.target.value })} placeholder="日志子目录名" />
                </label>
              </div>
            )) : <Empty icon="bi-box-seam" text="暂无关联JAR，可手动添加或自动获取" />}
          </div>
        </Modal>
      )}

      {logHistoryOpen && (
        <LocalLogHistoryModal
          files={localLogFiles}
          viewLocalLog={viewLocalLog}
          onClose={() => setLogHistoryOpen(false)}
        />
      )}

      {logDownloadOpen && (
        <LogDownloadModal
          info={logDownloadInfo}
          files={logFiles}
          selected={selectedLogFiles}
          saveDir={logSaveDir}
          loading={logLoading}
          downloading={logDownloading}
          conflicts={logConflicts}
          setSaveDir={setLogSaveDir}
          toggleFile={toggleLogFile}
          selectAll={selectAllLogFiles}
          clearSelection={clearLogFileSelection}
          browseDir={browseLogSaveDir}
          startDownload={startLogDownload}
          confirmDownload={doLogDownload}
          onClose={() => setLogDownloadOpen(false)}
        />
      )}
    </div>
  );
  return (
    <Theme theme={neutralTheme} mode={darkMode ? 'dark' : 'light'}>
      <ToastContext.Provider value={toasts}>{content}</ToastContext.Provider>
    </Theme>
  );
}

function ActionIcon({ type, icon, title, onClick }) {
  return <button className={`action-icon ${type}`} title={title} aria-label={title} onClick={onClick}><i className={`bi ${icon}`} /></button>;
}

function LocalLogHistoryModal({ files, viewLocalLog, onClose }) {
  return (
    <Modal
      title="本地日志"
      icon="bi-clock-history"
      onClose={onClose}
      footer={<button className="btn btn-outline-secondary" onClick={onClose}>关闭</button>}
    >
      <div className="log-history-list">
        {!files.length ? <Empty icon="bi-file-earmark-text" text="暂无本地日志文件" /> : files.slice(0, 40).map((file) => (
          <button key={file} type="button" className="log-history-row" onClick={() => viewLocalLog(file)}>
            <i className="bi bi-file-earmark-text" />
            <span>{file}</span>
          </button>
        ))}
      </div>
    </Modal>
  );
}

function LogDownloadModal({ info, files, selected, saveDir, loading, downloading, conflicts, setSaveDir, toggleFile, selectAll, clearSelection, browseDir, startDownload, confirmDownload, onClose }) {
  const saveDirectoryId = useId();
  const totalSize = files.reduce((sum, file) => sum + Number(file.size || 0), 0);
  return (
    <Modal
      title="下载日志"
      icon="bi-file-earmark-arrow-down"
      onClose={onClose}
      footer={<>
        <button className="btn btn-outline-secondary" onClick={onClose}>关闭</button>
        {conflicts.length ? (
          <>
            <button className="btn btn-danger" onClick={() => confirmDownload('overwrite')}>覆盖同名文件</button>
            <button className="btn btn-warning" onClick={() => confirmDownload('rename')}>重命名保留</button>
          </>
        ) : (
          <button className="btn btn-primary" disabled={loading || downloading || !selected.size} onClick={startDownload}>下载选中文件</button>
        )}
      </>}
    >
      <div className="log-modal-title">{info?.jarName || '-'} <span>{info?.serverIp || ''}</span></div>
      <div className="log-modal-meta">日志目录: {info?.logDir || '-'}</div>
      <div className="log-file-toolbar">
        <span>{files.length ? `共 ${files.length} 个文件 (${formatSize(totalSize)})` : '今天没有日志文件'}</span>
        <div>
          <button type="button" onClick={selectAll}>全选</button>
          <button type="button" onClick={clearSelection}>取消</button>
        </div>
      </div>
      <div className="log-file-list">
        {loading ? <Empty icon="bi-hourglass-split" text="正在加载日志文件..." /> : files.map((file) => (
          <label className="log-file-row" key={file.relpath}>
            <input type="checkbox" checked={selected.has(file.relpath)} onChange={() => toggleFile(file.relpath)} />
            <span className="log-file-name">{file.relpath}</span>
            <span>{formatSize(Number(file.size || 0))}</span>
            <span>{file.mtime}</span>
          </label>
        ))}
      </div>
      <div className="input-group mt-3">
        <label className="input-group-text" htmlFor={saveDirectoryId}>保存到</label>
        <input className="form-control" id={saveDirectoryId} value={saveDir} onChange={(e) => setSaveDir(e.target.value)} placeholder="输入或选择保存目录路径" />
        <button className="btn btn-outline-secondary" type="button" aria-label="选择保存目录" onClick={browseDir}><i className="bi bi-folder2-open" /></button>
      </div>
      {!!conflicts.length && (
        <div className="log-conflict-panel mt-3">
          <strong>文件冲突</strong>
          <span>以下 {conflicts.length} 个文件已存在: {conflicts.join(', ')}</span>
        </div>
      )}
    </Modal>
  );
}

function ScheduledPanel({ draft, setDraft, serverOptions, taskJars, setScheduleServers, createScheduledTask, tasks, deleteScheduledTask }) {
  const statusMap = {
    pending: ['bg-warning text-dark', '等待中'],
    running: ['bg-primary', '执行中'],
    completed: ['bg-success', '已完成'],
    failed: ['bg-danger', '失败'],
    cancelled: ['bg-secondary', '已取消'],
    interrupted: ['bg-warning text-dark', '已中断'],
    expired: ['bg-dark', '已过期']
  };
  const typeMap = { deploy: '部署', restart: '重启' };

  return (
    <div className="tab-panel scheduled-panel" role="tabpanel" id="scheduled-panel" aria-labelledby="scheduled-tab">
      <div className="card-body scheduled-form">
        <div className="schedule-toolbar">
          <div className="schedule-type">
            <label><input type="radio" name="scheduleType" checked={draft.type === 'deploy'} onChange={() => setDraft((data) => ({ ...data, type: 'deploy' }))} />部署更新</label>
            <label><input type="radio" name="scheduleType" checked={draft.type === 'restart'} onChange={() => setDraft((data) => ({ ...data, type: 'restart' }))} />仅重启</label>
          </div>
          <input className="form-control form-control-sm" aria-label="任务名称（可选）" value={draft.name} onChange={(e) => setDraft((data) => ({ ...data, name: e.target.value }))} placeholder="任务名称（可选）" />
          <input type="date" className="form-control form-control-sm date-input" aria-label="执行日期" value={draft.date} onChange={(e) => setDraft((data) => ({ ...data, date: e.target.value }))} />
          <ScheduleTimeInput className="form-control form-control-sm time-input" aria-label="执行时间（HH:MM）" value={draft.time} onChange={(e) => setDraft((data) => ({ ...data, time: e.target.value }))} />
          <Button variant="primary" label="创建任务" onClick={createScheduledTask} icon={<i className="bi bi-plus-lg" aria-hidden="true" />} />
        </div>
        <div className="row g-2">
          <div className="col-md-6">
            <label className="form-label small mb-1" htmlFor="schedule-targets">目标服务器</label>
            <select id="schedule-targets" className="form-select form-select-sm schedule-multi-select" multiple value={draft.servers} onChange={(e) => setScheduleServers(Array.from(e.target.selectedOptions).map((opt) => opt.value))}>
              {serverOptions.map((server) => (
                <option key={server.ip} value={server.ip}>
                  {server.ip} ({server.jars.length}个JAR){draft.servers.includes(server.ip) && ' · 已选'}
                </option>
              ))}
            </select>
          </div>
          <div className="col-md-6">
            <label className="form-label small mb-1" htmlFor="schedule-jars">JAR包</label>
            <select id="schedule-jars" className="form-select form-select-sm schedule-multi-select schedule-jar-select" multiple size={10} value={taskJars} disabled title="按目标服务器自动筛选已上传的JAR包">
              {taskJars.length
                ? taskJars.map((jar) => <option key={jar} value={jar}>{jar}</option>)
                : <option value="">{draft.jars.length ? '选择目标服务器后显示关联包' : '上传JAR后自动关联'}</option>}
            </select>
            <div className="schedule-readonly-note">仅显示所选服务器关联的已上传JAR包。</div>
          </div>
        </div>
      </div>
      <div className="card-body scroll-pane scheduled-pane">
        {!tasks.length ? <Empty icon="bi-calendar-check" text="暂无定时任务" /> : tasks.slice().sort((a, b) => b.id.localeCompare(a.id)).map((task) => {
          const [cls, label] = statusMap[task.status] || ['bg-secondary', task.status];
          const time = task.scheduled_at ? task.scheduled_at.replace('T', ' ').slice(0, 16) : '-';
          return (
            <div className="scheduled-row" key={task.id}>
              <strong>{task.name}</strong>
              <span className="badge schedule-type-badge">{typeMap[task.type] || task.type}</span>
              <span className="small text-muted">{(task.servers || []).join(', ')}</span>
              <span className="small text-muted">{(task.jars || []).length}个JAR</span>
              <span className="small">{time}</span>
              <span className={`badge ${cls}`}>{label}</span>
              {task.error && <span className="small text-danger" title={task.error}>{task.error.slice(0, 20)}</span>}
              {task.status !== 'running' && <ActionIcon type="delete" icon="bi-x-lg" title={task.status === 'pending' ? '取消任务' : '删除记录'} onClick={() => deleteScheduledTask(task.id)} />}
            </div>
          );
        })}
      </div>
    </div>
  );
}
