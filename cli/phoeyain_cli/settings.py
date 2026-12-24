"""Small, hidden settings helpers. Never starts native client hooks."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import time

from desktop_gateway.local_tools import save
from desktop_gateway.server_settings import probe_address
from .runtime import external_run


def startup_settings(project,enabled=None):
    """Inspect or enable/disable only this installation's interactive logon task."""
    if enabled is not None and type(enabled) is not bool:raise ValueError('无效自启选项')
    project=Path(project).resolve()
    script=r'''
$ErrorActionPreference='Stop'
[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)
$exe=$env:PHOEYAIN_CLI_EXE
$task=Get-ScheduledTask -TaskName 'PhoeyainCli' -ErrorAction SilentlyContinue
if ($task) {
    if ($task.Actions.Count -ne 1 -or [IO.Path]::GetFullPath($task.Actions[0].Execute) -ine $exe) {throw 'Task belongs to another installation'}
}
$mode=$env:PHOEYAIN_CLI_STARTUP
if ($mode -eq 'true') {
    if (-not (Test-Path -LiteralPath $exe)) {throw 'Launcher missing'}
    if ($task) {Enable-ScheduledTask -TaskName 'PhoeyainCli' | Out-Null}
    else {
        $user=[Security.Principal.WindowsIdentity]::GetCurrent().Name
        $action=New-ScheduledTaskAction -Execute $exe -Argument '--tray' -WorkingDirectory $env:PHOEYAIN_CLI_DIR
        $trigger=New-ScheduledTaskTrigger -AtLogOn -User $user
        $principal=New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
        $options=New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances Parallel
        Register-ScheduledTask -TaskName 'PhoeyainCli' -Action $action -Trigger $trigger -Principal $principal -Settings $options -Description 'PhoeyainCli native desktop messaging gateway' | Out-Null
    }
} elseif ($mode -eq 'false' -and $task) {Disable-ScheduledTask -TaskName 'PhoeyainCli' | Out-Null}
$task=Get-ScheduledTask -TaskName 'PhoeyainCli' -ErrorAction SilentlyContinue
@{ok=$true;enabled=[bool]($task -and $task.Settings.Enabled)} | ConvertTo-Json -Compress
'''
    env={**os.environ,'PHOEYAIN_CLI_EXE':str(project/'PhoeyainCli.exe'),'PHOEYAIN_CLI_DIR':str(project),
         'PHOEYAIN_CLI_STARTUP':'status' if enabled is None else str(enabled).lower()}
    try:
        result=external_run(['powershell.exe','-NoLogo','-NoProfile','-NonInteractive','-Command',script],
            env=env,stdin=subprocess.DEVNULL,capture_output=True,encoding='utf-8-sig',timeout=25,
            creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0),check=True)
        value=json.loads(result.stdout)
        if value.get('ok') is not True or type(value.get('enabled')) is not bool:raise ValueError()
        return value
    except Exception:
        return {'ok':False,'message':'无法读取或更新登录自启，请检查任务权限和安装位置'}


def main(argv=None):
    parser=argparse.ArgumentParser();parser.add_argument('--action',choices=['startup','server-test','configuration-prepare'],required=True)
    parser.add_argument('--output',required=True,type=Path);parser.add_argument('--request-id',required=True)
    parser.add_argument('--project',type=Path);parser.add_argument('--enabled',choices=['true','false'])
    parser.add_argument('--url');parser.add_argument('--config',type=Path);parser.add_argument('--draft',type=Path);args=parser.parse_args(argv)
    try:
        if args.action=='startup':result=startup_settings(args.project,None if args.enabled is None else args.enabled=='true')
        elif args.action=='server-test':result=probe_address(args.url)
        else:
            from desktop_gateway.configuration import validate_configuration,persist_configuration
            draft=json.loads(args.draft.read_text(encoding='utf-8'))
            plan=validate_configuration(args.config,draft,legacy=True)
            persist_configuration(args.config.parent,plan)
            result={'ok':True}
    except Exception as exc:
        result={'ok':False,'message':str(exc) if isinstance(exc,ValueError) else '配置未保存，请检查账号和本机日志'}
    finally:
        if args.draft is not None:args.draft.unlink(missing_ok=True)
    save(args.output,{**result,'request_id':args.request_id,'updated_at':time.time()})


if __name__=='__main__':main()
