param([string]$OutputDirectory, [string]$Python)
$ErrorActionPreference='Stop'
$projectDir=Split-Path -Parent $PSScriptRoot
if (-not $OutputDirectory) {$OutputDirectory=$projectDir}
if (-not $Python) {$Python=Join-Path $projectDir '.venv\Scripts\python.exe'}
if (-not (Test-Path -LiteralPath $python)) {throw '先运行 tools/setup.ps1 安装构建依赖。'}
& $python -m PyInstaller --noconfirm --distpath (Join-Path $projectDir 'build\engine') --workpath (Join-Path $projectDir 'build\portable') (Join-Path $projectDir 'packaging\PhoeyainCli.spec')
if ($LASTEXITCODE -ne 0) {throw '单文件构建失败。'}
& $python (Join-Path $projectDir 'packaging\pack_runtime.py')
if ($LASTEXITCODE -ne 0) {throw '运行时封装失败。'}
& $python -m PyInstaller --noconfirm --distpath $OutputDirectory --workpath (Join-Path $projectDir 'build\bootstrap') (Join-Path $projectDir 'packaging\Bootstrap.spec')
if ($LASTEXITCODE -ne 0) {throw '启动器构建失败。'}
$exe=Join-Path $OutputDirectory 'PhoeyainCli.exe'
$digest=Get-FileHash -LiteralPath $exe -Algorithm SHA256
$reports=Join-Path $projectDir 'build\reports'
New-Item -ItemType Directory -Path $reports -Force | Out-Null
Set-Content -LiteralPath (Join-Path $reports 'PhoeyainCli.sha256') -Value ($digest.Hash.ToLower()+'  PhoeyainCli.exe') -Encoding ascii
Get-Item -LiteralPath $exe | Select-Object FullName,Length
