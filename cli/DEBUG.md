# 本地调试协议 v1

命名管道：`\\.\pipe\PhoeyainCli-<SHA256>`。哈希输入为规范化 runtime_root 的小写 UTF-8 路径，摘要为大写十六进制。Python CLI 自动计算。只授权当前 Windows 用户，并检查客户端进程处于同一登录会话，拒绝远程客户端。

一连接一请求，UTF-8 JSON 加换行，最大 64 KiB，5 秒请求读取期限。不接受任何凭据参数。响应 `{"ok":true,"result":...}` 或 `{"ok":false,"error":...}`。命令接受不等于执行完成；修改后读取 `status` 确认实际状态。

| method | params | 用途 |
| --- | --- | --- |
| `app.exit` | `{}` | 排空发送、停止受管理的 Snow、退出整个网关 |
| `ping` | `{}` | 版本与 attach_only 状态 |
| `status` | `{}` | 后台心跳、四项连接状态、实际配置；不返回凭据 |
| `ui.snapshot` | `{}` | 控件树、稳定 Name、值、可见性、启用状态、位置 |
| `ui.render` | `{}` | 自身离屏绘图到 artifacts/ui-preview.png；不操作桌面 |
| `ui.show` / `ui.hide` | `{}` | 显示或隐藏窗口 |
| `connection.connect` | `{"target":"qq"}` | 重试 server / snow / qq / wechat；拒绝关闭的消息连接 |
| `settings.set` | `{"retry_seconds":30,"enabled":{"server":true,"snow":true,"qq":true,"wechat":true}}` | 原子提交设置；旧三连接运行时须省略 snow |
| `ui.close` | `{}` | 执行窗口关闭：隐藏到托盘，保持同进程收发 |
| `ui.detach` | `{}` | 新版等同隐藏到托盘；仅观察旧后台时支持分离观察窗口 |
| `theme.reload` | `{}` | 从固定 theme.qss 重载样式，不重启界面或后台 |
| `wechat.accounts` | `{}` | 只读发现微信资料目录与进程 |
| `wechat.select` | `{"account":"wxid_example_abcd","pid":1234}` | 切换微信账号并应用微信连接 |
| `snow.start` / `snow.stop` | `{}` | 启动或停止 Snow；停止时先排空并断开 QQ 接口 |
| `qq.accounts` | `{}` | 读取缓存账号并请求刷新 |
| `qq.select` | `{"uin":"123456789","pid":1234}` | 切换 QQ 账号；后台重新核对 PID |
| `configuration.save` | `{"configuration":{"server_url":"wss://example.test","qq":{"uin":"123456789","pid":1234},"wechat":{"account":"wxid_example","pid":2345}}}` | 原子保存并立即重连；未配置的平台填 null。省略 configuration 则使用页面当前选择 |
| `snow.open` | `{}` | 请求打开本机免密码 Snow 网页 |

`snow.open` 只表示同进程辅助任务已提交；`data/snow-browser-status.json` 可查看固定错误摘要。不在该文件保存登录入口、Token 或密码。界面事件只记录方法和摘要，不记录敏感参数。

默认调试先用 `status`、`ui.snapshot`、`ui.render`。不要为检查连接而重启客户端、重新加载 Hook、抓取桌面或模拟鼠标。测试开关、断线与退出应优先使用隔离的假连接环境。

状态接口额外返回 `security` 与 `wechat_profile`。安全检测不会操作 Defender 设置。相关告警存在时，微信离线会触发自动重挂接熔断；当前健康连接保持。

`ui.view` 接受 `{"page":"connections"}`、`{"page":"server"}`、`{"page":"qq"}`、`{"page":"wechat"}`（旧 accounts 名称兼容映射到服务端页），仅切换页签。`ui.snapshot` 包含命名控件，主界面不设更多菜单。`snow.restart` 串行停止、启动 Snow，仅用于明确需要重启时；界面调试不要调用。`server.get` 读取地址，`server.set` 接受 `{"url":"wss://example.test"}`，以页面其余字段构造统一保存。`server.test` 只检查 HTTP 健康端点，结果在命名控件和本地 `server-settings.json` 中。`startup.get` 读取自启状态，`startup.set` 接受 `{"enabled":true}`，只修改本安装目录的登录任务，不启停当前进程。

新版后台的 `capabilities` 包含 `configuration.apply`。提交后的 `worker.configuration` 包含同一 request_id、validating/reconnecting/done/failed 及固定错误摘要。UI 只在 done 时显示成功；连接失败会显示已保存但暂未连通。旧后台需要迁移，如果微信新挂接被限制，会在写配置或断开连接前拒绝迁移。
