# JAR 与 BeX5 桌面 UI 修复复验

2026-12-26 · 四项全部通过。基线 [b1ba179](https://github.com/xifeng12/jar-deploy-manager/commit/b1ba17948a4f529e90109a3b0cddeb957b3a6c8e)，实现 [fdfa0e4](https://github.com/xifeng12/jar-deploy-manager/commit/fdfa0e4aa7fb2a30485c6fa03dd995bce8a41241)，交付分支 `fix/ui-acceptance-b1ba179`。

按项目 [DESIGN.md](../DESIGN.md) 和 [codex-control UI 验收规则](https://github.com/xifeng12/codex-control/blob/4b8d14d8095323ad43ebe1d7fcb3392792ee8672/playbooks/ui-visual-and-interaction-acceptance.md#ui-acceptance-gate) 复核初验失败项。实现包含三个前端源文件、三个回归脚本及两份随应用交付的静态文件。推送前核对了全部八个文件的 Git 对象哈希，均与浏览器复验版本一致。

## 修复和保留行为

| 操作 | 基线问题 | 修复版本的实测结果 |
| --- | --- | --- |
| 两台服务器关联同一个 JAR，只选第二台后编辑定时任务名 | 失焦后仅靠相近底色区分 | 浅色和深色下只有第二台标记“已选”且加粗。定时任务请求只含 192.0.2.11，未提交第一台。 |
| 在上传成功、部署返回 503 或正在运行的提示出现时点击部署或停止 | 10 次点击有 6 次被拦截 | 提示移至顶栏，连续提示不遮挡列表。10 次点击全部命中，按钮遮挡面积为零。每次确认后只新增一次对应请求。两种主题下另测取消确认，均未发出部署请求。 |
| 按动作及对象查找两台服务器的日志下载入口 | 无障碍树中的按钮名称仅为图标字符，按“下载日志”命中 0/2 | 两种主题下均命中 2/2，能用完整名称分别定位两台服务器的 api.jar 按钮。 |
| 在英文浏览器操作 BeX5 立即更新与定时任务的两个 ZIP 槽位 | 空状态取决于浏览器语言 | 两个空槽位均显示“未选择”。Enter 打开原生文件选择器，替换后显示新文件名，清除最后一个包后开始按钮禁用。定时任务创建后也恢复中文空状态。 |

## 验证与交付范围

Chromium 159.0.8154.6、Playwright 1.65.2，桌面浅色和深色，模拟 HTTP 接口及 Socket.IO。使用 `npm run build` 生成的静态目录与独立浏览器测试目录逐字节一致。复验后未再改动实现或测试，沿用同一构建的复验结果。

- [JAR 选择](../scripts/check_jar_selection.py)、[运行状态与重试](../scripts/check_health_ui.py)、[BeX5 更新](../scripts/check_bex5_ui.py) 全部通过，页面异常为零。覆盖目标提交、停用与恢复、删除联动、压缩包和单文件更新。
- 专项对照包括键盘切换、设置弹窗焦点恢复、长中文布局及减少动画。点击测试在 1280×720 深色和 1440×900 浅色各测五次，分别点击上传后和 503 后按钮中心及下方 4 px，再点运行中停止按钮中心。
- 静态文件 SHA-256 为 `app.js` 的 `489edb816f18f4568a5a4968b13d21789ad8ac7341bdff9acbfe7b4e5e41cddd` 和 `app.css` 的 `ac2d183addfea2c01ecde04487907d5c3bc642b25916cde4e73225a42cd5dbc0`。

本次止于修复分支交付，不合并、发布或部署。未实测移动端、读屏软件、真实 SSH 或远程部署。初验记录的深色历史状态文字可读性仍是范围外观察项。
