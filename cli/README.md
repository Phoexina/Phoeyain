# PhoeyainCli

Windows x64 便携消息网关，Qt 原生托盘界面。QQ 经已安装的 SnowLuma 连接，微信经版本限定的本机适配器连接。统一消息后转发到兼容服务端，不包含 AI 或服务端业务。

## 使用

只复制 **PhoeyainCli.exe**，无需安装 Python、Qt 或 .NET。首次运行在同目录生成 **PhoeyainCli.json**。主窗口提供 **连接 / QQ / 微信** 三个标签，设置直接展示，不再打开额外的连接设置窗口。

- 连接：依次展示服务端配置、QQ 账号和 SnowLuma 设置、微信账号和状态。服务端与 SnowLuma 配置分别应用。选择账号后切换对应平台，断线重试和开机自启即时保存。
- QQ：查询群号或个人 QQ 号并添加接入名单。Snow 目录在连接页设置，自动读取管理地址、账号配置和 QQ 接口令牌；地址只读，不修改 Snow 的文件。
- 微信：按名称查找并添加群或联系人。程序、资料目录和自身 ID 自动识别，识别失败时才显示路径配置；保留版本、身份与发送范围守卫。

接入频道在点击“添加”或“移除”时保存。关闭窗口收回托盘；托盘退出排空发送、停止受管理的 Snow，再结束整个网关，QQ / 微信客户端保持登录。正常运行只有一个 PhoeyainCli 主进程。

用户配置只有 EXE 旁的 JSON，其中含凭据，请勿上传或分享。日志、内部配置、消息缓存和解压运行环境位于用户缓存目录 %LOCALAPPDATA%/PhoeyainCli。目标机器自行安装并登录 QQ、微信和 SnowLuma。

## 目录

运行源码在 `src/`，开发和构建资料在 `refer/`。所有命令从 `cli/` 根目录执行。

[构建说明](BUILD.md) · [便携运行](PORTABLE.md) · [调试接口](DEBUG.md) · [界面设计](UI_DESIGN.md)

| 路径 | 用途 |
| --- | --- |
| src/entry.py | 程序入口，分派正常启动、自检和内部任务 |
| src/ui/ | Qt 窗口、托盘、表单交互、图标和主题 |
| src/bridge/ | 网关生命周期、配置持久化、频道过滤与补读、QQ / 微信适配和 Snow 管理 |
| src/messaging/ | 统一消息与命令协议 |
| refer/packaging/ | 唯一正式构建流程、资源清单、便携启动器 |
| refer/tools/ | 开发环境、图标生成、便携检查、自启辅助 |
| refer/tests/ | 隔离测试，不向真实账号发送消息 |
| refer/examples/ | 配置示例，不含真实凭据 |
| refer/build/ | 中间文件、检查报告和历史输出，不发布 |
| PhoeyainCli.exe | 唯一正式发布产物 |

## 运行架构

```text
src/entry.py → src/ui/window.py → src/bridge/service.py → src/bridge/tray_worker.py → src/messaging/
```

窗口通过 `GatewayService` 在同一进程的工作线程里运行网关。关闭窗口只隐藏 UI，托盘退出时停止工作线程。界面通过 `src/bridge/connection_settings.py` 保存账号和接入名单，由 Bridge 校验账号、生成补读请求。界面不直接调用平台收发接口。

Bridge 不导入 UI 或 Qt，消息协议不依赖这两层。仅开发后台时可安装 `src/bridge/requirements-wechat.txt`（包含 QQ 依赖），仅开发 QQ 适配可安装 `src/bridge/requirements.txt`。完整桌面版另需 `src/ui/requirements.txt`，由下方脚本统一安装。

## 构建

首次准备环境：

```powershell
pwsh -File refer/tools/setup.ps1
```

正式构建只有这一个入口：

```powershell
pwsh -File refer/packaging/build.ps1
```

输出项目根目录的 PhoeyainCli.exe。依赖目录、引擎、中间文件、校验值都在 refer/build/，不生成安装包或源码包，不打包个人配置与聊天数据。

```powershell
.venv/Scripts/python.exe -m pytest -q
.venv/Scripts/python.exe refer/tools/check_portable.py
```

便携检查复制单个 EXE 到隔离目录、移除 Python 环境，连接假服务端验证同进程收发、关窗存活、重复启动和完整退出。见 [便携版](PORTABLE.md)。

## 调试与兼容

通过同用户、同会话命名管道检查 status、ui.snapshot、ui.render，无需接管鼠标。见 [调试接口](DEBUG.md)。

微信原生适配支持 4.2.0.52 和 4.2.1.11 的指定构建。连接时校验 DLL 的 SHA-256、加载路径、原生调用入口和虚函数表。Defender 告警未核实时保留已有连接、阻止新的原生挂接，不关闭防护或恢复隔离文件。旧独立后台仍在线时不强行迁移，安全条件允许后完整退出再打开使用合并架构。

Apache-2.0；第三方说明见 [NOTICE](NOTICE)。

Snow 管理密码保存在 PhoeyainCli.json 的 settings.snow_password 中，输入框默认隐藏，眼睛按钮可临时显示，切页或收起后恢复隐藏；调试快照和预览仍遮蔽明文。内部连接配置只引用主配置文件，不另建 Snow 密码文件。旧版本指定过的凭据文件只作一次迁移导入，随后不再用于新版登录。单独修改密码不重启消息连接。

接入频道：QQ 输入群号或个人 QQ 号，在本机查询已加入群和好友后添加；群与个人共用一个逐行名单，显示名称、号码和类型。微信在本机按名称查找群或联系人，选择后保存唯一标识。同名结果不会自动接入。不提供最近会话列表。微信程序、资料目录和自身 ID 自动识别，仅在失败时显示路径配置。
新版收发后台按账号、频道类型和标识过滤消息、频道名单、成员查询及附件读取；未选择的频道不会上传，旧队列也会重新检查。清空表示不接入。界面会明确显示旧后台未启用过滤，旧后台暂存选择不等于隔离已生效。

界面三页保持相同窗口尺寸。QQ 与微信接入名单采用全宽表格，根据可用高度自动分页。确认查询结果后点击「添加」即可接入。

连接页按服务端（含配置）、QQ / Snow（含目录与管理密码）、微信的顺序展示。底栏提供断线重试和开机自启。QQ / 微信页负责查询和管理接入名单。
