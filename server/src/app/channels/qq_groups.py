"""QQ group entities, each with one existing permission-group membership."""
import re
from datetime import datetime,timezone
from app.core.security import ConflictError,injection_reason
from app.channels.channel_profiles import own_accounts, validate_mode, replace_members
from app.channels.qqofficial import SECONDARY_PRIVATE_SESSION

PERMISSION_GROUPS=('管理员组','亲人组','亲友组','同事组','游戏组')
MAX_GROUP_OVERVIEW = 500
DEFAULT_GROUP_INITIATIVE_LIMIT = 2
MAX_GROUP_INITIATIVE_LIMIT = 99
VOICE_TEST_CHANNEL = 'voice:private:test'
VOICE_TEST_CHECK = f"(platform='voice' AND kind='private' AND id='{VOICE_TEST_CHANNEL}')"
WECHAT_GROUP_CHECK = "(platform='wechat' AND kind='group' AND id GLOB 'wechat:group:[0-9]*@chatroom')"


def voice_test_session(actor_id):
    return f'{VOICE_TEST_CHANNEL}:{actor_id}'


def initialize_voice_channel(db):
    if 'modality' not in {row['name'] for row in db.execute('PRAGMA table_info(conversation_channels)')}:
        db.execute("ALTER TABLE conversation_channels ADD COLUMN modality TEXT NOT NULL DEFAULT 'text' CHECK(modality IN ('text','realtime_voice'))")
    db.execute("""INSERT OR IGNORE INTO conversation_channels
        (id,platform,kind,name,permission_group,initiative_limit,modality)
        VALUES (?,'voice','private','语音测试频道','管理员组',0,'realtime_voice')""", (VOICE_TEST_CHANNEL,))


QQ_PRIVATE_CHECK = "(platform='onebot' AND kind='private' AND id GLOB 'onebot:private:[1-9]*' AND length(id) BETWEEN 20 AND 27 AND substr(id,16) NOT GLOB '*[^0-9]*')"
QQ_OFFICIAL_OWNER_CHECK = "(platform='qqofficial' AND kind='private' AND id='qqofficial:private:owner')"
QQ_OFFICIAL_CHECK = f"(platform='qqofficial' AND kind='private' AND id IN ('qqofficial:private:owner','{SECONDARY_PRIVATE_SESSION}'))"


def prompt_group_info(group, scrub):
    return {"permission_group": group.get("permission_group"), "overview": scrub(group.get("overview", ""))}


def validate_group_id(value):
    if not isinstance(value,str) or not re.fullmatch(r'[1-9][0-9]{4,11}',value):
        raise ValueError('QQ群号须为5至12位数字')
    return value


def initialize_qq_groups(repo):
    with repo._lock, repo._connect() as db:
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='conversation_channels'").fetchone():
            definition=db.execute("SELECT sql FROM sqlite_master WHERE name='conversation_channels'").fetchone()[0]
            needs_private = 'onebot:private:' not in definition
            needs_voice = VOICE_TEST_CHANNEL not in definition
            if needs_private or SECONDARY_PRIVATE_SESSION not in definition or needs_voice:
                repo.backup(datetime.now(timezone.utc), 'before-voice-channels' if needs_voice else 'before-qq-private-channels')
                db.execute('PRAGMA foreign_keys=OFF')
                db.execute('BEGIN IMMEDIATE')
                updated='CREATE TABLE conversation_channels_next (' + definition.split('(', 1)[1]
                if "'wechat'" not in definition:
                    updated=updated.replace("('onebot','qqofficial')", "('onebot','qqofficial','wechat')")
                    updated=updated.replace(QQ_OFFICIAL_OWNER_CHECK, QQ_OFFICIAL_OWNER_CHECK + " OR (platform='wechat' AND kind='group' AND id GLOB 'wechat:group:[0-9]*@chatroom')")
                updated=updated.replace(QQ_OFFICIAL_OWNER_CHECK, QQ_OFFICIAL_CHECK + (' OR ' + QQ_PRIVATE_CHECK if needs_private else ''))
                if needs_voice:
                    updated = updated.replace("('onebot','qqofficial','wechat')", "('onebot','qqofficial','wechat','voice')")
                    updated = updated.replace(WECHAT_GROUP_CHECK, WECHAT_GROUP_CHECK + " OR " + VOICE_TEST_CHECK)
                db.execute(updated)
                db.execute('INSERT INTO conversation_channels_next SELECT * FROM conversation_channels')
                db.execute('DROP TABLE conversation_channels')
                db.execute('ALTER TABLE conversation_channels_next RENAME TO conversation_channels')
                if db.execute('PRAGMA foreign_key_check').fetchone():
                    raise ValueError('频道升级外键校验失败')
                db.commit()
                db.execute('PRAGMA foreign_keys=ON')
            initialize_voice_channel(db)
            return
        legacy = bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='qq_groups'").fetchone())
        if legacy:
            repo.backup(datetime.now(timezone.utc), 'before-unified-channels')
        db.execute('BEGIN IMMEDIATE')
        db.execute(f"""CREATE TABLE conversation_channels (
            id TEXT PRIMARY KEY,
            platform TEXT NOT NULL DEFAULT 'onebot' CHECK(platform IN ('onebot','qqofficial','wechat','voice')),
            kind TEXT NOT NULL DEFAULT 'group' CHECK(kind IN ('group','private')),
            name TEXT NOT NULL DEFAULT '' CHECK(length(name)<=80),
            permission_group TEXT CHECK(permission_group IS NULL OR permission_group IN ('管理员组','亲人组','亲友组','同事组','游戏组')),
            overview TEXT NOT NULL DEFAULT '' CHECK(length(overview)<={MAX_GROUP_OVERVIEW}),
            initiative_limit INTEGER NOT NULL DEFAULT {DEFAULT_GROUP_INITIATIVE_LIMIT}
                CHECK(typeof(initiative_limit)='integer' AND initiative_limit BETWEEN 0 AND {MAX_GROUP_INITIATIVE_LIMIT}),
            version INTEGER NOT NULL DEFAULT 1 CHECK(version>=1),
            CHECK((platform='onebot' AND kind='group' AND length(id) BETWEEN 5 AND 12
                AND id NOT GLOB '*[^0-9]*' AND substr(id,1,1)<>'0') OR
                {QQ_PRIVATE_CHECK} OR {QQ_OFFICIAL_CHECK} OR
                {WECHAT_GROUP_CHECK} OR {VOICE_TEST_CHECK}))""")
        if legacy:
            columns = {row['name'] for row in db.execute('PRAGMA table_info(qq_groups)')}
            overview = 'overview' if 'overview' in columns else "''"
            limit = 'initiative_limit' if 'initiative_limit' in columns else str(DEFAULT_GROUP_INITIATIVE_LIMIT)
            db.execute(f'INSERT INTO conversation_channels(id,name,permission_group,overview,initiative_limit,version) SELECT id,name,permission_group,{overview},{limit},version FROM qq_groups')
            db.execute('DROP TABLE qq_groups')
        db.execute("INSERT INTO conversation_channels(id,platform,kind,name,permission_group) VALUES ('qqofficial:private:owner','qqofficial','private','与管理者的 QQBot 私聊','管理员组')")
        initialize_voice_channel(db)
        discover_groups(db)


def discover_groups(db):
    for row in db.execute("SELECT DISTINCT session_id FROM memories WHERE session_id LIKE 'onebot:group:%'").fetchall():
        gid=row[0].removeprefix('onebot:group:')
        if re.fullmatch(r'[1-9][0-9]{4,11}',gid):
            db.execute('INSERT OR IGNORE INTO conversation_channels(id) VALUES (?)',(gid,))


class QQGroups:
    def migrate_secondary_private_channel(self, account, person_id, now):
        old_id = 'onebot:private:' + validate_group_id(account)
        new_id = SECONDARY_PRIVATE_SESSION
        with self._lock, self._connect() as db:
            db.execute('BEGIN IMMEDIATE')
            if not db.execute("SELECT 1 FROM identities WHERE platform='qq' AND external_id=? AND person_id=?",
                              (account, person_id)).fetchone():
                raise ValueError('原私聊账号与人物不匹配')
            before = db.execute('SELECT * FROM conversation_channels WHERE id=?', (old_id,)).fetchone()
            if before is None and self.get_setting('qqofficial.secondary.retired_qq') == account:
                return {'messages': 0, 'summaries': 0}
            if before is None or db.execute('SELECT 1 FROM conversation_channels WHERE id=?', (new_id,)).fetchone():
                raise ValueError('原私聊不存在或新私聊已经有记录')
            db.execute("""INSERT INTO conversation_channels(id,platform,kind,name,permission_group,overview,initiative_limit,version,speaker_info_mode)
                SELECT ?,'qqofficial','private',name,permission_group,overview,initiative_limit,version+1,speaker_info_mode
                FROM conversation_channels WHERE id=?""", (new_id, old_id))
            db.execute('UPDATE channel_members SET channel_id=? WHERE channel_id=?', (new_id, old_id))
            moved = {}
            for table in ('short_term_records','conversation_summaries','person_records','knowledge_records',
                          'event_records','expression_learning_checkpoints','expression_learning_nights'):
                moved[table] = db.execute(f'UPDATE {table} SET session_id=? WHERE session_id=?', (new_id, old_id)).rowcount
            db.execute("""UPDATE behavior_records SET details_json=json_set(details_json,'$.session',?)
                WHERE json_extract(details_json,'$.session')=?""", (new_id, old_id))
            db.execute('DELETE FROM conversation_channels WHERE id=?', (old_id,))
            self.set_setting('qqofficial.secondary.person_id', person_id, db)
            self.set_setting('qqofficial.secondary.retired_qq', account, db)
            self.audit(db, 'channel.migrated', {'from': old_id, 'to': new_id, 'counts': moved}, now)
            return {'messages': moved['short_term_records'], 'summaries': moved['conversation_summaries']}

    def sync_qq_private_channels(self, items, now):
        checked = {}
        for item in items:
            account = validate_group_id(item.get("id"))
            name = item.get("name")
            if not isinstance(name, str) or len(name) > 80 or injection_reason(name):
                raise ValueError("QQ 私聊频道名称无效")
            checked[account] = name.strip()
        with self._lock, self._connect() as db:
            db.execute('BEGIN IMMEDIATE')
            bot_accounts = own_accounts(db, 'qq')
            retired_account = self.get_setting('qqofficial.secondary.retired_qq')
            if retired_account:
                checked.pop(retired_account, None)
            for account, name in checked.items():
                if account in bot_accounts:
                    continue
                channel_id = f'onebot:private:{account}'
                if not name or name == account:
                    known = db.execute("""SELECT json_extract(p.names_json,'$[0]') FROM people p
                        JOIN identities i ON i.person_id=p.id WHERE i.platform='qq' AND i.external_id=?""",
                        (account,)).fetchone()
                    name = (known[0] or '') if known else ''
                db.execute("""INSERT INTO conversation_channels(id,platform,kind,name)
                    VALUES (?,'onebot','private',?) ON CONFLICT(id) DO UPDATE SET name=excluded.name,version=version+1
                    WHERE conversation_channels.name='' AND excluded.name<>''""", (channel_id, name))
                db.execute("INSERT OR IGNORE INTO channel_members VALUES (?,'qq',?)",
                           (channel_id, account))
        return set(checked) - bot_accounts

    def sync_wechat_groups(self, groups, now):
        if not isinstance(groups,list) or len(groups)>10000:raise ValueError('微信群列表无效')
        checked={}
        for group in groups:
            gid=group.get('id') if isinstance(group,dict) else None
            name=group.get('name') if isinstance(group,dict) else None
            if not isinstance(gid,str) or not re.fullmatch(r'[1-9][0-9]{3,30}@chatroom',gid):raise ValueError('微信群标识无效')
            if not isinstance(name,str) or len(name)>80 or injection_reason(name):raise ValueError('微信群名称无效')
            if gid in checked and checked[gid]!=name.strip():raise ValueError('微信群名称冲突')
            checked[gid]=name.strip()
        added=updated=0
        with self._lock,self._connect() as db:
            db.execute('BEGIN IMMEDIATE')
            for gid,name in checked.items():
                key='wechat:group:'+gid
                row=db.execute('SELECT * FROM conversation_channels WHERE id=?',(key,)).fetchone()
                if row is None:
                    db.execute("INSERT INTO conversation_channels(id,platform,kind,name) VALUES (?,'wechat','group',?)",(key,name));added+=1
                elif row['name']!=name:
                    db.execute('UPDATE conversation_channels SET name=?,version=version+1 WHERE id=?',(name,key));updated+=1
            result={'total':len(checked),'added':added,'updated':updated}
            for group in groups:
                if 'members' in group:replace_members(db,'wechat:group:'+group['id'],'wechat',group['members'])
            self.audit(db,'wechat_groups.synced',result,now)
            return result

    def conversation_channels(self):
        with self._lock, self._connect() as db:
            discover_groups(db)
            return [dict(row) for row in db.execute('SELECT * FROM conversation_channels ORDER BY name,id')]

    def conversation_channel(self, channel_id):
        if channel_id.startswith('onebot:group:'):channel_id=channel_id.removeprefix('onebot:group:')
        with self._connect() as db:
            row = db.execute('SELECT * FROM conversation_channels WHERE id=?', (channel_id,)).fetchone()
            return dict(row) if row else None

    def save_conversation_channel(self, channel_id, name, permission_group, now, expected_version, *, overview=None, initiative_limit=None, speaker_info_mode=None):
        validate_mode(speaker_info_mode)
        channel = self.conversation_channel(channel_id)
        if channel is None:
            raise ValueError('频道不存在，请刷新')
        if channel_id == VOICE_TEST_CHANNEL:
            raise ValueError('语音测试频道固定属于管理员组')
        if channel['kind'] == 'group' and channel['platform']=='onebot':
            self.save_qq_group(channel_id, name, permission_group, now, expected_version,
                               overview=overview, initiative_limit=initiative_limit, speaker_info_mode=speaker_info_mode)
            return self.conversation_channel(channel_id)
        if not isinstance(name, str) or len(name)>80 or injection_reason(name):
            raise ValueError('频道名称须为80字以内的普通文本')
        if permission_group not in PERMISSION_GROUPS:
            raise ValueError('请选择一个现有权限组')
        if overview is not None and (not isinstance(overview,str) or len(overview)>MAX_GROUP_OVERVIEW or injection_reason(overview)):
            raise ValueError('频道概述无效')
        if initiative_limit is not None and (type(initiative_limit) is not int or not 0<=initiative_limit<=MAX_GROUP_INITIATIVE_LIMIT):
            raise ValueError('主动发言上限无效')
        with self._lock, self._connect() as db:
            db.execute('BEGIN IMMEDIATE')
            before = dict(db.execute('SELECT * FROM conversation_channels WHERE id=?', (channel_id,)).fetchone())
            if type(expected_version) is not int or before['version'] != expected_version:
                raise ConflictError('频道已变化，请刷新后编辑')
            db.execute('UPDATE conversation_channels SET name=?,permission_group=?,overview=?,initiative_limit=?,speaker_info_mode=?,version=version+1 WHERE id=?',
                       (name.strip(),permission_group,overview.strip() if overview is not None else before['overview'],
                        initiative_limit if initiative_limit is not None else before['initiative_limit'],speaker_info_mode or before['speaker_info_mode'],channel_id))
            result = dict(db.execute('SELECT * FROM conversation_channels WHERE id=?', (channel_id,)).fetchone())
            self.audit(db, 'channel.saved', {'before':before,'after':result}, now)
            return result

    def sync_qq_groups(self,groups,now):
        if not isinstance(groups,list) or len(groups)>10000:raise ValueError('QQ群列表格式无效，未同步')
        checked={}
        for group in groups:
            if not isinstance(group,dict) or isinstance(group.get('group_id'),bool):raise ValueError('QQ群资料格式无效，未同步')
            gid=validate_group_id(str(group.get('group_id','')))
            name=group.get('group_name')
            if not isinstance(name,str) or len(name)>80 or injection_reason(name):raise ValueError('QQ群名称无效，未同步')
            if gid in checked and checked[gid]!=name.strip():raise ValueError('QQ群资料重复且名称冲突，未同步')
            checked[gid]=name.strip()
        added=updated=0
        with self._lock,self._connect() as db:
            db.execute('BEGIN IMMEDIATE')
            for gid,name in checked.items():
                row=db.execute('SELECT * FROM conversation_channels WHERE id=?',(gid,)).fetchone()
                if row is None:
                    db.execute('INSERT INTO conversation_channels(id,name) VALUES (?,?)',(gid,name));added+=1
                elif row['name']!=name:
                    db.execute('UPDATE conversation_channels SET name=?,version=version+1 WHERE id=?',(name,gid));updated+=1
            result={'total':len(checked),'added':added,'updated':updated}
            for group in groups:
                if 'members' in group:replace_members(db,str(group['group_id']),'qq',group['members'])
            self.audit(db,'qq_groups.synced',result,now)
            return result

    def qq_groups(self):
        with self._lock,self._connect() as db:
            discover_groups(db)
            return [dict(row) for row in db.execute("SELECT id,name,permission_group,overview,initiative_limit,version,speaker_info_mode FROM conversation_channels WHERE kind='group' AND platform='onebot' ORDER BY name,id")]

    def qq_group_for_session(self,session_id):
        if session_id.startswith('wechat:group:'):return self.conversation_channel(session_id)
        if not session_id.startswith('onebot:group:'):return None
        with self._connect() as db:
            row=db.execute('SELECT * FROM conversation_channels WHERE id=?',(session_id.removeprefix('onebot:group:'),)).fetchone()
            return dict(row) if row else None

    def qq_group_redactor(self, extra_groups=()):
        with self._connect() as db:
            groups = db.execute("SELECT id,name FROM conversation_channels WHERE kind='group'").fetchall()
        groups.extend(extra_groups)
        ids = {group['id'] for group in groups} | {group['id'].removeprefix('wechat:group:') for group in groups}
        names = {group['name'].strip() for group in groups if group['name']}
        patterns = [r'(?:QQ\s*群号?|群号)\s*[:：#]?\s*[0-9]{5,12}(?![0-9])']
        patterns.extend(rf'(?<![0-9]){re.escape(value)}(?![0-9])' for value in sorted(ids, key=len, reverse=True))
        for name in sorted(names - {''}, key=len, reverse=True):
            value = re.escape(name)
            if name.isascii():
                value = rf'(?<![a-z0-9_]){value}(?![a-z0-9_])'
            elif len(name) == 1:
                value = rf'(?<!\w){value}(?!\w)'
            patterns.append(value)
        pattern = re.compile('|'.join(patterns), re.IGNORECASE)
        return lambda text: pattern.sub('[群标识已隐藏]', text) if text else text

    def observe_qq_group(self,group_id,name=''):
        validate_group_id(group_id)
        if not isinstance(name,str) or len(name)>80 or injection_reason(name):name=''
        with self._lock,self._connect() as db:
            db.execute('INSERT OR IGNORE INTO conversation_channels(id,name) VALUES (?,?)',(group_id,name.strip()))

    def save_qq_group(self,group_id,name,permission_group,now,expected_version=None,*,overview=None,initiative_limit=None,speaker_info_mode=None):
        validate_mode(speaker_info_mode)
        validate_group_id(group_id)
        if not isinstance(name,str) or len(name)>80 or injection_reason(name):raise ValueError('群名须为80字以内的普通文本')
        if permission_group is not None and permission_group not in PERMISSION_GROUPS:
            raise ValueError('QQ群必须且只能选择一个现有权限组')
        if overview is not None and (not isinstance(overview,str) or len(overview)>MAX_GROUP_OVERVIEW or injection_reason(overview)):
            raise ValueError(f'群聊概述须为 {MAX_GROUP_OVERVIEW} 字以内的普通文本')
        if initiative_limit is not None and (type(initiative_limit) is not int or not 0 <= initiative_limit <= MAX_GROUP_INITIATIVE_LIMIT):
            raise ValueError(f'每日主动发言上限须为 0 至 {MAX_GROUP_INITIATIVE_LIMIT} 的整数')
        if expected_version is not None and (isinstance(expected_version,bool) or not isinstance(expected_version,int) or expected_version<1):
            raise ValueError('群组版本无效')
        with self._lock,self._connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row=db.execute('SELECT * FROM conversation_channels WHERE id=?',(group_id,)).fetchone()
            if permission_group is None and (not row or row['permission_group'] is not None):
                raise ValueError('请选择一个现有权限组')
            if (row and row['version']!=expected_version) or (not row and expected_version is not None):
                raise ConflictError('群组已变化或已存在，请刷新后编辑')
            version=row['version']+1 if row else 1
            overview_text = overview.strip() if overview is not None else row['overview'] if row else ''
            if initiative_limit is None:
                initiative_limit = row['initiative_limit'] if row else DEFAULT_GROUP_INITIATIVE_LIMIT
            db.execute('''INSERT INTO conversation_channels(id,name,permission_group,overview,initiative_limit,version,speaker_info_mode) VALUES (?,?,?,?,?,?,?)
                ON CONFLICT(id) DO UPDATE SET name=excluded.name,permission_group=excluded.permission_group,
                overview=excluded.overview,initiative_limit=excluded.initiative_limit,version=excluded.version,speaker_info_mode=excluded.speaker_info_mode''',
                (group_id,name.strip(),permission_group,overview_text,initiative_limit,version,speaker_info_mode or (row['speaker_info_mode'] if row else 'speakers')))
            result=dict(db.execute('SELECT id,name,permission_group,overview,initiative_limit,version,speaker_info_mode FROM conversation_channels WHERE id=?',(group_id,)).fetchone())
            self.audit(db,'qq_group.saved',{'before':dict(row) if row else None,'after':result},now)
            return result
