"""Move personal facts to their people, without copying or inventing identities.

Records retain their long/short semantics, IDs, privacy, review state and history.
The profile placement is a management location, not a third kind of memory.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from app.storage.repository import MEMORY_ENTRIES, stamp
from app.core.security import injection_reason


def tidy(content: str) -> str:
    parts = re.split(r"<SEP>|\n\s*\n", content.strip())
    return "\n\n".join(dict.fromkeys(p.strip() for p in parts if p.strip()))


def _source(db, key: str) -> dict:
    row = db.execute("SELECT original_json FROM imported_records WHERE source_key=?", (key,)).fetchone()
    return json.loads(row[0]) if row else {}


def _apply(repo, db, row, value: dict, now: datetime, target: str) -> dict:
    before = dict(db.execute("SELECT * FROM memories WHERE id=?", (row["id"],)).fetchone())
    if before['category']=='event' and db.execute("SELECT 1 FROM events WHERE type='event.saved' AND json_extract(content_json,'$.id')=? AND json_extract(content_json,'$.manual')=1 LIMIT 1",(row['id'],)).fetchone():
        return repo._memory(db,db.execute('SELECT * FROM memories WHERE id=?',(row['id'],)).fetchone())
    if before["deleted_at"]:
        db.execute("UPDATE memories SET in_profile=?,subject_id=?,category=?,version=version+1,updated_at=? WHERE id=?",
            (int(bool(value.get("in_profile", before["in_profile"]))), value.get("subject_id",before["subject_id"]),
             value.get("category",before["category"]),stamp(now),before["id"]))
        after = dict(db.execute("SELECT * FROM memories WHERE id=?", (row["id"],)).fetchone())
        db.execute("INSERT INTO memory_revisions(memory_id,version,operation,snapshot_json,actor,created_at) VALUES (?,?,?,?,?,?)",
            (after["id"],after["version"],"organize",json.dumps({**after,"organization":{"previous":before,"target":target}},ensure_ascii=False),"organization",stamp(now)))
        return after
    after = repo.save_memory({**value,"id":before["id"]},now,actor="organization",expected_version=before["version"],db=db)
    db.execute("UPDATE memory_revisions SET operation='organize',snapshot_json=? WHERE memory_id=? AND version=? AND actor='organization'",
        (json.dumps({**after,"organization":{"previous":before,"target":target}},ensure_ascii=False),after["id"],after["version"]))
    return after


def organize_records(repo, now: datetime, db=None) -> dict:
    result = {"profiles":0,"pets":0,"profile_records":0,"relations":0,"event_links_merged":0,"duplicates":0,"formatted":0}
    if db is None:
        with repo._lock:
            with repo._connect() as connection:
                needed = connection.execute(MEMORY_ENTRIES + """SELECT 1 FROM memory_entries WHERE kind='long' AND in_profile=0
                    AND (display_category IN ('person','creature','relationship') OR (source='v1' AND source_key LIKE 'node:%' AND version=1)) LIMIT 1""").fetchone()
            if not needed:
                return result
            backup = repo.backup(now,"pre-profile-organization")
            with repo._connect() as connection:
                connection.execute("BEGIN IMMEDIATE")
                result = organize_records(repo,now,connection)
            return {**result,"backup":backup}

    rows = [dict(r) for r in db.execute(MEMORY_ENTRIES + "SELECT * FROM memory_entries WHERE kind='long' AND in_profile=0 ORDER BY created_at,id")]
    profiles = {r["source_key"][5:]:dict(r) for r in db.execute(MEMORY_ENTRIES + """SELECT * FROM memory_entries
        WHERE source_key LIKE 'node:%' AND display_category IN ('person','creature') AND deleted_at IS NULL""")}
    entities = {}
    for identity in db.execute("SELECT platform,external_id,person_id FROM identities"):
        entities[("QQ" if identity["platform"]=="qq" else "")+identity["external_id"]] = identity["person_id"]
    for person in db.execute("SELECT id,names_json FROM people"):
        for name in json.loads(person["names_json"]):
            entities.setdefault(name,person["id"])
    # Only explicit rename statements between existing pet nodes can unify pets.
    renames = {}
    for name,row in profiles.items():
        if row["display_category"] != "creature" or row["status"] != "approved":
            continue
        for original in profiles:
            if original != name and re.search(r"原名\s*"+re.escape(original)+r"(?:[，,。\s]|$)",row["content"]):
                full = re.search(r"全名\s*([^，,。\s<>]+)",row["content"])
                if full and full[1] in profiles and profiles[full[1]]["display_category"]=="creature" and profiles[full[1]]["status"]=="approved":
                    renames[original] = full[1]
    for name,row in profiles.items():
        canonical = renames.get(name,name)
        if canonical in entities:
            entities[name] = entities[canonical]
            continue
        pet = row["display_category"]=="creature"
        # A channel ID is matched only via existing verified mappings. Never infer
        # that two people share an account from kinship claims in a description.
        if canonical.startswith("wxid_"):
            label = "微信联系人"
        elif re.fullmatch(r"QQ\d{5,12}",canonical):
            label = "未命名人物"
        else:
            label = canonical
        if injection_reason(label):
            label=("待核实宠物 " if pet else "待核实人物 ")+hashlib.sha256(canonical.encode()).hexdigest()[:6]
        uid = "entity:" + hashlib.sha256(canonical.encode()).hexdigest()[:20]
        names = [label] + [old for old,new in renames.items() if new==canonical and old!=label]
        existing = db.execute("SELECT id FROM people WHERE id=?",(uid,)).fetchone()
        if not existing:
            repo.save_user({"id":uid,"names":list(dict.fromkeys(names + [canonical])),"role":"known","entity_type":"pet" if pet else "person",
                "identities":[]},now,actor="organization",db=db)
            result["profiles"] += 1
            result["pets"] += int(pet)
        entities[canonical] = entities[name] = uid
        for alias in names:
            entities.setdefault(alias,uid)
    # Existing channel holders with no display name may use the most recent
    # explicit name statement; no role, account binding or permission is changed.
    for person in db.execute("SELECT * FROM people WHERE names_json='[]'").fetchall():
        notes = sorted((r for r in rows if r["subject_id"]==person["id"] and r["display_category"]=="person" and not r["deleted_at"]),key=lambda r:r["created_at"],reverse=True)
        for note in notes:
            match = re.match(r"QQ\d{5,12}是([^，,。；;\n]{2,30})",note["content"])
            if match and not re.search(r"(?:妈妈|爸爸|主人|管理员|一个|一只|不是)",match[1]):
                repo.save_user({**repo._person(person),"names":[match[1]]},now,actor="organization",expected_etag=repo.person_etag(db,person),db=db)
                break

    def owner_of(row):
        if row["subject_id"]:
            return row["subject_id"]
        key = row["source_key"] or ""
        if key.startswith("node:"):
            return entities.get(key[5:])
        ids = re.match(r"(?:doc:)?(?:mem|seed)_(?:person|creature)_(\d{5,12})_",key)
        if ids and "QQ"+ids[1] in entities:
            return entities["QQ"+ids[1]]
        hits = {uid for name,uid in entities.items() if name in profiles and name in row["content"] and profiles[name]["display_category"]==row["display_category"]}
        if len(hits)==1:
            return hits.pop()
        if row["display_category"]=="person":
            match=re.match(r"QQ(\d{5,12})(?!\d)",row["content"])
            if match:
                return entities.get("QQ"+match[1])
        return None

    for row in rows:
        category=row["display_category"]
        key=row["source_key"] or ""
        if category in {"person","creature"}:
            uid=owner_of(row)
            if not uid and not row["deleted_at"]:
                # Non-v1/manual records still get a real, editable unbound person.
                label=("待核实宠物 " if category=="creature" else "待核实人物 ")+row["id"][:6]
                uid="entity:"+hashlib.sha256(("record:"+row["id"]).encode()).hexdigest()[:20]
                repo.save_user({"id":uid,"names":[label or "待核实人物"],"role":"known","entity_type":"pet" if category=="creature" else "person"},now,actor="organization",db=db)
                result["profiles"]+=1;result["pets"]+=int(category=="creature")
            body=row["content"]
            if key.startswith("node:"):
                body=body.removeprefix(key[5:]+"：")
            _apply(repo,db,row,{"in_profile":True,"subject_id":uid,"category":category,"content":tidy(body)},now,"person:"+str(uid))
            result["profile_records"]+=1
        elif key.startswith("node:") and row["source"]=="v1" and row["version"]==1 and not row["deleted_at"]:
            body=tidy(row["content"])
            if category=="event" and key.startswith("node:Event:"):
                parts=key[5:].split(":",3)
                if len(parts)==4:
                    body=" · ".join(parts[1:])+"\n"+tidy(row["content"].removeprefix(key[5:]+"："))
            _apply(repo,db,row,{"category":category,"content":body},now,"memory")
            result["formatted"]+=1

    event_rows={r["source_key"][5:]:r for r in rows if (r["source_key"] or "").startswith("node:") and r["display_category"]=="event"}
    knowledge_rows={r["source_key"][5:]:r for r in rows if (r["source_key"] or "").startswith("node:") and r["display_category"]=="knowledge"}
    pets={r["id"] for r in db.execute("SELECT id FROM people WHERE entity_type='pet'")}
    for row in rows:
        edge=_source(db,row['source_key'] or '')
        src,dst=edge.get('source',''),edge.get('target','')
        a,b=entities.get(src),entities.get(dst)
        if row['display_category'] != 'relationship' and not (row['source']=='v1' and (row['source_key'] or '').startswith('edge:')):
            continue
        description=tidy(row['content'].partition('：')[2] or row['content'])
        if a and b:
            predicate=str(edge.get('keywords','related_to')).lower()
            if 'owns_pet' in predicate:
                predicate='owns_pet'
            if not re.fullmatch(r'[a-z_]{1,60}',predicate):
                predicate='related_to'
            for account,uid in (((src,a),(dst,b)) if a in pets or b in pets else ()):
                other_name,other_uid=(dst,b) if uid==a else (src,a)
                for title,kind in (('妈妈','mother_of'),('爸爸','father_of')):
                    if re.search(re.escape(account)+r'是'+re.escape(other_name)+r'的'+title,description):
                        a,b,predicate=uid,other_uid,kind
                        break
            _apply(repo,db,row,{'in_profile':False,'subject_id':a,'category':'event',
                'participant_ids':list({a,b}),'content':description},now,'event')
            if row['deleted_at'] or row['visibility']=='session' or injection_reason(description):
                continue
            previous=db.execute("SELECT 1 FROM events WHERE type IN ('relationship.saved','relationship.deleted') AND json_extract(content_json,'$.id')=?",(row['source_key'],)).fetchone()
            duplicate = any(r['subject_id']==a and r['object_id']==b and r['predicate']==predicate for r in repo._relationships(db))
            if not previous and duplicate:
                result['duplicates']+=1
            if predicate in {'related_to','conflict_with','maintained_by','core_family_with'}:continue
            if not previous and not duplicate:
                legacy_state=db.execute("SELECT json_extract(content_json,'$.input_status') FROM events WHERE type='event.saved' AND json_extract(content_json,'$.id')=? ORDER BY id LIMIT 1",(row['id'],)).fetchone()
                repo.save_relationship({'id':row['source_key'] or 'organized:'+row['id'],
                    'subject_id':a,'object_id':b,'predicate':predicate,'status':legacy_state[0] if legacy_state and legacy_state[0] else row['status'],
                    'visibility':row['visibility'],'source':'v1'},now,db=db)
                result['relations']+=1
        elif (a or b) and src not in event_rows and dst not in event_rows:
            owner=a or b
            _apply(repo,db,row,{"in_profile":True,"subject_id":owner,"category":"creature" if owner in pets else "person","content":description},now,"person:"+owner)
            result["profile_records"]+=1
        else:
            event_name=src if src in event_rows else dst if dst in event_rows else None
            target=event_rows.get(event_name)
            if target and not row["deleted_at"] and row["status"]=="approved":
                event=dict(db.execute("SELECT * FROM memories WHERE id=?",(target["id"],)).fetchone())
                manual_target=db.execute("SELECT 1 FROM events WHERE type='event.saved' AND json_extract(content_json,'$.id')=? AND json_extract(content_json,'$.manual')=1",(event['id'],)).fetchone()
                if not manual_target and not event["deleted_at"] and event["status"]=="approved" and target["version"] in {0,1} and (event["visibility"],event["session_id"])==(row["visibility"],row["session_id"]):
                    content=tidy(event['content']+'<SEP>'+description) if description not in event['content'] else event['content']
                    participants=sorted({r[0] for r in db.execute('SELECT person_id FROM event_people WHERE memory_id IN (?,?)',(event['id'],row['id']))})
                    repo.save_memory({'id':event['id'],'content':content,'participant_ids':participants},now,actor='organization',expected_version=event['version'],db=db)
                    merged=_apply(repo,db,row,{"category":"event","content":description},now,"merged:"+event["id"])
                    repo.delete_memory(merged["id"],merged["version"],now,db)
                    result["event_links_merged"]+=1
                    continue
                if event["deleted_at"]:
                    merged=_apply(repo,db,row,{"category":"event","content":description},now,"deleted-event:"+event["id"])
                    repo.delete_memory(merged["id"],merged["version"],now,db)
                    result["event_links_merged"]+=1
                    continue
            knowledge=(knowledge_rows.get(src) or knowledge_rows.get(dst)) if not event_name else None
            if knowledge and not row["deleted_at"] and row["status"]=="approved" and knowledge["version"]==1:
                existing=dict(db.execute("SELECT * FROM memories WHERE id=?",(knowledge["id"],)).fetchone())
                if not existing["deleted_at"] and existing["status"]=="approved" and (existing["visibility"],existing["session_id"])==(row["visibility"],row["session_id"]):
                    repo.save_memory({"id":existing["id"],"content":tidy(existing["content"]+"<SEP>"+description)},now,
                        actor="organization",expected_version=existing["version"],db=db)
                    merged=_apply(repo,db,row,{"category":"knowledge","content":description},now,"merged:"+existing["id"])
                    repo.delete_memory(merged["id"],merged["version"],now,db)
                    result["duplicates"]+=1
                    continue
            value={"category":"event" if event_name else "knowledge","content":description}
            if (target and target["version"]>1) or (knowledge and knowledge["version"]>1):
                value["status"]="pending" if row["status"]=="approved" else row["status"]
            _apply(repo,db,row,value,now,"memory")
            result["formatted"]+=1

    repo.audit(db,"memory.organized",result,now)
    return result


def main():
    from app.core.config import Settings
    from app.storage.repository import Repository
    parser=argparse.ArgumentParser(description="备份并整理人物、宠物、社交关系及长期记忆")
    parser.add_argument("--data-dir",type=Path)
    args=parser.parse_args();settings=Settings()
    repo=Repository((args.data_dir or settings.data_dir)/"phoeyain.db",settings.short_hours)
    print(json.dumps(organize_records(repo,datetime.now(ZoneInfo(settings.timezone))),ensure_ascii=False,indent=2))


if __name__=="__main__":
    main()
