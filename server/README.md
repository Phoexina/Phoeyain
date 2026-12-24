# Phoeyain 服务端

Phoeyain 是一个带有持续身份、情绪和记忆的陪伴 AI。服务端负责接收频道消息、规划和生成回复、整理记忆，并提供网页管理台。[Windows 消息网关](../cli/README.md) 在本机连接 QQ 和微信，两端可以分开部署。

## 本地运行

使用 Python 3.11 或更高版本。以下命令在 `server/` 目录用 PowerShell 7 执行。首次安装后，在当前终端设置两个不同的随机令牌。管理令牌用于登录网页，频道令牌供网关连接。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
$env:PHOEYAIN_ADMIN_TOKEN = Read-Host "管理令牌" -MaskInput
$env:PHOEYAIN_CHANNEL_TOKEN = Read-Host "频道令牌" -MaskInput
```

按下一节配置模型，然后启动服务。

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8710
```

打开 [管理台](http://127.0.0.1:8710/) 或访问 [健康检查](http://127.0.0.1:8710/health)。同机网关地址为 `ws://127.0.0.1:8710`。跨机器部署时请使用加密隧道或 WSS，避免直接公开管理端口。

## 模型配置

在数据目录创建 `models.toml`。首次使用可参考[多模型示例](refer/examples/models.example.toml)，将模型名称、接口地址和密钥环境变量名换成实际值。使用同一个模型进行规划和回复时，最小配置如下。

```toml
flash_models = ["your-model"]
reply_models = ["your-model"]
image_models = []

[[models]]
model = "your-model"
base_url = "https://example.invalid/v1"
api_key_env = "MODEL_API_KEY"
```

把 `your-model` 和示例地址全部替换掉。在启动服务的终端执行 `$env:MODEL_API_KEY = Read-Host "模型密钥" -MaskInput`。文件中的 `api_key_env` 填环境变量名。

| 队列 | 用途 |
| --- | --- |
| `flash_models` | 接话规划、主动选频道、发送前检查、表达筛选与学习、跨组记忆输出检查 |
| `reply_models` | 规划校验、正文、工具调用、短期摘要、长期记忆整理和日记 |
| `image_models` | 图片与表情包识别、回看原图。空列表关闭识图 |

队列中的名称对应 `[[models]]` 的 `model`。同一模型可以用于多个队列。显式指定队列后，按从左到右的顺序尝试，只在该队列内切换。规划和正文需要工具调用能力，识图需要图片输入能力。

没有 `models.toml` 时，服务读取 `PHOEYAIN_LLM_BASE_URL`、`PHOEYAIN_LLM_MODEL` 和 `PHOEYAIN_LLM_API_KEY`。未指定的队列仍受[默认选模规则](src/app/llm/routing.py)限制。要确定每个任务可使用哪些模型，请显式填写三个列表。

## 本地数据与权限

源码版默认将 SQLite 数据库、图片、模型配置和运行记录保存在 `server/data/`。可通过 `PHOEYAIN_DATA_DIR` 指定其他目录。新库自动创建 Phoeyain 和本机管理者，不预置外部账号。接入频道前请核对成员和可见分组。

请勿提交数据目录、环境文件、密钥或含真实对话的测试记录。备份时同时保留数据库和对应的媒体文件。

## Docker 部署

1. 进入 [refer/deploy/](refer/deploy/)，复制 `server.env.example` 为 `server.env`，填写令牌和模型配置。该文件仅供 Compose 使用。
2. 容器使用命名卷保存 `/data`。如需指定模型队列，可在 `compose.yaml` 的 `services.server.volumes` 下追加 `- ./models.toml:/data/models.toml:ro`，并在 `server.env` 定义文件引用的密钥环境变量。
3. 执行 `docker compose up -d --build`。默认只在宿主机回环地址开放 8710 端口。

语音等可选功能还需要相应的模型文件或外部服务。容器依赖见 [requirements.txt](refer/deploy/requirements.txt)。

## 代码结构

启动入口为 [src/app/main.py](src/app/main.py)，HTTP 和 WebSocket 路由由 [web/api.py](src/app/web/api.py) 注册。

| 目录 | 职责 |
| --- | --- |
| [src/app/core/](src/app/core/) | 配置、权限校验、定时维护与运行管理 |
| [src/app/channels/](src/app/channels/) | 网关会话、消息解析、频道管理、官方 QQBot |
| [src/app/bot/](src/app/bot/) | 接话规划、对话执行、工具选择、情绪与主动行为 |
| [src/app/llm/](src/app/llm/) | 模型队列和推理请求 |
| [src/app/prompts/](src/app/prompts/) | 人格、上下文、工具说明和提示词预览 |
| [src/app/memory/](src/app/memory/) | 对话摘要、人物、关系、事件、知识、日记和记事本 |
| [src/app/storage/](src/app/storage/) | SQLite 读写、会话记录、关系操作和数据导入 |
| [src/app/media/](src/app/media/) | 图片归档、图像描述、语音和头像资源 |
| [src/app/web/](src/app/web/) | 管理接口、请求校验和网页静态资源 |
| [src/messaging/](src/messaging/) | 与网关约定的消息格式和命令 |
| [refer/](refer/) | 部署文件、配置示例、维护脚本和测试 |

## 测试与第三方说明

安装开发依赖后，在 `server/` 运行 `.\.venv\Scripts\python.exe -m pytest -q`。测试使用临时数据库和示例资料。完整仓库还会验证服务端与 CLI 的消息协议是否兼容。

部分提示词改编自 MaiBot，来源和许可见 [NOTICE](src/app/prompts/maibot_prompts/NOTICE) 与 [LICENSE](src/app/prompts/maibot_prompts/LICENSE)。
