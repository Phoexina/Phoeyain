import asyncio
import json
import urllib.error
import pytest
from desktop_gateway.snowluma import SnowLuma,SnowError
from desktop_gateway.connection_preferences import ConnectionPreferences


def test_service_check_does_not_attach_qq_or_require_qq_login(tmp_path):
    snow=SnowLuma({'directory':str(tmp_path)},'123456789');calls=[]
    snow.request=lambda path,method='GET':calls.append((path,method)) or {'list':[]}
    asyncio.run(snow.ensure_service(lambda *args:None))
    assert calls==[('/api/processes','GET')]


def test_disabling_auto_management_prevents_starting_snow(tmp_path):
    snow=SnowLuma({'directory':str(tmp_path)},'123456789');started=[]
    def offline(*args):raise urllib.error.URLError('offline')
    snow.request=offline;snow.start=lambda:started.append(True)
    with pytest.raises(SnowError,match='自动管理已关闭'):
        asyncio.run(snow.ensure(lambda *args:None,allow_start=False))
    assert not started


def test_old_three_connection_preferences_migrate_without_enabling_disabled_transports(tmp_path):
    data=tmp_path/'data';data.mkdir()
    (data/'gateway-preferences.json').write_text(json.dumps({'retry_seconds':0,'enabled':{'server':True,'qq':False,'wechat':False}}))
    p=ConnectionPreferences(tmp_path,dict(server=True,snow=True,qq=True,wechat=True))
    assert p.snapshot()['enabled']==dict(server=True,snow=True,qq=False,wechat=False)
    assert p.retry_seconds==0
