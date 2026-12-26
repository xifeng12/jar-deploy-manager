import io
import json
import mimetypes
import zipfile
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import unquote, urlsplit

from playwright.sync_api import expect, sync_playwright


ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / 'output' / 'playwright'


def main():
    OUTPUT.mkdir(parents=True, exist_ok=True)
    state = {'instance_id': 'initial-server', 'status': 'idle', 'operation_id': None, 'revision': 0, 'logs': []}
    config = {'host': '192.0.2.20', 'port': 22, 'user': 'operator', 'password': '********', 'configured': True}
    tasks, submissions, imports, errors, captures, confirmations = [], [], [], [], [], []
    submission_bodies = []
    accept_dialogs = True
    host_key = {'hostname': '192.0.2.20', 'algorithm': 'ssh-ed25519', 'fingerprint': 'SHA256:abcdefghijklmnopqrstuvwxyz0123456789abcdefghi'}
    modes = {1: '仅前端', 2: '仅模型', 3: '前端 + 模型', 4: '单文件'}
    jar_state = {'status': 'running', 'operation_id': 'jar-independent', 'operation': 'deploy', 'success': 0, 'fail': 0, 'skip': 0}

    def handle(route):
        request = route.request
        path = unquote(urlsplit(request.url).path)
        code = 200
        if path == '/api/bex5/config':
            if request.method == 'POST':
                code, data = 400, {'error': '模拟配置校验失败，原配置未修改'}
            else:
                data = config
        elif path == '/api/bex5/config/import':
            overwrite = b'\r\n\r\ntrue\r\n' in request.post_data_buffer
            imports.append(overwrite)
            code, data = (200, {'success': True, 'config': config, 'msg': '连接配置已导入；旧定时任务需手动重建'}) if overwrite else (409, {'needs_confirmation': True, 'error': '请确认覆盖'})
        elif path == '/api/bex5/status':
            data = state
        elif path == '/api/bex5/test-connection':
            state.update(status='completed' if confirmations else 'failed', operation_id=f'connection-{len(confirmations)}',
                         revision=state['revision'] + 1, mode=0, scope='连接测试',
                         host_key=None if confirmations else host_key, error=None if confirmations else '尚未信任 SSH 主机，请核对指纹')
            code, data = 202, {'success': True, 'operation_id': state['operation_id']}
        elif path == '/api/bex5/host-key/confirm':
            confirmation = request.post_data_json
            assert confirmation == {'operation_id': state['operation_id'], 'fingerprint': state['host_key']['fingerprint']}
            confirmations.append(confirmation)
            state.update(host_key=None, revision=state['revision'] + 1)
            data = {'success': True, 'msg': '主机指纹已保存，请重新测试连接后再执行更新'}
        elif path in ('/api/bex5/deploy', '/api/bex5/deploy/single', '/api/bex5/scheduled-tasks') and request.method == 'POST':
            body = request.post_data_buffer
            mode = 4 if b'name="files"' in body else (1 if b'name="dist_zip"' in body else 0) + (2 if b'name="model_zip"' in body else 0)
            submissions.append((path, mode))
            submission_bodies.append(body)
            if path.endswith('scheduled-tasks'):
                tasks.append({'id': str(len(tasks) + 1), 'name': '夜间模型更新', 'mode': mode, 'scheduled_at': '2099-10-13T02:00:00', 'status': 'pending'})
                code, data = 201, {'success': True, 'task_id': tasks[-1]['id']}
            else:
                state.update(status='running', operation_id=f'bex5-{len(submissions)}', mode=mode, scope=modes[mode], revision=state['revision'] + 1, cancel_requested=False, logs=[])
                code, data = 202, {'success': True, 'operation_id': state['operation_id'], 'msg': 'BeX5 更新已开始'}
        elif path == '/api/bex5/scheduled-tasks':
            data = tasks
        elif path.endswith('/cancel') and path.startswith('/api/bex5/scheduled-tasks/'):
            tasks[-1]['status'] = 'cancelled'
            data = {'success': True}
        elif path.startswith('/api/bex5/scheduled-tasks/') and request.method == 'DELETE':
            tasks.clear()
            data = {'success': True}
        elif path == '/api/bex5/cancel':
            state.update(cancel_requested=True, revision=state['revision'] + 1)
            data = {'success': True, 'msg': '已请求停止 BeX5 更新，正在等待清理或恢复'}
        elif path == '/api/servers':
            data = [{'ip': '192.0.2.1', 'name': '应用服务器', 'jars': [{'name': 'land-es7-biz.jar', 'script': 'es7.sh'}]}]
        elif path == '/api/config':
            data = {'connection_mode': 'direct'}
        elif path == '/api/jars':
            data = [{'name': 'land-es7-biz.jar', 'size': 1024}]
        elif path == '/api/deploy/status':
            data = jar_state
        elif path in ('/api/logs', '/api/deploy/history', '/api/scheduled-tasks'):
            data = []
        elif path == '/static/js/socket.io.min.js':
            route.fulfill(content_type='application/javascript', body="window.__handlers={};window.io=(ns='/')=>({on(e,cb){(window.__handlers[ns]??={})[e]=cb;},disconnect(){}});window.__emit=(ns,e,data)=>window.__handlers[ns]?.[e]?.(data);")
            return
        elif path == '/' or path.startswith('/static/'):
            file = ROOT / ('static/react/index.html' if path == '/' else path.lstrip('/'))
            if file.resolve().is_relative_to(ROOT / 'static') and file.is_file():
                route.fulfill(content_type=mimetypes.guess_type(file)[0] or 'application/octet-stream', body=file.read_bytes())
            else:
                route.fulfill(status=404)
            return
        else:
            raise AssertionError(f'Unexpected request: {request.method} {path}')
        route.fulfill(status=code, content_type='application/json', body=json.dumps(data))

    stream = io.BytesIO()
    with zipfile.ZipFile(stream, 'w') as zipped:
        zipped.writestr('test.txt', 'simulated')

    def file(name):
        return {'name': name, 'mimeType': 'application/zip', 'buffer': stream.getvalue()}

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page(viewport={'width': 1280, 'height': 900}, color_scheme='light', locale='en-US')
        page.on('pageerror', lambda error: errors.append(str(error)))
        page.on('dialog', lambda dialog: dialog.accept() if accept_dialogs else dialog.dismiss())
        page.route('**/*', handle)
        page.goto('http://127.0.0.1:18527/')

        def shot(label):
            page.screenshot(path=OUTPUT / f'bex5-{label}.png', full_page=True)
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'), label
            captures.append(label)

        def emit(event, payload, ns='/bex5'):
            page.evaluate('([ns,event,data]) => window.__emit(ns,event,data)', [ns, event, payload])

        def finish(status='completed'):
            state.update(status=status, revision=state['revision'] + 1, cancel_requested=False)
            emit('operation_done', state)

        expect(page.locator('.server-item')).to_have_count(1)
        shot('jar-desktop-light')
        page.get_by_role('radio', name='BeX5 更新', exact=True).click()
        panel = page.locator('.bex5-main')
        submit = panel.get_by_role('button', name='开始 BeX5 更新', exact=True)
        expect(submit).to_be_disabled()
        empty_slots = panel.get_by_text('未选择', exact=True)
        expect(empty_slots).to_have_count(2)
        expect(empty_slots.first).to_be_visible()
        expect(empty_slots.last).to_be_visible()
        dist_input = panel.get_by_label('前端压缩包', exact=True)
        with page.expect_file_chooser() as picker:
            dist_input.press('Enter')
        picker.value.set_files(file('first.zip'))
        expect(panel.get_by_text('first.zip', exact=True)).to_be_visible()
        dist_input.set_input_files(file('replacement.zip'))
        expect(panel.get_by_text('replacement.zip', exact=True)).to_be_visible()
        panel.get_by_role('button', name='清除前端压缩包').click()
        expect(dist_input).to_have_value('')
        expect(empty_slots).to_have_count(2)
        expect(submit).to_be_disabled()
        shot('archive-cleared-desktop-light')
        page.get_by_role('button', name='BeX5 设置', exact=True).click()
        page.get_by_role('dialog').get_by_role('button', name='测试已保存的连接').click()
        identity = panel.get_by_role('region', name='SSH 主机身份确认')
        expect(identity).to_contain_text(host_key['fingerprint'])
        shot('host-key-desktop-light')
        page.locator('#darkModeToggle').click()
        shot('host-key-desktop-dark')
        accept_dialogs = False
        identity.get_by_role('button', name='确认并信任此主机').click()
        assert confirmations == []
        expect(identity).to_be_visible()
        accept_dialogs = True
        identity.get_by_role('button', name='确认并信任此主机').click()
        expect(identity).to_have_count(0)
        expect(panel).to_contain_text('主机指纹已保存，请重新测试连接后再执行更新')
        assert len(confirmations) == 1 and submissions == []
        page.get_by_role('button', name='BeX5 设置', exact=True).click()
        page.get_by_role('dialog').get_by_role('button', name='测试已保存的连接').click()
        expect(panel.locator('.bex5-heading .astryx-badge')).to_have_text('已完成')
        page.locator('#darkModeToggle').click()
        for dist, model, expected in ((True, False, 1), (False, True, 2), (True, True, 3)):
            panel.get_by_label('前端压缩包', exact=True).set_input_files(file('dist.zip') if dist else [])
            panel.get_by_label('模型压缩包', exact=True).set_input_files(file('model.zip') if model else [])
            expect(panel.locator('.bex5-scope strong')).to_have_text(modes[expected])
            if expected == 3:
                panel.get_by_role('tab', name='定时任务', exact=True).click()
                expect(empty_slots).to_have_count(2)
                panel.get_by_role('tab', name='立即更新', exact=True).click()
                assert panel.get_by_label('前端压缩包', exact=True).evaluate('input=>input.files[0].name') == 'dist.zip'
                shot('archive-desktop-light')
            submit.click()
            expect(submit).to_be_disabled()
            assert submissions[-1] == ('/api/bex5/deploy', expected)
            log = {'id': expected, 'operation_id': state['operation_id'], 'message': '仅 BeX5 日志：正在更新模型', 'level': 'info'}
            state['logs'] = [log]
            emit('log', log)
            expect(panel.locator('.bex5-logs')).to_contain_text('仅 BeX5 日志')
            if expected == 3:
                page.get_by_role('radio', name='JAR 后端', exact=True).click()
                expect(page.locator('.app-main').first).not_to_contain_text('仅 BeX5 日志')
                expect(page.locator('.deploy-actions button').filter(has_text='停止部署')).to_be_visible()
                page.get_by_role('radio', name='BeX5 更新', exact=True).click()
                expect(submit).to_be_disabled()
                page.reload()
                page.get_by_role('radio', name='BeX5 更新', exact=True).click()
                expect(submit).to_be_disabled()
                expect(panel.locator('.bex5-logs')).to_contain_text('仅 BeX5 日志')
                panel.get_by_role('button', name='停止 BeX5 任务', exact=True).click()
                expect(panel.get_by_role('button', name='正在停止…', exact=True)).to_be_disabled()
                expect(submit).to_be_disabled()
                shot('running-desktop-light')
            finish()
        page.locator('#darkModeToggle').click()
        panel.get_by_role('tab', name='定时任务', exact=True).click()
        panel.get_by_label('模型压缩包', exact=True).set_input_files(file('model.zip'))
        scheduled_date = (datetime.now() + timedelta(days=1)).date().isoformat()
        date_input = panel.get_by_label('执行日期', exact=True)
        time_input = panel.get_by_label('执行时间（本机时间，HH:MM）', exact=True)
        expect(date_input).to_have_attribute('type', 'date')
        date_input.fill(scheduled_date)
        time_input.press_sequentially('25:00')
        panel.get_by_label('任务名称（可选）').fill('夜间模型更新')
        schedule_button = panel.get_by_role('button', name='创建 BeX5 定时任务', exact=True)
        previous_submissions = len(submissions)
        schedule_button.click()
        expect(time_input).to_be_focused()
        assert len(submissions) == previous_submissions
        time_input.clear()
        time_input.press_sequentially('9:05')
        schedule_button.click()
        expect(panel.locator('.bex5-task')).to_have_count(1)
        expect(empty_slots).to_have_count(2)
        expect(empty_slots.first).to_be_visible()
        expect(empty_slots.last).to_be_visible()
        assert f'{scheduled_date}T09:05'.encode() in submission_bodies[-1]
        shot('scheduled-desktop-dark')
        panel.get_by_role('button', name='取消任务', exact=True).click()
        expect(panel.locator('.bex5-task')).to_contain_text('已取消')
        panel.get_by_role('button', name='删除记录及上传文件').click()
        expect(panel.locator('.bex5-task')).to_have_count(0)
        panel.get_by_role('tab', name='立即更新', exact=True).click()
        relative = r'UI2\register\main\process\Return\returnActivity.js'
        normalized = relative.replace('\\', '/')
        for tab in ('立即更新', '定时任务'):
            panel.get_by_role('tab', name=tab, exact=True).click()
            panel.get_by_label('单文件更新', exact=True).check()
            panel.get_by_label('选择文件（可多选）').set_input_files(file('returnActivity.js'))
            base = panel.get_by_label('模型根路径', exact=True)
            target = panel.get_by_label('returnActivity.js 的相对路径')
            base.fill('/home/Bex5_v3.9/model/')
            target.fill(relative)
            expect(panel.locator('.bex5-file-path small')).to_have_text(f'目标：/home/Bex5_v3.9/model/{normalized}')
            base.fill(' /home/Bex5_v3.9/model/' + relative.rsplit('\\', 1)[0] + '\\ ')
            target.fill(' returnActivity.js ')
            expect(panel.locator('.bex5-file-path small')).to_have_text(f'目标：/home/Bex5_v3.9/model/{normalized}')
            shot('single-path-' + ('immediate' if tab == '立即更新' else 'scheduled'))
            if tab == '定时任务':
                date_input.fill(scheduled_date)
                time_input.fill('18:30')
            panel.get_by_role('button', name='开始 BeX5 更新' if tab == '立即更新' else '创建 BeX5 定时任务', exact=True).click()
            expected_base = '/home/Bex5_v3.9/model/' + normalized.rsplit('/', 1)[0]
            assert ('\r\n\r\n' + expected_base + '\r\n').encode() in submission_bodies[-1]
            assert b'["returnActivity.js"]' in submission_bodies[-1]
            if tab == '立即更新':
                finish()
        panel.get_by_role('tab', name='立即更新', exact=True).click()
        panel.get_by_label('模型根路径', exact=True).fill('/home/Bex5_v3.9/model/')
        panel.get_by_label('单文件更新', exact=True).check()
        panel.get_by_label('选择文件（可多选）').set_input_files([file('one.w'), file('two.w')])
        panel.get_by_label('one.w 的相对路径').fill('UI2/one.w')
        panel.get_by_label('two.w 的相对路径').fill('BIZ/two.w')
        shot('single-desktop-dark')
        submit.click()
        assert submissions[-1] == ('/api/bex5/deploy/single', 4)
        finish('failed')
        state.update(error='模拟编译失败，已恢复备份')
        emit('operation_done', state)
        page.get_by_role('button', name='BeX5 设置', exact=True).click()
        dialog = page.get_by_role('dialog')
        expect(dialog.get_by_label('密码（留空保留原密码）')).to_have_value('********')
        dialog.get_by_role('button', name='保存 BeX5 配置').click()
        expect(dialog.get_by_role('alert')).to_have_text('模拟配置校验失败，原配置未修改')
        dialog.get_by_label('旧配置文件').set_input_files({'name': 'settings.json', 'mimeType': 'application/json', 'buffer': b'{}'})
        dialog.get_by_role('button', name='导入连接配置', exact=True).click()
        expect(dialog.get_by_role('alert')).to_contain_text('连接配置已导入')
        assert imports == [False, True]
        expect(dialog.get_by_role('button', name='导入连接配置', exact=True)).to_be_in_viewport()
        shot('settings-desktop-dark')
        page.keyboard.press('Escape')
        expect(dialog).to_have_count(0)
        page.locator('#darkModeToggle').click()
        expect(panel).not_to_contain_text('BeX5 更新已开始')
        shot('single-desktop-light')
        state.update(instance_id='restarted-server', status='idle', operation_id=None, revision=0, logs=[], error=None)
        emit('connect', {})
        expect(panel.locator('.bex5-heading .astryx-badge')).to_have_text('未开始')
        page.get_by_role('radio', name='JAR 后端', exact=True).click()
        expect(page.locator('.deploy-actions button').filter(has_text='停止部署')).to_be_visible()
        expect(page.locator('.deploy-actions button').filter(has_text='停止部署')).to_be_in_viewport()
        shot('jar-running-desktop-light')
        assert errors == [], errors
        result = {'result': 'PASS', 'submissions': submissions, 'import_confirmation': imports, 'host_key_confirmation': confirmations, 'page_errors': errors, 'screenshots': captures}
        (OUTPUT / 'bex5-ui-result.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
        print(json.dumps(result, ensure_ascii=False))
        browser.close()


if __name__ == '__main__':
    main()
