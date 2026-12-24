# Phoeyain 服务端

## 本地运行

使用 Python 3.11 或更高版本。在本目录打开 PowerShell，创建独立环境。

```powershell
python -m venv .venv
.venv/Scripts/python -m pip install -e ".[dev]"
$env:PHOEYAIN_ADMIN_TOKEN = Read-Host "管理台令牌" -MaskInput
$env:PHOEYAIN_CHANNEL_TOKEN = Read-Host "频道令牌" -MaskInput
$env:PHOEYAIN_LLM_BASE_URL = Read-Host "模型服务的 API 基础地址"
$env:PHOEYAIN_LLM_MODEL = Read-Host "模型名称"
$env:PHOEYAIN_LLM_API_KEY = Read-Host "模型密钥" -MaskInput
.venv/Scripts/python -m uvicorn app.main:app --host 127.0.0.1 --port 8710
```

上面的掩码输入需要 PowerShell 7。请使用两个不同的随机令牌。管理台使用管理令牌，桌面网关使用频道令牌。管理员可访问私密资料，请勿直接对公网开放管理端口。

## 模型

单模型连接可使用上面的环境变量。完整对话需要可用的规划和正文模型。在数据目录建立 `models.toml` 可配置多个后端。下列示例中的地址和模型需按自己的服务调整，密钥通过同名环境变量提供。规划和检查的候选顺序定义在 [inference.py](app/inference.py) 中。

```toml
reply_models = ["your-reply-model"]

[[models]]
model = "glm-5.3-flash"
base_url = "https://example.invalid/v1"
api_key_env = "PLANNER_API_KEY"

[[models]]
model = "your-reply-model"
base_url = "https://example.invalid/v1"
api_key_env = "WRITER_API_KEY"
```

模型需支持工具调用。语音识别、合成与外部聊天平台需要另外准备模型文件或第三方服务。可选依赖见 [部署依赖](deploy/server/requirements.txt)。

## Docker

进入 `deploy/server`，复制 `server.env.example` 为 `server.env` 并填写自己的配置。执行 `docker compose up -d --build`。容器使用命名卷保存 `/data`，宿主机只监听回环地址。多模型配置可挂载到容器内的 `/data/models.toml`。

## 数据和测试

本地数据默认写入 `data/`，可用 `PHOEYAIN_DATA_DIR` 指定其他路径。新库自动创建本机管理者和 Phoeyain，不预置外部账号。今日记事本按管理者和已配置的第二联系人关联人物。旧版数据导入需要显式配置迁移目录。

在本目录执行 `python -m pytest -q`。公开测试只使用示例资料和临时数据库。
