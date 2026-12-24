from desktop_gateway.security_health import snapshot


def test_history_is_diagnostic_only():
    value=snapshot([{'ThreatID':1}])
    assert value['historical_count']==1
    assert 'native_attach_blocked' not in value
    assert snapshot([])['historical_count']==0
    assert snapshot(None)['checked'] is False
