"""Event-specific multi-group sharing; other memory domains keep their policy."""
from datetime import datetime,timezone
from app.channels.qq_groups import PERMISSION_GROUPS

EVENT_GROUPS=PERMISSION_GROUPS[1:]


def migrate_event_access(repo):
    with repo._lock,repo._connect() as db:
        columns={r['name'] for r in db.execute('PRAGMA table_info(event_records)')}
        if not columns or 'status' in columns or 'access_groups_json' in columns:return
        if db.execute('SELECT 1 FROM event_records LIMIT 1').fetchone():repo.backup(datetime.now(timezone.utc),'before-event-access-groups')
        db.execute('BEGIN IMMEDIATE')
        db.execute("ALTER TABLE event_records ADD COLUMN access_groups_json TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(access_groups_json) AND json_type(access_groups_json)='array')")
        for action in ['INSERT','UPDATE']:
            db.execute(f'''CREATE TRIGGER event_access_validate_{action.lower()} BEFORE {action} ON event_records BEGIN
                SELECT CASE WHEN EXISTS (SELECT 1 FROM json_each(NEW.access_groups_json) WHERE type<>'text' OR value NOT IN ('亲人组','亲友组','同事组','游戏组'))
                OR (SELECT count(DISTINCT value) FROM json_each(NEW.access_groups_json))<>json_array_length(NEW.access_groups_json)
                THEN RAISE(ABORT,'invalid event access groups') END; END''')


def canonical_event_access(value,current):
    import json
    groups=value.get('access_groups')
    if groups is None:groups=json.loads(current['access_groups_json']) if current else []
    if not isinstance(groups,list) or any(not isinstance(g,str) or g not in EVENT_GROUPS for g in groups):
        raise ValueError('事件可见分组无效；管理员组自动可见，无需选择')
    groups=[g for g in EVENT_GROUPS if g in groups]
    visibility=value.get('visibility',current['visibility'] if current else 'private')
    if len(groups)==len(EVENT_GROUPS):visibility='public'
    if visibility=='public':groups=[]
    return visibility,groups


def event_access_sql(repo,actor,session,scene,alias='e'):
    assert alias in {'e','ev','k','kv'}
    channel = repo.conversation_channel(session.removeprefix('onebot:group:') if session.startswith('onebot:group:') else session)
    if channel is not None or scene=='group':
        permission=channel['permission_group'] if channel else None
        if permission=='管理员组':return '1',[]
        groups=[permission] if permission in EVENT_GROUPS else []
    else:
        if actor.get('entity_type')!='pet' and '管理员组' in actor.get('groups',[]):return '1',[]
        groups=[g for g in actor.get('groups',[]) if g in EVENT_GROUPS]
    public=f"{alias}.visibility='public'"
    if not groups:return public,[]
    return '('+public+f" OR EXISTS (SELECT 1 FROM json_each({alias}.access_groups_json) ag WHERE ag.value IN ("+','.join('?' for _ in groups)+')))',groups


def event_allowed(repo,mid,actor,session,scene):
    clause,args=event_access_sql(repo,actor,session,scene)
    with repo._connect() as db:
        return bool(db.execute('SELECT 1 FROM event_records e WHERE e.id=? AND ('+clause+')',[mid]+args).fetchone())
