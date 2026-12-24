"""Relationship queries, edits and duplicate address cleanup."""
from __future__ import annotations

import hashlib
import json
import re
import uuid

from app.memory.relationship_schema import address_key
from app.core.security import ConflictError, injection_reason


class RelationshipRecords:
    def _relationships(self, db):
        snapshots = {}
        for event in db.execute("SELECT content_json FROM events WHERE type='relationship.saved' ORDER BY id"):
            state = json.loads(event[0]).get('snapshot')
            if state:
                snapshots[(state['subject_id'],state['predicate'],state['object_id'])] = state
        result = []
        for row in db.execute('SELECT * FROM relationships ORDER BY subject_id,predicate,object_id'):
            pair = (row['subject_id'],row['predicate'],row['object_id'])
            state = snapshots.get(pair, {})
            result.append({**dict(row), 'id':state.get('id',hashlib.sha256(json.dumps(pair).encode()).hexdigest()),
                'version':state.get('version',1), 'source':state.get('source','manual'),
                'visibility':'public', 'status':state.get('status','approved'),
                'active':state.get('status','approved') == 'approved', 'description':'',
                'record_id':None, 'deleted_source':False})
        return result

    def relationships(self, active_only=False):
        with self._connect() as db:
            return [r for r in self._relationships(db) if r['active'] or not active_only]

    def remove_duplicate_addresses(self, db, now, *, object_id=None):
        names_query = 'SELECT id,names_json FROM people'
        rows = db.execute(names_query) if object_id is None else db.execute(names_query+' WHERE id=?', (object_id,))
        names = {uid: {address_key(name) for name in json.loads(raw)} for uid, raw in rows}
        removed = cleared = 0
        for relation in self._relationships(db):
            text = relation['text']
            if not text or address_key(text) not in names.get(relation['object_id'], ()):
                continue
            if relation['predicate'] == 'social_calls_as':
                self._delete_relationship(db, relation, now)
                removed += 1
            else:
                self.save_relationship({**relation, 'text': ''}, now, relation['version'], db=db)
                cleared += 1
        return {'removed': removed, 'cleared': cleared}

    def save_relationship(self, value, now, expected_version=None, db=None):
        if value.get('predicate') in {'related_to','conflict_with','maintained_by'}:
            raise ValueError('该关系类型已停用，请使用明确的关系类型')
        if value.get('predicate')=='core_family_with':
            raise ValueError('家庭归属使用人物分组，不再保存同属核心家庭关系')
        if db is None:
            with self._lock, self._connect() as connection:
                connection.execute('BEGIN IMMEDIATE')
                return self.save_relationship(value, now, expected_version, connection)
        # Existing importers may still supply prose; it is saved only as an event.
        relations = self._relationships(db)
        current = next((r for r in relations if r['id'] == value.get('id')), None)
        if current and expected_version != current['version']:
            raise ConflictError('关系条目已更新，请刷新后重试')
        if not re.fullmatch(r'[a-z_]{1,60}', value['predicate']):
            raise ValueError('关系类型请使用小写英文与下划线')
        if value['subject_id'] == value['object_id']:
            raise ValueError('请选择两个不同的人物')
        if value['predicate']=='owns_pet':
            pet=db.execute('SELECT entity_type FROM people WHERE id=?',(value['object_id'],)).fetchone()
            if not pet or pet[0]!='pet':raise ValueError('饲养关系的对象必须是宠物')
        if value['predicate'] in {'partner_of','spouse_of'}:
            other='spouse_of' if value['predicate']=='partner_of' else 'partner_of'
            if any(r is not current and r['predicate']==other and {r['subject_id'],r['object_id']}=={value['subject_id'],value['object_id']} for r in relations):
                raise ConflictError('恋爱与已婚关系不能并存，请编辑原关系类型')
        if injection_reason(value.get('description','')):
            raise ValueError('关系描述不能包含指令')
        text=value.get('text',current.get('text','') if current else '')
        if not isinstance(text,str) or len(text)>200 or injection_reason(text):
            raise ValueError('专属称呼须为200字以内的普通文本')
        text=text.strip()
        if text:
            target = db.execute('SELECT names_json FROM people WHERE id=?', (value['object_id'],)).fetchone()
            if target and address_key(text) in {address_key(name) for name in json.loads(target[0])}:
                raise ValueError('专属称呼与对方的名字或别名重复')
        status = value.get('status','approved')
        description_visibility = value.get('visibility', 'private')
        if status not in {'approved','pending','quarantined'} or description_visibility not in {'private','public'}:
            raise ValueError('关系审核状态或事件可见范围无效')
        pair = (value['subject_id'],value['predicate'],value['object_id'])
        duplicate = next((r for r in relations if (r['subject_id'],r['predicate'],r['object_id']) == pair and r is not current), None)
        if duplicate:
            if 'text' in value and text!=duplicate.get('text',''):
                raise ConflictError('关系已存在，请编辑已有关系的专属称呼')
            return duplicate
        rid = current['id'] if current else value.get('id') or uuid.uuid4().hex
        if current:
            db.execute('DELETE FROM relationships WHERE subject_id=? AND predicate=? AND object_id=?',
                (current['subject_id'],current['predicate'],current['object_id']))
        db.execute('INSERT INTO relationships(subject_id,predicate,object_id,text) VALUES (?,?,?,?)', (*pair,text))
        saved = {**dict(zip(('subject_id','predicate','object_id'),pair)), 'id':rid,
            'version':current['version']+1 if current else 1,'status':status,'visibility':'public',
            'source':value.get('source',current['source'] if current else 'manual'),'description':'','text':text}
        description = value.get('description','').strip()
        event_key = rid + ':' + hashlib.sha256(description.encode()).hexdigest()[:16]
        if description and not db.execute("SELECT 1 FROM memories WHERE (source='v1' AND source_key=? AND content=?) OR (source='relationship_description' AND source_key=?)",(rid,description,event_key)).fetchone():
            self.save_memory({'kind':'long','category':'event','content':description,
                'subject_id':pair[0], 'participant_ids':[pair[0],pair[2]], 'visibility':description_visibility,
                'status':status,'source':'relationship_description','source_key':event_key},now,db=db)
        self.audit(db,'relationship.saved',{'id':rid,'snapshot':saved},now)
        return {**saved,'active':status=='approved','record_id':None,'deleted_source':False}

    def delete_relationship(self, rid, version, now):
        with self._lock, self._connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = next((r for r in self._relationships(db) if r['id']==rid),None)
            if row is None or row['version'] != version:
                raise ConflictError('关系条目已更新或不存在')
            self._delete_relationship(db, row, now)

    def _delete_relationship(self, db, row, now):
        db.execute('DELETE FROM relationships WHERE subject_id=? AND predicate=? AND object_id=?',
            (row['subject_id'],row['predicate'],row['object_id']))
        self.audit(db,'relationship.deleted',{'id':row['id']},now)
