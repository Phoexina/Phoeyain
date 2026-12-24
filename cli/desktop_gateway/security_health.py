"""Read Defender detection metadata; never changes protection or exclusions."""
import argparse
import json
import os
from pathlib import Path
import subprocess
from phoeyain_cli.runtime import external_output


def defender_frida_alerts():
    script="""[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false);
Get-MpThreatDetection -ErrorAction Stop | Where-Object {
 $_.InitialDetectionTime -gt (Get-Date).AddDays(-1) -and
 ($_.Resources -match 'frida-[0-9a-f]+')
} | Select-Object ThreatID,InitialDetectionTime,ActionSuccess | ConvertTo-Json -Compress
"""
    try:
        raw=external_output(['powershell','-NoProfile','-NonInteractive','-Command',script],timeout=15,
            stderr=subprocess.DEVNULL,stdin=subprocess.DEVNULL,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        rows=json.loads(raw.decode('utf-8-sig') or '[]')
        return rows if isinstance(rows,list) else [rows]
    except (OSError,ValueError,subprocess.SubprocessError):return None


def snapshot(alerts):
    if alerts is None:return {'checked':False,'message':'无法读取 Defender 历史记录'}
    return {'checked':True,'historical_count':len(alerts),
            'message':f'发现 {len(alerts)} 条历史记录，不代表本次连接失败' if alerts else '近期未发现 Frida 相关历史记录'}


def main(argv=None):
    parser=argparse.ArgumentParser();parser.add_argument('--output',required=True,type=Path);args=parser.parse_args(argv)
    value=snapshot(defender_frida_alerts());args.output.parent.mkdir(parents=True,exist_ok=True)
    temp=args.output.with_suffix('.tmp');temp.write_text(json.dumps(value,ensure_ascii=False),encoding='utf-8');os.replace(temp,args.output)


if __name__=='__main__':main()
