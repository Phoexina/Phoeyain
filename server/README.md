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

## 模型队列

复制 [models.example.toml](models.example.toml) 到数据目录，命名为 `models.toml`。在文件开头定义三个队列，按从左到右的顺序尝试。多个队列可以引用同一模型，地址和密钥只需配置一次。

| 配置项 | 用途 |
| --- | --- |
| `flash_models` | 接话规划、主动选频道与规划、发送前检查、表达筛选与学习、跨组记忆输出检查 |
| `reply_models` | 规划校验和正文、工具调用、短期摘要、长期记忆整理与日记正文 |
| `image_models` | 图片和表情包识别、查看原图 |

```toml
flash_models = ["planner", "fast"]
reply_models = ["writer", "fast"]
image_models = ["vision"]
```

把示例中的名称换成服务商实际提供的模型名，逐一填写文件中的 `[[models]]`。规划和正文需要工具调用能力，图像识别只填写支持图片输入的模型。使用 `image_models = []` 可关闭识图。显式列表不会自动补充其他模型，失败只在本队列内切换。各队列使用同一份模型配置，日记绘图单独由绘图接口处理。

未指定 `flash_models` 时沿用原规划与检查的顺序，依次尝试 gpt-6-luna、gpt-5.4-mini、MiniMax-M3.1-Flash、glm-5.3-flash、deepseek-flash。原有官方 Mini 配置会尝试共用凭据调用 Luna。只想使用指定模型时请显式列出。未指定正文列表时按后端声明顺序过滤掉 Luna 和 Mini。未指定识图列表时仅尝试原先支持的两个 MiniMax 模型。

没有 `models.toml` 时使用环境变量配置的单个后端，仍受上述默认筛选规则约束。语音识别、合成与外部聊天平台需要另外准备模型文件或第三方服务。可选依赖见 [部署依赖](deploy/server/requirements.txt)。

## Docker

进入 `deploy/server`，复制 `server.env.example` 为 `server.env` 并填写自己的配置。执行 `docker compose up -d --build`。容器使用命名卷保存 `/data`，宿主机只监听回环地址。多模型配置可挂载到容器内的 `/data/models.toml`。

## 数据和测试

本地数据默认写入 `data/`，可用 `PHOEYAIN_DATA_DIR` 指定其他路径。新库自动创建本机管理者和 Phoeyain，不预置外部账号。今日记事本按管理者和已配置的第二联系人关联人物。旧版数据导入需要显式配置迁移目录。

在本目录执行 `python -m pytest -q`。公开测试只使用示例资料和临时数据库。
