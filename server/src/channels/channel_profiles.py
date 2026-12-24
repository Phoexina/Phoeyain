"""Per-channel profile selection and verified membership snapshots."""
import re


MODES = ('speakers', 'members')
INLINE_MEMBER_LIMIT = 4


def own_accounts(db, platform):
    return {row[0] for row in db.execute('''SELECT external_id FROM identities
        WHERE platform=? AND person_id=(SELECT json_extract(value,'$') FROM settings WHERE key='bot_id')''', (platform,))}


def validate_mode(mode):
    if mode is not None and mode not in MODES:
        raise ValueError('人物信息引入范围须为仅发言人或全部群组成员')


def initialize(repo):
    with repo._lock, repo._connect() as db:
        if 'speaker_info_mode' not in {r['name'] for r in db.execute('PRAGMA table_info(conversation_channels)')}:
            db.execute("ALTER TABLE conversation_channels ADD COLUMN speaker_info_mode TEXT NOT NULL DEFAULT 'speakers' CHECK(speaker_info_mode IN ('speakers','members'))")
        db.execute('''CREATE TABLE IF NOT EXISTS channel_members (
            channel_id TEXT NOT NULL REFERENCES conversation_channels(id) ON DELETE CASCADE,
            platform TEXT NOT NULL CHECK(platform IN ('qq','wechat')),external_id TEXT NOT NULL,
            PRIMARY KEY(channel_id,platform,external_id))''')
        for platform in ('qq', 'wechat'):
            db.executemany('DELETE FROM channel_members WHERE platform=? AND external_id=?',
                           [(platform, account) for account in own_accounts(db, platform)])


def replace_members(db, channel_id, platform, members):
    if not isinstance(members,list) or len(members)>10000:
        raise ValueError('群成员列表无效')
    if any(not isinstance(m,str) or not 1<=len(m)<=200 or m!=m.strip() or '\x00' in m or
           (platform=='qq' and not re.fullmatch(r'[1-9][0-9]{4,11}',m)) for m in members):
        raise ValueError('群成员身份无效')
    db.execute('DELETE FROM channel_members WHERE channel_id=?', (channel_id,))
    db.executemany('INSERT INTO channel_members VALUES(?,?,?)',
                   [(channel_id, platform, member) for member in sorted(set(members) - own_accounts(db, platform))])


class ChannelProfiles:
    def channel_member_lists(self, channel_id=None):
        # A channel list needs counts and at most four names per channel.
        with self._connect() as db:
            rows = db.execute('''WITH members AS (
                SELECT m.channel_id, m.external_id, p.id AS person_id, json_extract(p.names_json,'$[0]') AS name,
                count(*) OVER (PARTITION BY m.channel_id) AS total,
                row_number() OVER (PARTITION BY m.channel_id ORDER BY p.id IS NULL,
                                   json_extract(p.names_json,'$[0]'), m.external_id) AS position
                FROM channel_members m
                LEFT JOIN identities i ON i.platform=m.platform AND i.external_id=m.external_id
                LEFT JOIN people p ON p.id=i.person_id
                WHERE (? IS NULL OR m.channel_id=?)
                AND (p.id IS NULL OR p.id IS NOT (SELECT json_extract(value,'$') FROM settings WHERE key='bot_id'))
                ) SELECT * FROM members WHERE ? IS NOT NULL OR total<=? OR position=1 ORDER BY channel_id,position''',
                (channel_id, channel_id, channel_id, INLINE_MEMBER_LIMIT))
            result = {}
            for row in rows:
                snapshot = result.setdefault(row['channel_id'], {'count': row['total'], 'items': []})
                if channel_id is not None or row['total'] <= INLINE_MEMBER_LIMIT:
                    snapshot['items'].append({key: row[key] for key in ('external_id','person_id','name')})
            return result

    def channel_profile_people(self, session):
        channel=self.conversation_channel(session)
        if not channel or channel.get('speaker_info_mode')!='members':
            return set()
        with self._connect() as db:
            return {r[0] for r in db.execute('''SELECT DISTINCT i.person_id FROM channel_members m
                JOIN identities i ON i.platform=m.platform AND i.external_id=m.external_id WHERE m.channel_id=?''', (channel['id'],))}
