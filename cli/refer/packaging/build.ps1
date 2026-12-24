param([string]$OutputDirectory, [string]$Python)
$ErrorActionPreference='Stop'
$referDir=Split-Path -Parent $PSScriptRoot
$projectDir=Split-Path -Parent $referDir
if (-not $OutputDirectory) {$OutputDirectory=$projectDir}
if (-not $Python) {$Python=Join-Path $projectDir '.venv\Scripts\python.exe'}
if (-not (Test-Path -LiteralPath $python)) {throw '先运行 refer/tools/setup.ps1 安装构建依赖。'}
& $python -m PyInstaller --noconfirm --distpath (Join-Path $referDir 'build\engine') --workpath (Join-Path $referDir 'build\portable') (Join-Path $referDir 'packaging\PhoeyainCli.spec')
if ($LASTEXITCODE -ne 0) {throw '单文件构建失败。'}
& $python (Join-Path $referDir 'packaging\pack_runtime.py')
if ($LASTEXITCODE -ne 0) {throw '运行时封装失败。'}
& $python -m PyInstaller --noconfirm --distpath $OutputDirectory --workpath (Join-Path $referDir 'build\bootstrap') (Join-Path $referDir 'packaging\Bootstrap.spec')
if ($LASTEXITCODE -ne 0) {throw '启动器构建失败。'}
$exe=Join-Path $OutputDirectory 'PhoeyainCli.exe'
$digest=Get-FileHash -LiteralPath $exe -Algorithm SHA256
$reports=Join-Path $referDir 'build\reports'
New-Item -ItemType Directory -Path $reports -Force | Out-Null
Set-Content -LiteralPath (Join-Path $reports 'PhoeyainCli.sha256') -Value ($digest.Hash.ToLower()+'  PhoeyainCli.exe') -Encoding ascii
Get-Item -LiteralPath $exe | Select-Object FullName,Length
