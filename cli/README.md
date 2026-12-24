# PhoeyainCli

PhoeyainCli 源自 Phoeyain v2 的 Windows 桌面网关。它只负责消息收发和转发，不包含 Bot 业务逻辑，也不依赖特定的 Bot 架构。**只要接收端支持[网关消息协议](src/messaging/)，就可以独立使用 PhoeyainCli，无需部署 Phoeyain 服务端。**

网关在本机连接 QQ 和微信，通过 WebSocket 转发选定频道的消息，并将回复送回对应频道。断线重连后，网关会尝试补取已接入频道最近 24 小时内的消息，实际可补取的范围取决于本机客户端可提供的历史记录。

与 [Phoeyain 服务端](../server/README.md) 配合使用时，对话生成和长期记忆由服务端处理。网关和服务端可以部署在不同机器上。

## 功能特性

- 在连接页查看各组件状态，选择账号，设置断线重试和登录自启。
- 按 QQ 号、群号或微信名称查找频道。只有加入名单的群聊和联系人会接入，名单为空时不转发消息。
- 窗口关闭后网关留在托盘。再次启动会打开已有窗口，正常运行只有一个常驻主进程。

## 环境要求

使用 Windows x64。运行便携版只需 `PhoeyainCli.exe`，无需单独安装 Python 或 Qt。根据要接入的平台准备本机客户端。

| 平台 | 准备工作 |
| --- | --- |
| QQ | 安装并登录桌面 QQ，准备 SnowLuma 目录、管理密码和对应账号的 OneBot 正向 WebSocket 配置。 |
| 微信 | 安装并登录桌面微信。当前适配 4.2.0.52 和 4.2.1.11 的[指定构建](src/bridge/wechat-profiles.json)，连接时还会核对 DLL。 |

## 快速使用

1. 将 EXE 放在可写目录并启动。在「连接」页填写服务端地址和频道访问令牌，点击「测试连接」，再点击服务端区域的「应用」。同机默认地址为 `ws://127.0.0.1:8710`。跨机器连接请使用 WSS 或加密隧道。
2. 接入 QQ 时，选择 SnowLuma 的 `runtime` 目录或其上级目录，输入管理密码，核对自动读取的地址和账号，点击「应用」。接入微信时，选择已登录的账号。开启对应平台的连接开关。
3. 在「QQ」或「微信」页查找目标，核对名称和标识后点击「添加」。添加和移除都会立即保存。首次接入建议先选一个测试频道。
4. 在「连接」页确认服务端和所选平台均已连接。需要停止网关时，从托盘选择「退出」。网关会等待发送完成并停止受其管理的 SnowLuma，QQ 和微信保持登录。

### 本地配置与个人数据

仓库和发布包不含个人账号配置、聊天记录或登录凭据。以下是便携版首次运行后使用的默认位置。

| 位置 | 内容 |
| --- | --- |
| EXE 同目录的 `PhoeyainCli.json` | 服务端地址、访问令牌、Snow 管理密码、账号选择和频道名单等。 |
| `%LOCALAPPDATA%\PhoeyainCli\state\` | 按安装目录分开的运行配置、消息队列、状态和日志。 |
| `%LOCALAPPDATA%\PhoeyainCli\runtime\` | 启动器解压的程序和依赖缓存。 |

**换机器时只复制 EXE。** 配置文件包含凭据，日志和状态文件可能包含账号与频道信息。请勿将这些文件提交到公开仓库或直接附在问题报告中。

## 项目结构

| 路径 | 职责 |
| --- | --- |
| [src/entry.py](src/entry.py) | 分派启动、自检和内部任务 |
| [src/ui/](src/ui/) | Qt 窗口、托盘、频道选择、图标和主题 |
| [src/bridge/](src/bridge/) | 连接管理、账号校验、频道过滤与补读、平台收发 |
| [src/messaging/](src/messaging/) | 与服务端通信的消息和命令协议 |
| [refer/packaging/](refer/packaging/) | 单文件构建脚本、资源清单和启动器 |
| [refer/tools/](refer/tools/) | 环境准备、图标生成和便携验证 |
| [refer/tests/](refer/tests/) | 自动化测试 |
| [refer/examples/](refer/examples/) | 示例配置 |

UI 通过 `GatewayService` 在同一进程的工作线程里运行 Bridge。Bridge 不依赖 Qt，消息协议也不依赖 UI 或 Bridge。查看运行状态和排查连接问题请参阅[本地调试接口](DEBUG.md)。

## 编译构建

准备 Python 3.11 或更高版本，在 `cli/` 目录打开 PowerShell。首次构建用以下命令创建虚拟环境、安装依赖并生成 `PhoeyainCli.exe`。

```powershell
.\refer\tools\setup.ps1 -Portable
```

已有完整构建环境时，直接运行 `.\refer\packaging\build.ps1`。仅开发源码可运行 `.\refer\tools\setup.ps1`，然后用 `.\.venv\Scripts\python.exe .\src\entry.py` 启动。

构建脚本先生成引擎，再将引擎压缩并嵌入启动器。中间文件在 `refer/build/`，SHA-256 校验值在 `refer/build/reports/PhoeyainCli.sha256`。**只发布根目录的 EXE。**

构建后可运行以下验证。便携检查会在隔离目录中启动 EXE，连接模拟服务端，检查配置更新、关闭窗口、重复启动和托盘退出。

```powershell
.\.venv\Scripts\python.exe -m pip install "pytest>=8,<10"
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe .\refer\tools\check_portable.py
```

## 开源许可

客户端采用 [Apache License 2.0](LICENSE)。第三方代码来源及许可见 [NOTICE](NOTICE)。
