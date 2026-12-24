param([string]$Python='python',[switch]$QQOnly,[switch]$Portable)
$ErrorActionPreference='Stop'
$projectDir=Split-Path -Parent $PSScriptRoot
Push-Location $projectDir
try {
    & $Python -c 'import sys; assert sys.version_info >= (3,11), "Python 3.11+ required"'
    if ($LASTEXITCODE -ne 0) {throw '需要 Python 3.11 或更新版本。'}
    if (-not (Test-Path -LiteralPath '.venv\Scripts\python.exe')) {
        & $Python -m venv .venv
        if ($LASTEXITCODE -ne 0) {throw '创建虚拟环境失败。'}
    }
    $requirements=if ($QQOnly) {'desktop_gateway\requirements.txt'} else {'desktop_gateway\requirements-unified.txt'}
    & .venv\Scripts\python.exe -m pip install -r $requirements -r desktop_gateway\requirements-ui.txt
    if ($LASTEXITCODE -ne 0) {throw '安装依赖失败。'}
    if ($Portable) {
        if ($QQOnly) {throw '完整便携版需要微信依赖，请勿与 QQOnly 一起使用。'}
        & .venv\Scripts\python.exe -m pip install 'PyInstaller==6.22.3'
        if ($LASTEXITCODE -ne 0) {throw '安装打包器失败。'}
        & (Join-Path $projectDir 'packaging\build.ps1')
        Write-Output '已构建 PhoeyainCli.exe，可单独复制到 Windows x64 机器。首次启动在服务端、QQ、微信页面填写配置。'
    } else {Write-Output '源码环境已就绪。运行 python -m phoeyain_cli.ui，或执行 pwsh -File packaging/build.ps1 构建单文件 EXE。'}
} finally {Pop-Location}
