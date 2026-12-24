# EXE 构建

唯一入口：在项目根目录运行 `pwsh -File refer/packaging/build.ps1`。

1. [PhoeyainCli.spec](refer/packaging/PhoeyainCli.spec) 收集明确允许的源码、资源、依赖和授权文件，在 `refer/build/engine/` 生成单进程引擎。
2. [pack_runtime.py](refer/packaging/pack_runtime.py) 将引擎打包到 `refer/build/runtime.zip`，这是内部载荷，不是发布文件。
3. [Bootstrap.spec](refer/packaging/Bootstrap.spec) 把载荷放入便携启动器。启动器准备用户缓存后退出，引擎负责全部常驻功能。
4. 最终只发布根目录 `PhoeyainCli.exe`，校验值在 `refer/build/reports/`。

不生成安装包、C# 启动器或源码包。不得收集 `PhoeyainCli.json`、用户数据、第三方客户端程序或密钥。构建依赖通过 `refer/tools/setup.ps1` 准备；便携验证用 `refer/tools/check_portable.py`。
