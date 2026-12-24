param([switch]$Start)
$ErrorActionPreference='Stop'
$projectDir=Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$exe=Join-Path $projectDir 'PhoeyainCli.exe'
if (-not (Test-Path -LiteralPath $exe)) {throw '请先运行 setup.ps1。'}
$user=[Security.Principal.WindowsIdentity]::GetCurrent().Name
$existing=Get-ScheduledTask -TaskName 'PhoeyainCli' -ErrorAction SilentlyContinue
if ($existing -and $existing.State -eq 'Running') {Write-Output '更新自启配置，不停止现有后台。'}
$action=New-ScheduledTaskAction -Execute $exe -Argument '--tray' -WorkingDirectory $projectDir
$trigger=New-ScheduledTaskTrigger -AtLogOn -User $user
$principal=New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
$settings=New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances Parallel
Register-ScheduledTask -TaskName 'PhoeyainCli' -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Description 'PhoeyainCli native desktop messaging gateway' -Force | Out-Null
if ($Start) {Start-ScheduledTask -TaskName 'PhoeyainCli'}
Write-Output '已配置 PhoeyainCli 登录自启；未修改其他网关任务。'
