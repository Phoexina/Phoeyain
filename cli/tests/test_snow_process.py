from pathlib import Path
import subprocess
from desktop_gateway.snow_process import snow_tree,stop_tree
from desktop_gateway.snowluma import SnowLuma


def row(root,pid,parent=1,entry='index.mjs'):
    node=str((root/'node.exe').resolve());script=str((root/entry).resolve())
    return {'ProcessId':pid,'ParentProcessId':parent,'ExecutablePath':node,
            'CommandLine':subprocess.list2cmdline([node,script]),'CreationDate':str(pid)}


def test_tree_rejects_other_node_executable_and_substring_paths(tmp_path):
    other=tmp_path/'other'
    roots,tree=snow_tree(tmp_path,[row(tmp_path,10),row(tmp_path,11,10),row(other,20),row(tmp_path,30,entry='index.mjs.other')])
    assert [r['ProcessId'] for r in roots]==[10]
    assert [r['ProcessId'] for r in tree]==[10,11]


def test_start_adopts_running_root_and_never_launches_duplicate(tmp_path,monkeypatch):
    (tmp_path/'node.exe').write_text('test');(tmp_path/'index.mjs').write_text('test')
    rows=[];starts=[]
    monkeypatch.setattr('desktop_gateway.snow_process.process_rows',lambda:rows)
    def launch(*args,**kwargs):starts.append(args);rows.append(row(tmp_path,10))
    monkeypatch.setattr('desktop_gateway.snowluma.subprocess.Popen',launch)
    snow=SnowLuma({'directory':str(tmp_path)},'123456789')
    assert snow.start() is True
    assert snow.start() is False
    assert len(starts)==1


def test_stop_never_kills_unrelated_process_or_descendant_client(tmp_path,monkeypatch):
    rows=[row(tmp_path,10),row(tmp_path,11,10),row(tmp_path/'other',20,10)]
    kills=[]
    monkeypatch.setattr('desktop_gateway.snow_process.process_rows',lambda:list(rows))
    def kill(command,**kwargs):
        pid=int(command[2]);kills.append(pid);rows[:]=[r for r in rows if r['ProcessId']!=pid]
    monkeypatch.setattr('desktop_gateway.snow_process.subprocess.run',kill)
    stop_tree(tmp_path)
    assert kills==[10,11] and [r['ProcessId'] for r in rows]==[20]
