# Phoeyain

Phoeyain 是一个具有持续身份、情绪和记忆的陪伴 AI。服务端负责理解对话、管理记忆和生成回复。Windows 客户端在本机连接 QQ、微信，并通过 WebSocket 转发选定频道的消息。

| 目录 | 用途 | 运行环境 |
| --- | --- | --- |
| [server](server/README.md) | 对话服务、SQLite 存储和网页管理台 | Python 3.11+ 或 Docker |
| [cli](cli/README.md) | 托盘界面、频道选择、消息网关和便携版构建 | Windows x64 |

两端可以分开部署。通信协议分别在 `server/messaging/` 和 `cli/src/messaging/`，修改协议时请同时验证两端。在各自的项目目录使用独立的 Python 环境。

## 快速开始

1. 按[服务端说明](server/README.md)配置模型和令牌，启动服务。管理台默认在 http://127.0.0.1:8710/ 。
2. 在 Windows 上进入 `cli`，使用 PowerShell 执行 `./refer/tools/setup.ps1 -Portable`，运行生成的 `PhoeyainCli.exe`。
3. 如果服务端在同一台电脑，客户端地址填 `ws://127.0.0.1:8710`。填入频道访问令牌，选择自己的账号和允许接入的频道。跨机器连接请使用加密隧道或 WSS。
4. 在管理台检查连接状态和各频道权限。先用专门的测试频道验证收发。

## 数据与权限

首次运行会创建空白资料库。身份、聊天、记忆、媒体、模型密钥和网关配置由部署者自行管理。请只连接你有权使用的账号和频道，并确保参与者了解消息可能交由所配置的模型服务处理。

不要提交 `data/`、账号配置、令牌、日志或含真实对话的测试快照。发布问题报告时也请检查截图和附件。

## 许可

客户端的许可和第三方声明见 [cli/LICENSE](cli/LICENSE) 与 [cli/NOTICE](cli/NOTICE)。服务端保留 [MaiBot 模板声明](server/app/maibot_prompts/NOTICE) 和 [前端依赖声明](server/app/static/vendor/NOTICE.md)。各组件的许可仅适用于相应内容。
