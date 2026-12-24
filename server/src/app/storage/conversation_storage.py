"""Per-message processing marks and immutable summaries covering original ID ranges."""
import json,re
from datetime import datetime,timedelta,timezone
from app.memory.memory_schema import PARTITIONS,LEGACY_PARTITIONS,install_memory_view
from app.core.security import ConflictError


CONTEXT_RECORDS = """
    kind='short' AND deleted_at IS NULL AND status='approved'
    AND (expires_at IS NULL OR julianday(expires_at)>julianday(?))
    AND (session_id LIKE 'onebot:group:%' OR session_id LIKE 'onebot:private:%'
         OR session_id LIKE 'wechat:group:%' OR session_id LIKE 'wechat:private:%'
         OR session_id LIKE 'qqofficial:private:%')
"""


def stamp(now):
    if now.tzinfo is None:raise ValueError('时间必须包含时区')
    return now.isoformat()


def initialize_message_quotes(repo):
    with repo._lock, repo._connect() as db:
        db.execute('BEGIN IMMEDIATE')
        columns = {row['name'] for row in db.execute('PRAGMA table_info(short_term_records)')}
        if 'mentions_json' not in columns:
            db.execute("ALTER TABLE short_term_records ADD COLUMN mentions_json TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(mentions_json) AND json_type(mentions_json)='array')")
        if 'quoted_message_json' not in columns:
            db.execute("ALTER TABLE short_term_records ADD COLUMN quoted_message_json TEXT CHECK(quoted_message_json IS NULL OR (json_valid(quoted_message_json) AND json_type(quoted_message_json)='object'))")
        if 'forwarded_messages_json' not in columns:
            db.execute("""ALTER TABLE short_term_records ADD COLUMN forwarded_messages_json TEXT
                CHECK(forwarded_messages_json IS NULL OR (json_valid(forwarded_messages_json) AND json_type(forwarded_messages_json)='array'))""")


def disable_conversation_expiry(repo):
    """Conversation lifecycle is controlled by checkpoints, not a wall-clock TTL."""
    with repo._lock,repo._connect() as db:
        if repo.get_setting('conversation_expiry_removed',False):return
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='conversation_summaries'").fetchone():return
        repo.backup(datetime.now(timezone.utc),'before-removing-conversation-expiry')
        db.execute('BEGIN IMMEDIATE')
        db.execute("UPDATE short_term_records SET expires_at=NULL WHERE category='conversation' AND deleted_at IS NULL")
        db.execute('UPDATE conversation_summaries SET expires_at=NULL WHERE deleted_at IS NULL')
        repo.set_setting('conversation_expiry_removed',True,db)


def decode_message_metadata(record):
    record['mentions'] = json.loads(record.pop('mentions_json', '[]'))
    raw = record.pop('quoted_message_json', None)
    if raw is not None:
        record['quoted_message'] = json.loads(raw)
    raw = record.pop('forwarded_messages_json', None)
    if raw is not None:
        record['forwarded_messages'] = json.loads(raw)
    return record


def initialize_conversation_storage(repo):
    with repo._lock,repo._connect() as db:
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='conversation_summaries'").fetchone():return
        if db.execute('SELECT 1 FROM short_term_records LIMIT 1').fetchone():
            raise ValueError('此数据库使用早期 v2 对话结构，请使用当前 v2 数据库。')
        db.execute('BEGIN IMMEDIATE')
        original=db.execute("SELECT sql FROM sqlite_master WHERE name='short_term_records'").fetchone()[0]
        definition=re.sub(r'CREATE TABLE\s+["`\[]?short_term_records["`\]]?','CREATE TABLE conversation_summaries',original,count=1,flags=re.I)
        db.execute(definition)
        for name in ('short_checkpoint','long_checkpoint'):db.execute('ALTER TABLE short_term_records ADD COLUMN '+name+' TEXT')
        db.execute('ALTER TABLE conversation_summaries ADD COLUMN long_checkpoint TEXT')
        for name in ('source_start_id','source_end_id'):db.execute('ALTER TABLE conversation_summaries ADD COLUMN '+name+' TEXT REFERENCES memory_ids(id)')
        db.execute('CREATE INDEX summaries_session ON conversation_summaries(session_id,created_at)')
        db.execute('CREATE INDEX conversation_progress ON short_term_records(session_id,short_checkpoint,long_checkpoint)')
        for trigger in ('memories_insert','memories_update','memories_delete'):db.execute('DROP TRIGGER '+trigger)
        db.execute('DROP VIEW memories')
        partitions=LEGACY_PARTITIONS if db.execute("SELECT 1 FROM sqlite_master WHERE name='relationship_records'").fetchone() else PARTITIONS
        install_memory_view(db,partitions,simple_events=bool(repo.get_setting('simple_events')))
        if db.execute('PRAGMA foreign_key_check').fetchone():raise ValueError('对话检查点初始化外键校验失败')


def install_range_guards(repo):
    with repo._connect() as db:
        db.execute('BEGIN IMMEDIATE')
        if 'source_cutoff' not in {row['name'] for row in db.execute('PRAGMA table_info(conversation_summaries)')}:
            db.execute('ALTER TABLE conversation_summaries ADD COLUMN source_cutoff TEXT')
        if 'excluded_source_ids_json' not in {row['name'] for row in db.execute('PRAGMA table_info(conversation_summaries)')}:
            db.execute("ALTER TABLE conversation_summaries ADD COLUMN excluded_source_ids_json TEXT NOT NULL DEFAULT '[]'")
        for operation in ('INSERT','UPDATE'):
            db.execute('''CREATE TRIGGER IF NOT EXISTS summary_range_'''+operation.lower()+''' BEFORE '''+operation+''' ON conversation_summaries
                WHEN (NEW.source_start_id IS NULL)!=(NEW.source_end_id IS NULL) OR
                    (NEW.source_start_id IS NOT NULL AND NOT EXISTS(
                        SELECT 1 FROM short_term_records a JOIN memory_ids ka ON ka.id=a.id
                        JOIN short_term_records b ON b.id=NEW.source_end_id JOIN memory_ids kb ON kb.id=b.id
                        WHERE a.id=NEW.source_start_id AND a.session_id=NEW.session_id AND b.session_id=NEW.session_id
                        AND a.category='conversation' AND b.category='conversation' AND ka.sequence<=kb.sequence))
                BEGIN SELECT RAISE(ABORT,'invalid summary source range'); END''')


def invalidate_summary(db,mid):
    db.execute('''UPDATE short_term_records SET short_checkpoint=NULL WHERE session_id=(SELECT session_id FROM conversation_summaries WHERE id=?)
        AND NOT EXISTS (SELECT 1 FROM conversation_summaries s WHERE s.id=? AND (
            julianday(short_term_records.created_at)>=julianday(s.source_cutoff)
            OR short_term_records.id IN (SELECT value FROM json_each(s.excluded_source_ids_json))))
        AND id IN (SELECT id FROM memory_ids WHERE sequence BETWEEN
            (SELECT sequence FROM memory_ids WHERE id=(SELECT source_start_id FROM conversation_summaries WHERE id=?)) AND
            (SELECT sequence FROM memory_ids WHERE id=(SELECT source_end_id FROM conversation_summaries WHERE id=?)))''',(mid,mid,mid,mid))


def enrich(db,value):
    if value.get('kind')!='short':return
    table='conversation_summaries' if value.get('source')=='conversation_summary' else 'short_term_records'
    row=db.execute('SELECT * FROM '+table+' WHERE id=?',(value['id'],)).fetchone()
    if not row:return
    value['long_checkpoint']=row['long_checkpoint']
    if table=='short_term_records':
        value['short_checkpoint']=row['short_checkpoint']
        if 'quoted_message_json' in row.keys():
            value['mentions_json']=row['mentions_json']
            value['quoted_message_json']=row['quoted_message_json']
            value['forwarded_messages_json']=row['forwarded_messages_json']
            decode_message_metadata(value)
        return
    value.update(source_start_id=row['source_start_id'],source_end_id=row['source_end_id'])
    endpoints=[db.execute('SELECT sequence FROM memory_ids WHERE id=?',(row[name],)).fetchone() for name in ('source_start_id','source_end_id')]
    value['source_start_sequence']=endpoints[0][0] if endpoints[0] else None
    value['source_end_sequence']=endpoints[1][0] if endpoints[1] else None


def invalidate_original(db,mid,now):
    original=db.execute("SELECT r.session_id,r.created_at,k.sequence FROM short_term_records r JOIN memory_ids k ON k.id=r.id WHERE r.id=? AND r.category='conversation'",(mid,)).fetchone()
    if not original:return
    summaries=db.execute('''SELECT s.id FROM conversation_summaries s
        JOIN memory_ids a ON a.id=s.source_start_id JOIN memory_ids b ON b.id=s.source_end_id
        WHERE s.session_id=? AND s.deleted_at IS NULL AND ? BETWEEN a.sequence AND b.sequence
        AND (s.source_cutoff IS NULL OR julianday(?)<julianday(s.source_cutoff))
        AND ? NOT IN (SELECT value FROM json_each(s.excluded_source_ids_json))''',
        (original['session_id'],original['sequence'],original['created_at'],mid)).fetchall()
    for summary in summaries:
        invalidate_summary(db,summary['id'])
        db.execute('UPDATE conversation_summaries SET deleted_at=?,updated_at=?,version=version+1 WHERE id=?',(stamp(now),stamp(now),summary['id']))
        db.execute('DELETE FROM memory_fts WHERE memory_id=?',(summary['id'],))
    db.execute('UPDATE short_term_records SET short_checkpoint=NULL,long_checkpoint=NULL WHERE id=?',(mid,))


FOLDED='''NOT EXISTS(SELECT 1 FROM conversation_summaries s JOIN memory_ids a ON a.id=s.source_start_id
    JOIN memory_ids b ON b.id=s.source_end_id WHERE s.session_id=m.session_id AND m.rowid BETWEEN a.sequence AND b.sequence
    AND (s.source_cutoff IS NULL OR julianday(m.created_at)<julianday(s.source_cutoff))
    AND m.id NOT IN (SELECT value FROM json_each(s.excluded_source_ids_json))
    AND s.deleted_at IS NULL AND s.status='approved' AND (s.expires_at IS NULL OR julianday(s.expires_at)>julianday(?)))'''
CONVERSATION_TAIL = 10
COMPACTION_MIN_MESSAGES = 50
COMPACTION_GAP = timedelta(minutes=10)


def new_other_count(rows):
    return sum(row['message_role'] == 'user' and row['short_checkpoint'] is None and row['long_checkpoint'] is None
               for row in rows)


class ConversationStorage:
    def _raw_context(self,db,session,now,cutoff=None,*,include_processed=False):
        rows = db.execute('SELECT m.*, r.short_checkpoint, r.long_checkpoint, r.quoted_message_json,r.mentions_json,r.forwarded_messages_json, '+FOLDED+''' AS unfolded
            FROM memories m JOIN short_term_records r ON r.id=m.id
            WHERE m.session_id=? AND m.category='conversation' AND m.kind='short'
            AND m.status='approved' AND m.deleted_at IS NULL
            AND (m.expires_at IS NULL OR julianday(m.expires_at)>julianday(?))
            AND (? IS NULL OR julianday(m.created_at)<julianday(?))
            ORDER BY m.rowid''', (stamp(now), session, stamp(now), cutoff, cutoff))
        visible = []
        previous_processed = False
        for row in rows:
            # Silence follows its preceding conversation message. It is never sent to daily extraction.
            if row['source'] != 'conversation_silent':
                previous_processed = row['long_checkpoint'] is not None
            if row['unfolded']:
                record = dict(row)
                del record['unfolded']
                visible.append((decode_message_metadata(record), previous_processed))
        if include_processed:
            return [record for record,_ in visible]
        return ([record for record, processed in visible[:-CONVERSATION_TAIL] if not processed]
                + [record for record, _ in visible[-CONVERSATION_TAIL:]])

    def _chronological_history(self, db, session_id, now, limit=None):
        rows = sorted(self._raw_context(db, session_id, now), key=lambda row: datetime.fromisoformat(row['created_at']))
        return rows if limit is None else rows[-limit:]

    def history(self,session_id,now,limit=100):
        with self._connect() as db:return self._chronological_history(db,session_id,now,limit)

    def group_participation(self, session_id, now, bot_id):
        with self._connect() as db:
            messages = [row for row in self._raw_context(db, session_id, now)
                        if row["source"] != "conversation_silent" and row["visibility"] in ("session", "public")
                        and (row["message_role"] == "user"
                             or (row["message_role"] == "assistant" and row["subject_id"] == bot_id))]
            total = len(messages)
            own = sum(row["message_role"] == "assistant" for row in messages)
            speakers = len({row["subject_id"] for row in messages if row["subject_id"] is not None})
            if session_id.startswith(('onebot:private:', 'wechat:private:', 'qqofficial:private:')):
                member_count = 2
            else:
                channel_id = session_id.removeprefix("onebot:group:")
                peers = db.execute("""SELECT count(*) FROM channel_members m
                    WHERE m.channel_id=? AND NOT EXISTS (
                        SELECT 1 FROM identities i WHERE i.platform=m.platform
                        AND i.external_id=m.external_id AND i.person_id=?)""", (channel_id, bot_id)).fetchone()[0]
                # Member snapshots omit the bot. A group without a snapshot has no known target.
                member_count = peers + 1 if peers else None
        return {"self_messages": own, "total_messages": total, "speakers": speakers, "channel_member_count": member_count,
                "self_share_percent": round(100 * own / total, 2) if total else None,
                "target_share_percent": round(200 / member_count, 2) if member_count else None}

    _SLEEP_MESSAGES = """FROM short_term_records
        WHERE category='conversation' AND message_role='user' AND source='conversation'
        AND status='approved' AND deleted_at IS NULL AND visibility IN ('session','public')
        AND julianday(created_at)>=julianday(?) AND julianday(created_at)<julianday(?)
        AND (expires_at IS NULL OR julianday(expires_at)>julianday(?))"""

    def wake_review_groups(self, review, now):
        with self._connect() as db:
            return [r['session_id'] for r in db.execute('SELECT session_id '+self._SLEEP_MESSAGES+"""
                AND (session_id LIKE 'onebot:group:%' OR session_id LIKE 'wechat:group:%')
                GROUP BY session_id ORDER BY max(julianday(created_at)) DESC, session_id
                """, (review['slept_at'], review['woke_at'], stamp(now)))]

    def wake_review_history(self, session_id, review, now, limit=100):
        with self._connect() as db:
            rows = db.execute('SELECT rowid, * '+self._SLEEP_MESSAGES+"""
                AND session_id=? ORDER BY julianday(created_at) DESC, rowid DESC LIMIT ?
                """, (review['slept_at'], review['woke_at'], stamp(now), session_id, limit)).fetchall()
        return [decode_message_metadata(dict(row)) for row in reversed(rows)]

    def latest_conversation_times(self, session_ids, now):
        with self._connect() as db:
            rows = db.execute('''SELECT candidate.value AS session_id, (
                SELECT created_at FROM short_term_records
                WHERE session_id=candidate.value AND category='conversation'
                  AND message_role IN ('user','assistant') AND source<>'conversation_silent'
                  AND status='approved' AND deleted_at IS NULL AND julianday(created_at)<=julianday(?)
                ORDER BY julianday(created_at) DESC, rowid DESC LIMIT 1
                ) AS latest FROM json_each(?) AS candidate''', (stamp(now), json.dumps(session_ids)))
            return {row['session_id']: row['latest'] for row in rows if row['latest'] is not None}

    def recent_channel_messages(self, session_id, now, limit=10):
        with self._connect() as db:
            rows = db.execute("""SELECT * FROM short_term_records
                WHERE session_id=? AND category='conversation' AND source<>'conversation_silent'
                  AND message_role IN ('user','assistant') AND visibility IN ('session','public')
                  AND status='approved' AND deleted_at IS NULL AND julianday(created_at)<=julianday(?)
                  AND (expires_at IS NULL OR julianday(expires_at)>julianday(?))
                ORDER BY julianday(created_at) DESC,rowid DESC LIMIT ?""",
                (session_id,stamp(now),stamp(now),limit)).fetchall()
        return [decode_message_metadata(dict(row)) for row in reversed(rows)]

    def compaction_snapshot(self,session_id,now):
        if not session_id.startswith(('onebot:group:','onebot:private:','wechat:group:')):return None
        with self._connect() as db:
            rows=self._chronological_history(db,session_id,now)
        count = new_other_count(rows)
        if count < COMPACTION_MIN_MESSAGES:
            return None
        messages = [row for row in rows if row['source'] != 'conversation_silent']
        times = [datetime.fromisoformat(row['created_at']) for row in messages]
        for index in range(len(messages) - COMPACTION_MIN_MESSAGES, 0, -1):
            if times[index] - times[index - 1] > COMPACTION_GAP:
                cutoff = messages[index]['created_at']
                older = [row for row in rows if datetime.fromisoformat(row['created_at']) < times[index]]
                return {'session_id':session_id,'rows':older,'examined':rows,'source_cutoff':cutoff,
                        'retained':len(messages)-index,'new_messages':count,
                        'trigger_message_id':next(row['id'] for row in reversed(messages) if row['message_role']=='user')}
        return None

    def commit_compaction(self,snapshot,paragraph,now):
        with self._lock,self._connect() as db:
            db.execute('BEGIN IMMEDIATE')
            for old in snapshot['examined']:
                row=db.execute('SELECT version,deleted_at,short_checkpoint,long_checkpoint FROM short_term_records WHERE id=?',(old['id'],)).fetchone()
                if not row or row['deleted_at'] or any(row[key] != old[key] for key in ('version','short_checkpoint','long_checkpoint')):
                    raise ConflictError('整理期间原文或检查点已变化')
            saved=self.save_memory({'kind':'short','category':'temporary','content':paragraph,'source':'conversation_summary',
                'session_id':snapshot['session_id'],'visibility':'session','status':'approved'},now,actor='conversation_organizer',db=db)
            rows=snapshot['rows'];processed=all(r['long_checkpoint'] is not None for r in rows)
            first = min(rows, key=lambda row: row['rowid'])
            last = max(rows, key=lambda row: row['rowid'])
            # Late messages can put originals already covered by a previous summary inside this ID range.
            included_ids = {row['id'] for row in rows}
            candidates = db.execute('''SELECT r.id FROM short_term_records r JOIN memory_ids k ON k.id=r.id
                WHERE r.session_id=? AND r.category='conversation' AND k.sequence BETWEEN ? AND ?
                AND julianday(r.created_at)<julianday(?) ORDER BY k.sequence''',
                (snapshot['session_id'],first['rowid'],last['rowid'],snapshot['source_cutoff']))
            excluded_ids = json.dumps([row['id'] for row in candidates if row['id'] not in included_ids])
            db.execute('''UPDATE conversation_summaries SET source_start_id=?,source_end_id=?,source_cutoff=?,
                excluded_source_ids_json=?,long_checkpoint=? WHERE id=?''',
                (first['id'],last['id'],snapshot['source_cutoff'],excluded_ids,stamp(now) if processed else None,saved['id']))
            db.executemany('UPDATE short_term_records SET short_checkpoint=? WHERE id=?',[(stamp(now),r['id']) for r in snapshot['examined']])
            saved=self._memory(db,db.execute('SELECT * FROM memories WHERE id=?',(saved['id'],)).fetchone())
            db.execute('UPDATE memory_revisions SET snapshot_json=? WHERE memory_id=? AND version=?',(json.dumps(saved,ensure_ascii=False),saved['id'],saved['version']))
            self.audit(db,'conversation.compacted',{'session':snapshot['session_id'],'other_messages':snapshot['new_messages'],'retained':snapshot['retained'],'summary_id':saved['id']},now)
            return saved

    def conversation_summaries(self,session_id,now,db=None):
        if db is None:
            with self._connect() as db:return self.conversation_summaries(session_id,now,db)
        rows=db.execute("SELECT s.* FROM memories s WHERE s.source='conversation_summary' AND s.session_id=? AND s.deleted_at IS NULL AND s.status='approved' AND (s.expires_at IS NULL OR julianday(s.expires_at)>julianday(?)) ORDER BY s.rowid",(session_id,stamp(now))).fetchall()
        enriched=[self._memory(db,r) for r in rows]
        latest=next((r['id'] for r in reversed(enriched) if r['long_checkpoint'] is not None),None)
        return [r for r in enriched if r['long_checkpoint'] is None or r['id']==latest]

    def conversation_summary(self,session_id,now):
        rows=self.conversation_summaries(session_id,now)
        return rows[-1] if rows else None

    def context_sessions(self,now):
        with self._connect() as db:
            sessions=db.execute(f"""SELECT session_id,max(created_at) latest FROM memories WHERE {CONTEXT_RECORDS}
                GROUP BY session_id ORDER BY max(rowid) DESC LIMIT 200""",(stamp(now),)).fetchall()
            result=[]
            for session in sessions:
                rows=self._raw_context(db,session['session_id'],now);summaries=self.conversation_summaries(session['session_id'],now,db)
                result.append({**dict(session),'history_count':min(len(rows),100),'has_summary':bool(summaries),'summary_count':len(summaries),
                    'new_other_messages':new_other_count(rows)})
            return result

    def has_context_records(self, session_id, now):
        with self._connect() as db:
            return db.execute(f"SELECT 1 FROM memories WHERE session_id=? AND {CONTEXT_RECORDS} LIMIT 1",
                              (session_id, stamp(now))).fetchone() is not None

    def prompt_context(self,session_id,now):
        with self._connect() as db:
            db.execute('BEGIN')
            summaries=self.conversation_summaries(session_id,now,db)
            return {'session_id':session_id,'summary':summaries[-1] if summaries else None,'summaries':summaries,
                    'history':self._chronological_history(db,session_id,now,100),'history_limit':100}

    def summary_originals(self,mid,limit=1000,offset=0):
        with self._connect() as db:
            summary=db.execute('SELECT s.*,a.sequence lo,b.sequence hi FROM conversation_summaries s LEFT JOIN memory_ids a ON a.id=s.source_start_id LEFT JOIN memory_ids b ON b.id=s.source_end_id WHERE s.id=? AND s.deleted_at IS NULL',(mid,)).fetchone()
            if not summary:raise KeyError(mid)
            args=(summary['session_id'],summary['lo'],summary['hi'])
            args=(*args,summary['source_cutoff'],summary['source_cutoff'])
            args=(*args,summary['excluded_source_ids_json'])
            sql=""" FROM memories m JOIN short_term_records r ON r.id=m.id
                WHERE m.session_id=? AND m.rowid BETWEEN ? AND ? AND m.category='conversation' AND m.deleted_at IS NULL
                AND m.status='approved' AND (? IS NULL OR julianday(m.created_at)<julianday(?))
                AND m.id NOT IN (SELECT value FROM json_each(?))"""
            total=db.execute('SELECT count(*)'+sql,args).fetchone()[0]
            return {'items':[decode_message_metadata(dict(r)) for r in db.execute(
                'SELECT m.*,r.forwarded_messages_json,r.mentions_json'+sql+' ORDER BY m.rowid LIMIT ? OFFSET ?',
                args+(limit,offset))],'total':total,'offset':offset}

    def daily_summary_plans(self, db, sources, start, end):
        sessions = {row['session_id'] for row in sources if row['category']=='conversation' or row['source']=='conversation_summary'}
        plans = {}
        for session in sorted(sessions):
            if not session.startswith(('onebot:group:', 'onebot:private:', 'wechat:group:', 'qqofficial:private:')):
                continue
            previous = self.conversation_summaries(session, end, db)
            # A compaction may have run after the cutoff and covered next-day messages.
            # Leave that channel's context intact until the next nightly window.
            if any(datetime.fromisoformat(row['created_at']) >= end for row in previous):
                continue
            records = self._raw_context(db, session, end, stamp(end), include_processed=True)
            records.sort(key=lambda row: datetime.fromisoformat(row['created_at']))
            # _raw_context has already removed originals covered by active summaries.
            # A historical start ID is provenance, not a boundary for the next batch.
            if not previous:
                prior = [row for row in records if datetime.fromisoformat(row['created_at']) < start]
                recent = [row for row in records if datetime.fromisoformat(row['created_at']) >= start]
                retained = {row['id'] for row in prior[-CONVERSATION_TAIL:] + recent}
                records = [row for row in records if row['id'] in retained]
            older, tail = records[:-CONVERSATION_TAIL], records[-CONVERSATION_TAIL:]
            if previous or older:
                plans[session] = {'previous':previous,'older':older,'tail':tail}
        return plans

    def publish_daily_summary(self, db, session, plan, paragraph, end, now):
        previous, older = plan['previous'], plan['older']
        starts = [(r['source_start_sequence'], r['source_start_id']) for r in previous if r['source_start_id']]
        ends = [(r['source_end_sequence'], r['source_end_id']) for r in previous if r['source_end_id']]
        if older:
            starts.append(min((row['rowid'], row['id']) for row in older))
            ends.append(max((row['rowid'], row['id']) for row in older))
        db.executemany('UPDATE conversation_summaries SET long_checkpoint=? WHERE id=? AND long_checkpoint IS NULL',
                       [(stamp(now), row['id']) for row in previous])
        saved = self.save_memory({'kind':'short','category':'temporary','source':'conversation_summary',
            'content':paragraph,'session_id':session,'visibility':'session','status':'approved'},
            now,actor='daily_memory',db=db)
        # A late, older message can give the summary a higher ID than its retained tail.
        retained_ids = json.dumps([row['id'] for row in plan['tail']])
        db.execute('''UPDATE conversation_summaries SET source_start_id=?,source_end_id=?,source_cutoff=?,excluded_source_ids_json=?,long_checkpoint=?
            WHERE id=?''', (min(starts)[1] if starts else None,max(ends)[1] if ends else None,stamp(end),retained_ids,stamp(now),saved['id']))
        saved = self._memory(db,db.execute('SELECT * FROM memories WHERE id=?',(saved['id'],)).fetchone())
        db.execute('UPDATE memory_revisions SET snapshot_json=? WHERE memory_id=? AND version=?',
                   (json.dumps(saved,ensure_ascii=False),saved['id'],saved['version']))
        self.audit(db,'conversation.summary_refreshed',{'session':session,'summary_id':saved['id'],
            'previous_summary_ids':[r['id'] for r in previous],'retained':len(plan['tail'])},now)
        return saved['id']

    def daily_sources(self,end,start=None):
        """Prefer complete unprocessed summaries; never feed their originals twice."""
        start=start or end-timedelta(days=1)
        with self._connect() as db:
            db.execute('BEGIN')
            raw=[decode_message_metadata(dict(r)) for r in db.execute('''SELECT m.*,r.long_checkpoint,r.quoted_message_json,r.mentions_json FROM memories m JOIN short_term_records r ON r.id=m.id
                WHERE m.kind='short' AND m.status='approved' AND m.deleted_at IS NULL AND m.source<>'conversation_silent'
                AND r.long_checkpoint IS NULL AND julianday(m.created_at)>=julianday(?) AND julianday(m.created_at)<julianday(?)
                ORDER BY m.session_id,m.rowid''',(stamp(start),stamp(end)))]
            eligible={r['id']:r for r in raw};covered=set();summaries=[]
            for row in db.execute('''SELECT m.*,s.source_cutoff,s.excluded_source_ids_json FROM memories m JOIN conversation_summaries s ON s.id=m.id
                WHERE m.deleted_at IS NULL AND m.status='approved' AND s.long_checkpoint IS NULL
                ORDER BY m.session_id,m.rowid''').fetchall():
                summary=self._memory(db,row)
                cutoff=summary.pop('source_cutoff')
                excluded_ids=summary.pop('excluded_source_ids_json')
                originals=[dict(r) for r in db.execute('''SELECT r.id,r.version,r.long_checkpoint,r.visibility FROM short_term_records r JOIN memory_ids k ON k.id=r.id
                    WHERE r.session_id=? AND r.category='conversation' AND r.deleted_at IS NULL AND r.status='approved'
                    AND r.source<>'conversation_silent' AND k.sequence BETWEEN ? AND ?
                    AND (? IS NULL OR julianday(r.created_at)<julianday(?))
                    AND r.id NOT IN (SELECT value FROM json_each(?)) ORDER BY k.sequence''',
                    (summary['session_id'],summary['source_start_sequence'],summary['source_end_sequence'],
                     cutoff,cutoff,excluded_ids))]
                if originals:
                    if not all(r['id'] in eligible and r['id'] not in covered for r in originals):continue
                elif not start<=datetime.fromisoformat(summary['created_at'])<end:continue
                summary['_covered']=[{'id':r['id'],'version':r['version']} for r in originals]
                summary['_source_private']=any(r['visibility']=='private' for r in originals)
                covered.update(r['id'] for r in originals);summaries.append(summary)
            return sorted(summaries+[r for r in raw if r['id'] not in covered],key=lambda r:(r['session_id'],r.get('source_start_sequence') or r['rowid']))

    def validate_daily_sources(self,db,rows):
        for source in rows:
            checks=[source]+source.get('_covered',[])
            for old in checks:
                table='conversation_summaries' if old is source and source['source']=='conversation_summary' else 'short_term_records'
                row=db.execute(f'SELECT version,deleted_at,status,long_checkpoint FROM {table} WHERE id=?',(old['id'],)).fetchone()
                if not row or row['deleted_at'] or row['status']!='approved' or row['version']!=old['version'] or row['long_checkpoint'] is not None:
                    raise ConflictError('每日整理期间原文、摘要或长期检查点已变化')

    def mark_daily_sources(self,db,rows,now):
        for source in rows:
            table='conversation_summaries' if source['source']=='conversation_summary' else 'short_term_records'
            db.execute(f'UPDATE {table} SET long_checkpoint=? WHERE id=?',(stamp(now),source['id']))
            db.executemany('UPDATE short_term_records SET long_checkpoint=? WHERE id=?',[(stamp(now),r['id']) for r in source.get('_covered',[])])
        # Summaries created after some originals were already organized need no duplicate extraction.
        db.execute('''UPDATE conversation_summaries AS s SET long_checkpoint=? WHERE s.long_checkpoint IS NULL AND s.deleted_at IS NULL
            AND s.source_start_id IS NOT NULL AND s.source_end_id IS NOT NULL AND NOT EXISTS(
                SELECT 1 FROM short_term_records r JOIN memory_ids k ON k.id=r.id
                WHERE r.session_id=s.session_id AND r.category='conversation' AND r.deleted_at IS NULL AND r.status='approved'
                AND r.source<>'conversation_silent' AND r.long_checkpoint IS NULL
                AND (s.source_cutoff IS NULL OR julianday(r.created_at)<julianday(s.source_cutoff))
                AND r.id NOT IN (SELECT value FROM json_each(s.excluded_source_ids_json))
                AND k.sequence BETWEEN (SELECT sequence FROM memory_ids WHERE id=s.source_start_id) AND (SELECT sequence FROM memory_ids WHERE id=s.source_end_id))''',(stamp(now),))
