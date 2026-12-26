import { useEffect, useRef, useState } from 'react';
import { Badge } from '@astryxdesign/core/Badge';
import { Button } from '@astryxdesign/core/Button';
import { TabList, Tab } from '@astryxdesign/core/TabList';
import { Empty, Modal, ScheduleTimeInput, normalizeScheduleTime } from './Ui.jsx';

const modeNames = { 0: '连接测试', 1: '仅前端', 2: '仅模型', 3: '前端 + 模型', 4: '单文件' };
const statusNames = { idle: '未开始', pending: '等待中', running: '执行中', completed: '已完成', failed: '失败', cancelled: '已取消', expired: '已过期' };
const statusStyles = { completed: 'success', running: 'info', pending: 'warning', failed: 'error' };
const initialConfig = { host: '', port: 22, user: 'root', password: '', configured: false };

function newDraft() {
  return { kind: 'archive', distFile: null, modelFile: null, files: [], basePath: '/home/Bex5_v3.9/model/', name: '', date: '', time: '' };
}

function scopeName(draft) {
  if (draft.kind === 'single') return draft.files.length ? `单文件 · ${draft.files.length} 个文件` : '请选择要更新的文件';
  if (draft.distFile && draft.modelFile) return '前端 + 模型';
  if (draft.distFile) return '仅前端';
  if (draft.modelFile) return '仅模型';
  return '至少选择一个 ZIP 包';
}

function hasFiles(draft) {
  return draft.kind === 'single' ? draft.files.length > 0 : Boolean(draft.distFile || draft.modelFile);
}

function makeForm(draft) {
  const form = new FormData();
  form.append('kind', draft.kind);
  if (draft.kind === 'archive') {
    if (!hasFiles(draft)) throw new Error('请至少选择一个前端或模型 ZIP 包');
    for (const [key, file] of [['dist_zip', draft.distFile], ['model_zip', draft.modelFile]]) {
      if (file) {
        if (!file.name.toLowerCase().endsWith('.zip')) throw new Error('前端和模型压缩包必须是 ZIP 文件');
        form.append(key, file);
      }
    }
  } else {
    if (!draft.files.length) throw new Error('请选择要更新的文件');
    if (!draft.basePath.trim()) throw new Error('请输入模型根路径');
    if (draft.files.some((item) => !item.path.trim())) throw new Error('请为每个文件填写目标路径');
    draft.files.forEach((item) => form.append('files', item.file));
    form.append('base_path', draft.basePath.trim().replace(/\\/g, '/').replace(/\/+$/, ''));
    form.append('rel_paths', JSON.stringify(draft.files.map((item) => item.path.trim())));
  }
  return form;
}

async function api(path, options) {
  const response = await fetch(`/api/bex5${path}`, options);
  const data = await response.json().catch(() => ({}));
  if (!response.ok || data.success === false) {
    const error = new Error(data.error || `请求失败 (${response.status})`);
    error.data = data;
    throw error;
  }
  return data;
}

function ArchiveInput({ id, label, hint, value, onChange, disabled }) {
  const inputRef = useRef(null);
  useEffect(() => {
    if (!inputRef.current) return;
    const transfer = new DataTransfer();
    if (value) transfer.items.add(value);
    inputRef.current.files = transfer.files;
  }, [value]);
  return (
    <div className={`bex5-file-slot ${value ? 'has-file' : ''}`}>
      <div className="bex5-slot-heading">
        <label htmlFor={id}><i className="bi bi-file-earmark-zip" aria-hidden="true" /> {label}</label>
        {value && <button type="button" className="btn btn-sm btn-link" disabled={disabled} onClick={() => onChange(null)} aria-label={`清除${label}`}>清除</button>}
      </div>
      <div className="bex5-zip-picker form-control form-control-sm">
        <span aria-hidden="true">{value ? '替换文件' : '选择文件'}</span>
        <span id={`${id}-name`}>{value?.name || '未选择'}</span>
        <input id={id} ref={inputRef} type="file" aria-describedby={`${id}-name`} accept=".zip" disabled={disabled} onChange={(event) => onChange(event.target.files[0] || null)} />
      </div>
      <span className="bex5-help">{hint}</span>
    </div>
  );
}

function UpdateForm({ draft, onChange, disabled, prefix }) {
  const singleRef = useRef(null);
  useEffect(() => {
    if (!singleRef.current) return;
    const transfer = new DataTransfer();
    draft.files.forEach((item) => transfer.items.add(item.file));
    singleRef.current.files = transfer.files;
  }, [draft.files, draft.kind]);
  function update(key, value) {
    onChange((current) => ({ ...current, [key]: value }));
  }
  return (
    <div className="bex5-update-form">
      <fieldset className="bex5-kind" disabled={disabled}>
        <legend className="visually-hidden">更新类型</legend>
        <label><input type="radio" name={`${prefix}-kind`} checked={draft.kind === 'archive'} onChange={() => update('kind', 'archive')} /> 压缩包更新</label>
        <label><input type="radio" name={`${prefix}-kind`} checked={draft.kind === 'single'} onChange={() => update('kind', 'single')} /> 单文件更新</label>
      </fieldset>
      {draft.kind === 'archive' ? (
        <div className="bex5-file-grid">
          <ArchiveInput id={`${prefix}-dist`} label="前端压缩包" hint="dist.zip，选传" value={draft.distFile} onChange={(value) => update('distFile', value)} disabled={disabled} />
          <ArchiveInput id={`${prefix}-model`} label="模型压缩包" hint="model.zip，选传" value={draft.modelFile} onChange={(value) => update('modelFile', value)} disabled={disabled} />
        </div>
      ) : (
        <div className="bex5-single-form">
          <label className="form-field"><span>选择文件（可多选）</span><input ref={singleRef} className="form-control" type="file" multiple disabled={disabled} onChange={(event) => update('files', Array.from(event.target.files).map((file) => ({ file, path: file.name.normalize('NFKC').replace(/(?:\s*\(\d+\))+(?=\.[^.]+$)/g, '') })))} /></label>
          <label className="form-field"><span>模型根路径</span><input className="form-control" value={draft.basePath} disabled={disabled} onChange={(event) => update('basePath', event.target.value.replace(/\\/g, '/'))} /></label>
          {draft.files.map((item, index) => (
            <label className="form-field bex5-file-path" key={`${item.file.name}-${index}`}>
              <span>{item.file.name} 的相对路径</span>
              <input className="form-control" value={item.path} disabled={disabled} onChange={(event) => update('files', draft.files.map((entry, entryIndex) => entryIndex === index ? { ...entry, path: event.target.value.replace(/\\/g, '/') } : entry))} />
              <small>目标：{draft.basePath.trim().replace(/\\/g, '/').replace(/\/+$/, '')}/{item.path.trim()}</small>
            </label>
          ))}
        </div>
      )}
      <div className="bex5-scope" role="status">
        <span>本次更新范围</span><strong>{scopeName(draft)}</strong>
        <p>{draft.kind === 'single' ? '不停服、不备份；上传后修改版本号并清缓存。' : '按所选文件自动执行备份和更新。涉及模型时编译 BIZ、UI 并清缓存；两个包一起更新只停启一次 Tomcat。'}</p>
      </div>
    </div>
  );
}

export default function BeX5Panel({ active, settingsOpen, onOpenSettings, onCloseSettings }) {
  const [tab, setTab] = useState('immediate');
  const [config, setConfig] = useState(initialConfig);
  const [configDraft, setConfigDraft] = useState(initialConfig);
  const [configLoaded, setConfigLoaded] = useState(false);
  const [immediate, setImmediate] = useState(newDraft);
  const [scheduled, setScheduled] = useState(newDraft);
  const [tasks, setTasks] = useState([]);
  const [operation, setOperation] = useState({ status: 'idle', revision: -1, logs: [] });
  const [submitting, setSubmitting] = useState(false);
  const [saving, setSaving] = useState(false);
  const [confirmingHost, setConfirmingHost] = useState(false);
  const [message, setMessage] = useState(null);
  const [settingsMessage, setSettingsMessage] = useState(null);
  const [importFile, setImportFile] = useState(null);
  const [connected, setConnected] = useState(false);
  const logRef = useRef(null);
  const busy = operation.status === 'running';

  function showError(error) {
    setMessage({ type: 'danger', text: error.message });
  }

  function mergeStatus(data) {
    setOperation((previous) => {
      const sameInstance = data.instance_id === previous.instance_id;
      if (sameInstance && data.revision < previous.revision) return previous;
      const same = sameInstance && data.operation_id === previous.operation_id;
      const logs = new Map((same ? previous.logs : []).map((entry) => [entry.id, entry]));
      (data.logs || []).forEach((entry) => logs.set(entry.id, entry));
      return { ...(sameInstance ? previous : {}), ...data, logs: [...logs.values()].sort((a, b) => a.id - b.id).slice(-500) };
    });
  }

  async function refreshStatus() {
    mergeStatus(await api('/status'));
  }

  async function refreshTasks() {
    setTasks(await api('/scheduled-tasks'));
  }

  useEffect(() => {
    api('/config').then((data) => { setConfig(data); setConfigDraft(data); setConfigLoaded(true); }).catch(showError);
    refreshTasks().catch(showError);
    refreshStatus().catch(showError);
    if (!window.io) return;
    const socket = window.io('/bex5');
    socket.on('connect', () => { setConnected(true); refreshStatus().catch(showError); refreshTasks().catch(showError); });
    socket.on('disconnect', () => setConnected(false));
    socket.on('connect_error', () => setConnected(false));
    socket.on('operation_started', mergeStatus);
    socket.on('operation_done', (data) => { mergeStatus(data); refreshTasks().catch(showError); });
    socket.on('scheduled_task_update', () => refreshTasks().catch(showError));
    socket.on('log', (entry) => setOperation((previous) => {
      if (entry.operation_id !== previous.operation_id || previous.logs.some((item) => item.id === entry.id)) return previous;
      return { ...previous, logs: [...previous.logs, entry].slice(-500) };
    }));
    return () => socket.disconnect();
  }, []);

  useEffect(() => {
    if (!active) return;
    refreshStatus().catch(showError);
    const timer = setInterval(() => { refreshStatus().catch(showError); refreshTasks().catch(showError); }, 5000);
    return () => clearInterval(timer);
  }, [active]);

  useEffect(() => {
    if (active && logRef.current) logRef.current.scrollTop = logRef.current.scrollHeight;
  }, [operation.logs, active]);

  useEffect(() => {
    if (settingsOpen) {
      setConfigDraft(config);
      setImportFile(null);
      setSettingsMessage(null);
    }
  }, [settingsOpen]);

  async function submit(event) {
    event.preventDefault();
    setMessage(null);
    const isScheduled = tab === 'scheduled';
    const draft = isScheduled ? scheduled : immediate;
    try {
      const form = makeForm(draft);
      if (isScheduled) {
        const time = normalizeScheduleTime(draft.time);
        if (!draft.date || !time) throw new Error('请选择日期，并输入 24 小时制时间');
        const scheduledAt = `${draft.date}T${time}`;
        if (new Date(scheduledAt).getTime() <= Date.now()) throw new Error('请选择晚于当前时间的执行时间');
        form.append('name', draft.name.trim());
        form.append('scheduled_at', scheduledAt);
      }
      setSubmitting(true);
      const path = isScheduled ? '/scheduled-tasks' : draft.kind === 'single' ? '/deploy/single' : '/deploy';
      await api(path, { method: 'POST', body: form });
      setMessage(isScheduled ? { type: 'success', text: '定时任务已创建' } : null);
      if (isScheduled) { setScheduled(newDraft()); await refreshTasks(); }
      else await refreshStatus();
    } catch (error) {
      showError(error);
      refreshStatus().catch(() => {});
    } finally {
      setSubmitting(false);
    }
  }

  async function stop() {
    try {
      await api('/cancel', { method: 'POST' });
      setMessage(null);
      await refreshStatus();
    } catch (error) { showError(error); }
  }

  async function taskAction(task, action) {
    const verb = action === 'cancel' ? '取消' : '删除';
    if (!window.confirm(`确定${verb}此 BeX5 定时任务？`)) return;
    try {
      await api(`/scheduled-tasks/${task.id}${action === 'cancel' ? '/cancel' : ''}`, { method: action === 'cancel' ? 'POST' : 'DELETE' });
      await refreshTasks();
    } catch (error) { showError(error); }
  }

  async function saveConfig() {
    setSaving(true);
    setSettingsMessage(null);
    try {
      const data = await api('/config', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(configDraft) });
      setConfig(data.config);
      setConfigDraft(data.config);
      setMessage({ type: 'success', text: 'BeX5 连接配置已保存' });
      onCloseSettings();
    } catch (error) { setSettingsMessage({ type: 'danger', text: error.message }); }
    finally { setSaving(false); }
  }

  async function importConfig() {
    if (!importFile) return;
    setSaving(true);
    setSettingsMessage(null);
    async function send(overwrite) {
      const form = new FormData();
      form.append('file', importFile);
      form.append('overwrite', String(overwrite));
      return api('/config/import', { method: 'POST', body: form });
    }
    try {
      let data;
      try { data = await send(false); }
      catch (error) {
        if (!error.data?.needs_confirmation) throw error;
        if (!window.confirm('已有 BeX5 配置，确认用所选文件覆盖？旧定时任务不会导入。')) return;
        data = await send(true);
      }
      setConfig(data.config);
      setConfigDraft(data.config);
      setSettingsMessage({ type: 'success', text: data.msg });
    } catch (error) { setSettingsMessage({ type: 'danger', text: error.message }); }
    finally { setSaving(false); }
  }

  async function testConnection() {
    try {
      await api('/test-connection', { method: 'POST' });
      onCloseSettings();
      await refreshStatus();
    } catch (error) { setSettingsMessage({ type: 'danger', text: error.message }); }
  }

  async function confirmHostKey() {
    const key = operation.host_key;
    if (!key || !window.confirm(`请通过服务器管理员等可信渠道核对指纹：\n${key.hostname}\n${key.algorithm}\n${key.fingerprint}\n\n确认这是你的服务器并记录此密钥？`)) return;
    setConfirmingHost(true);
    try {
      const data = await api('/host-key/confirm', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ operation_id: operation.operation_id, fingerprint: key.fingerprint }) });
      setMessage({ type: 'success', text: data.msg });
      await refreshStatus();
    } catch (error) { showError(error); }
    finally { setConfirmingHost(false); }
  }

  const draft = tab === 'scheduled' ? scheduled : immediate;
  const pending = tasks.filter((task) => task.status === 'pending').length;
  return (
    <main className="container app-main bex5-main" hidden={!active}>
      <div className="bex5-heading">
        <div><h1>BeX5 更新</h1><p>{config.configured ? `${config.host}:${config.port} · ${config.user}` : '配置服务器后，即可更新前端和模型'}</p></div>
        <Badge variant={statusStyles[operation.status] || 'neutral'} label={operation.cancel_requested && busy ? '停止处理中' : statusNames[operation.status] || operation.status} />
      </div>
      {message && <div className={`alert alert-${message.type} bex5-message`} role={message.type === 'danger' ? 'alert' : 'status'}>{message.text}</div>}
      {operation.host_key && !busy && <section className="alert alert-warning" aria-label="SSH 主机身份确认">
        <strong>首次连接：请核对服务器身份</strong>
        <p className="mb-2">{operation.host_key.hostname} · {operation.host_key.algorithm}</p>
        <code className="d-block text-break mb-2">{operation.host_key.fingerprint}</code>
        <p>向服务器管理员核对以上指纹后再确认。确认只保存主机密钥，不会自动开始更新。</p>
        <button type="button" className="btn btn-outline-primary" disabled={confirmingHost} onClick={confirmHostKey}>{confirmingHost ? '正在确认…' : '确认并信任此主机'}</button>
      </section>}
      {configLoaded && !config.configured && <div className="alert alert-info bex5-config-prompt">尚未配置 BeX5 服务器。<button type="button" className="btn btn-sm btn-outline-primary" onClick={onOpenSettings}>配置或导入旧配置</button></div>}
      <div className="bex5-layout">
        <section className="card bex5-controls">
          <div className="card-header panel-tabs-header">
            <TabList value={tab} onChange={setTab} size="lg" role="tablist" aria-label="BeX5 更新操作">
              <Tab value="immediate" id="immediate-tab" label="立即更新" panelId="bex5-panel" icon={<i className="bi bi-play-circle" aria-hidden="true" />} />
              <Tab value="scheduled" id="bex5-scheduled-tab" label="定时任务" panelId="bex5-panel" icon={<i className="bi bi-calendar-check" aria-hidden="true" />}
                endContent={pending > 0 ? <Badge label={pending} variant="info" /> : null} />
            </TabList>
          </div>
          <div role="tabpanel" id="bex5-panel" aria-labelledby={tab === 'scheduled' ? 'bex5-scheduled-tab' : 'immediate-tab'}>
            <form className="card-body" onSubmit={submit}>
              {tab === 'scheduled' && <div className="bex5-schedule-fields">
                <label className="form-field"><span>任务名称（可选）</span><input className="form-control" value={scheduled.name} disabled={submitting} placeholder="例如：夜间模型更新" onChange={(event) => setScheduled((value) => ({ ...value, name: event.target.value }))} /></label>
                <label className="form-field" htmlFor="bex5-schedule-date">
                  <span>执行日期</span>
                  <input id="bex5-schedule-date" type="date" name="date" className="form-control date-input" value={scheduled.date} disabled={submitting} required onChange={(event) => setScheduled((value) => ({ ...value, date: event.target.value }))} />
                </label>
                <label className="form-field" htmlFor="bex5-schedule-time">
                  <span>执行时间（本机时间，HH:MM）</span>
                  <ScheduleTimeInput id="bex5-schedule-time" className="form-control" value={scheduled.time} disabled={submitting} onChange={(event) => setScheduled((value) => ({ ...value, time: event.target.value }))} />
                </label>
              </div>}
              <UpdateForm key={tab} draft={draft} onChange={tab === 'scheduled' ? setScheduled : setImmediate} prefix={`bex5-${tab}`} disabled={submitting || (busy && tab === 'immediate')} />
              <div className="bex5-form-actions">
                <Button type="submit" variant="primary" size="lg" isDisabled={submitting || !config.configured || !hasFiles(draft) || (busy && tab === 'immediate')}
                  icon={<i className={`bi ${tab === 'scheduled' ? 'bi-calendar-check' : 'bi-play-fill'}`} aria-hidden="true" />}
                  label={submitting ? '正在提交…' : tab === 'scheduled' ? '创建 BeX5 定时任务' : '开始 BeX5 更新'} />
                {busy && <Button variant="destructive" size="lg" isDisabled={operation.cancel_requested} onClick={stop} label={operation.cancel_requested ? '正在停止…' : '停止 BeX5 任务'} />}
              </div>
            </form>
            {tab === 'scheduled' && <div className="bex5-tasks">
              <h2>任务列表</h2>
              {!tasks.length ? <Empty icon="bi-calendar-check" text="暂无 BeX5 定时任务" /> : [...tasks].reverse().map((task) => (
                <article className="bex5-task" key={task.id}>
                  <div className="bex5-task-title"><strong>{task.name || `${modeNames[task.mode]}更新`}</strong><Badge variant={statusStyles[task.status] || 'neutral'} label={statusNames[task.status] || task.status} /></div>
                  <p>{modeNames[task.mode]} · {task.scheduled_at.replace('T', ' ').slice(0, 16)}</p>
                  {task.error && <p className="text-danger">{task.error}</p>}
                  {task.waiting_since && task.status === 'pending' && <p>正在等待当前 BeX5 任务结束</p>}
                  {task.status === 'pending' ? <button type="button" className="btn btn-sm btn-outline-secondary" onClick={() => taskAction(task, 'cancel')}>取消任务</button> : task.status !== 'running' && <button type="button" className="btn btn-sm btn-outline-danger" onClick={() => taskAction(task, 'delete')}>删除记录及上传文件</button>}
                </article>
              ))}
            </div>}
          </div>
        </section>
        <section className="card bex5-log-card" aria-label="BeX5 运行日志">
          <div className="log-header"><span><i className="bi bi-terminal me-2" aria-hidden="true" />BeX5 运行日志</span><small className="log-connection" data-connected={connected}>{connected ? '实时连接' : '定时同步'}</small></div>
          <div className="bex5-operation-summary" role="status"><strong>{operation.scope || '等待操作'}</strong><span>{busy ? '更新结束前请保持应用运行' : operation.error || (operation.status === 'completed' ? '本次操作已完成' : '日志与 JAR 更新独立显示')}</span></div>
          <div className="log-container bex5-logs" ref={logRef}>
            {!operation.logs.length ? <Empty icon="bi-terminal" text="等待 BeX5 操作日志" /> : operation.logs.map((entry) => <div className={`log-entry log-${entry.level}`} key={entry.id}>{entry.message}</div>)}
          </div>
        </section>
      </div>
      {settingsOpen && <Modal title="BeX5 设置" icon="bi-gear" onClose={onCloseSettings} footer={<><Button variant="secondary" onClick={onCloseSettings} label="关闭" /><Button variant="primary" isDisabled={saving || busy} onClick={saveConfig} label={saving ? '正在保存…' : '保存 BeX5 配置'} /></>}>
        <div role="alert">{settingsMessage && <p className={`alert alert-${settingsMessage.type}`}>{settingsMessage.text}</p>}</div>
        {busy && <div className="alert alert-info">BeX5 任务执行期间暂不能修改连接配置。</div>}
        <div className="settings-grid">
          {[['host', '服务器地址', 'text'], ['port', 'SSH 端口', 'number'], ['user', 'SSH 用户名', 'text'], ['password', '密码（留空保留原密码）', 'password']].map(([key, label, type]) => <label className="form-field" key={key}><span>{label}</span><input className="form-control" type={type} data-initial-focus={key === 'host' ? '' : undefined} value={configDraft[key] ?? ''} disabled={saving || busy} onChange={(event) => setConfigDraft((value) => ({ ...value, [key]: event.target.value }))} autoComplete={key === 'password' ? 'new-password' : undefined} /></label>)}
        </div>
        <p className="bex5-help bex5-settings-note">保存后先测试连接。首次连接会在更新页面显示服务器指纹，核对并确认后再次测试；已记录的主机密钥变化时会拒绝连接。</p>
        <button type="button" className="btn btn-outline-primary" disabled={saving || busy || !config.configured} onClick={testConnection}>测试已保存的连接</button>
        <section className="bex5-import">
          <h2>导入旧 BeX5 配置</h2>
          <p>选择旧工具的 settings.json。只导入连接配置，旧定时任务需要手动重建。密码需由原 Windows 用户解密。</p>
          <label className="form-field"><span>旧配置文件</span><input type="file" accept=".json" className="form-control" disabled={saving || busy} onChange={(event) => setImportFile(event.target.files[0] || null)} /></label>
          <button type="button" className="btn btn-outline-primary" disabled={!importFile || saving || busy} onClick={importConfig}>导入连接配置</button>
        </section>
      </Modal>}
    </main>
  );
}
