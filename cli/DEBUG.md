# PhoeyainCli 本地调试接口

调试工具通过 Windows 命名管道访问已运行的网关。使用同一个 Windows 用户和登录会话，在 `cli/` 目录执行以下命令。开发环境准备见 [README](README.md#编译构建)。

## 检查连接

源码版默认以 `cli/` 为运行目录。若启动时使用了 `--runtime-root`，调试命令也要指定同一目录。便携版默认使用 `%LOCALAPPDATA%\PhoeyainCli\state\` 下与 EXE 所在目录对应的子目录。

```powershell
$python = ".\.venv\Scripts\python.exe"
$debug = ".\src\bridge\debug.py"
$root = (Get-Location).Path   # 便携版请换成实际运行目录
& $python $debug ping --runtime-root $root
& $python $debug status --runtime-root $root
```

先看 `ping` 的 `ui_pid` 和 `pipe_protocol`，再看 `status` 的 `fresh` 与 `worker.components`。若 `fresh` 为 `false`，后台状态可能已经过期。`security` 和 `wechat_profile` 可用于排查微信连接问题。

若命令提示管道不存在或繁忙，先核对运行目录、用户和会话。状态、控件树和预览图可能包含账号、频道名称和本地路径，分享前请脱敏。请在隔离环境中测试切换账号、断开连接和退出。

## 方法

以下方法均可作为 `debug.py` 的第一个参数。省略 `--params` 时使用 `{}`。例如在 PowerShell 7.3 及以上版本切到微信页：

```powershell
& $python $debug ui.view --runtime-root $root --params '{"page":"wechat"}'
```

### 窗口与进程

| 方法 | 参数和行为 |
| --- | --- |
| `ping` / `status` | 读取进程与协议版本，或读取网关状态。 |
| `ui.view` | `page` 取 `connections`、`qq` 或 `wechat`。`server` 指向连接页，`accounts` 指向 QQ 页。 |
| `ui.snapshot` | 返回控件树、控件名、可见性、位置和当前值。 |
| `ui.render` | 保存窗口预览并返回文件路径。预览与快照均遮蔽密码字段。 |
| `ui.show` / `ui.hide` | 显示或隐藏主窗口。 |
| `ui.close` / `ui.detach` | 单进程运行时隐藏到托盘，网关继续收发。 |
| `theme.reload` | 重新加载主题样式。 |
| `app.exit` | 请求退出网关，停止受管理的 SnowLuma。 |

### 连接与账号

| 方法 | 参数和行为 |
| --- | --- |
| `server.get` | 返回地址输入框的值。 |
| `server.test` | 测试健康端点，可传 `{"url":"wss://example.test"}`，默认使用页面地址。 |
| `server.set` | 传入 `url`，与页面当前账号选择一起保存。 |
| `connection.connect` | `target` 取 `server`、`qq`、`wechat` 或 `snow`。前三项需要已启用，`snow` 请求启动 SnowLuma。 |
| `qq.accounts` / `wechat.accounts` | 请求刷新并返回当前账号信息，刷新完成后再核对结果。 |
| `qq.select` | `{"uin":"123456789","pid":1234}`，使用实际账号和进程号。 |
| `wechat.select` | `{"account":"wxid_example","pid":2345}`，使用实际账号和进程号。 |
| `snow.open` | 请求打开本机管理页。可在运行目录的 `data/snow-browser-status.json` 查看结果。 |
| `snow.start` / `snow.stop` / `snow.restart` | 启动、停止或重启 SnowLuma，可能中断 QQ 收发。 |
| `startup.get` / `startup.set` | 查询或设置登录自启。写入参数为 `{"enabled":true}` 或 `{"enabled":false}`。 |

### 保存配置

`settings.set` 要求同时提供四个开关。`retry_seconds` 可取 `0`、`30`、`60`、`300`、`1800`、`3600`，其中 `0` 表示关闭自动重试。未配置的组件不能启用。

```json
{"retry_seconds":30,"enabled":{"server":true,"snow":true,"qq":true,"wechat":false}}
```

`configuration.save` 默认使用页面选择。显式传入 `configuration` 时须包含以下三个字段，未配置的平台填 `null`。

```json
{
  "configuration": {
    "server_url": "wss://example.test",
    "qq": {"uin":"123456789","pid":1234},
    "wechat": null
  }
}
```

返回 `accepted: true` 只表示请求已受理。用返回的 `request_id` 匹配 `status` 中的 `worker.configuration.request_id`，等待 `phase` 变为 `done` 或 `failed`。再检查 `worker.components` 确认实际连通状态。

## 管道协议 v1

管道名为 `\\.\pipe\PhoeyainCli-<SHA256>`。运行目录取绝对路径，去掉末尾斜杠，转为小写并按 UTF-8 编码，再计算大写十六进制 SHA-256。可直接复用 [pipe_name 和 request](src/bridge/debug.py)。

每个连接发送一条以换行结尾的 UTF-8 JSON 请求，最大 64 KiB，读取期限 5 秒。不要在请求中传入密码或令牌。

```json
{"method":"ui.view","params":{"page":"qq"}}
```

成功返回 `{"ok":true,"result":{"page":"qq"}}`，失败返回 `{"ok":false,"error":"invalid_page"}` 等错误信息。命令行工具成功时退出码为 0，失败时为 1。

管道另支持 `qq.lookup` 和 `wechat.lookup`，这两个方法没有列入命令行选项。通过 `request` 发起查询时，QQ 传入群号或个人号码，如 `{"query":"123456789"}`，微信传入名称，如 `{"query":"测试群"}`。结果显示在对应页面，查询本身不会将频道加入名单。
