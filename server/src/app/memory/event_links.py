"""Backfill explicit event participants without copying facts or changing access.

One-time startup migration; subsequent v1 imports pass only newly created IDs.
Never guess identities from nickname substrings or recreate manually removed links.
"""
from __future__ import annotations

import json
import re
from datetime import datetime

from app.core.security import injection_reason

MARKER = "migration.event_people.v1"


def link_events(repo, now: datetime, db=None, memory_ids: list[str] | None = None) -> dict:
    if db is None:
        with repo._lock:
            if memory_ids is None and repo.get_setting(MARKER):
                return {"events": 0, "links": 0}
            backup = repo.backup(now, "pre-event-links")
            with repo._connect() as connection:
                connection.execute("BEGIN IMMEDIATE")
                result = link_events(repo, now, connection, memory_ids)
            return {**result, "backup": backup}

    if memory_ids is None and db.execute("SELECT 1 FROM settings WHERE key=?", (MARKER,)).fetchone():
        return {"events": 0, "links": 0}
    allowed = set(memory_ids) if memory_ids is not None else None
    events = [dict(r) for r in db.execute("""SELECT * FROM memories WHERE kind='long' AND category='event'
        AND in_profile=0 AND deleted_at IS NULL""") if allowed is None or r["id"] in allowed]

    # Ambiguous names are deliberately not resolved. Account mappings remain
    # authoritative, but are used for indexing only, never for authorization.
    aliases: dict[str, set[str]] = {}
    def alias(name, uid):
        if name:
            aliases.setdefault(name, set()).add(uid)
    for p in db.execute("SELECT id,names_json FROM people"):
        for name in json.loads(p["names_json"]):
            alias(name,p["id"])
    source_accounts = []
    for p in db.execute("SELECT person_id,platform,external_id FROM identities"):
        alias(("QQ" if p["platform"] == "qq" else "") + p["external_id"],p["person_id"])
        source_accounts.append((p["external_id"],p["person_id"]))
    for p in db.execute("SELECT subject_id,source_key FROM memories WHERE in_profile=1 AND source='v1' AND source_key LIKE 'node:%' AND subject_id IS NOT NULL"):
        alias(p["source_key"][5:],p["subject_id"])
    def resolve(name):
        values = aliases.get(name, set())
        return next(iter(values)) if len(values) == 1 else None

    sources = {r["source_key"]: json.loads(r["original_json"]) for r in db.execute("SELECT * FROM imported_records")}
    edge_records = {r["source_key"]: dict(r) for r in db.execute("SELECT * FROM memories WHERE source='v1' AND source_key LIKE 'edge:%'")}
    merged = set()
    for revision in db.execute("SELECT memory_id,snapshot_json FROM memory_revisions WHERE operation='organize'"):
        target = json.loads(revision["snapshot_json"]).get("organization",{}).get("target","")
        if target.startswith("merged:"):
            merged.add((revision["memory_id"],target[7:]))

    result = {"events":0,"links":0}
    for event in events:
        participants = {r[0] for r in db.execute("SELECT person_id FROM event_people WHERE memory_id=?",(event["id"],))}
        before = set(participants)
        if event["subject_id"]:
            participants.add(event["subject_id"])
        edited = db.execute("""SELECT 1 FROM memory_revisions WHERE memory_id=?
            AND actor NOT IN ('migration','organization','event-link-migration') LIMIT 1""",(event["id"],)).fetchone()
        edited = edited or db.execute("SELECT 1 FROM events WHERE type='event.saved' AND json_extract(content_json,'$.id')=? AND json_extract(content_json,'$.manual')=1 LIMIT 1",(event['id'],)).fetchone()
        if event["source"] == "v1" and not edited:
            key = event["source_key"] or ""
            name = key[5:] if key.startswith("node:") else ""
            participants.update(uid for external,uid in source_accounts
                if any(key.startswith("doc:"+prefix+"_event_"+external+"_") for prefix in ("mem","seed")))
            # Exact, existing channel identifiers in event records are explicit
            # references, not claims of identity. No bare nickname substring scan.
            participants.update(uid for account in re.findall(r"(?<![A-Za-z0-9])QQ\d{5,12}(?!\d)",event["content"])
                if (uid := resolve(account)))
            if name.startswith("Event:"):
                parts = name.split(":",3)
                if len(parts) == 4:
                    actors = re.split(r"[、,，+&\s]+",parts[2])
                    actors += re.findall(r"QQ\d{5,12}(?!\d)",parts[2])
                    participants.update(uid for item in actors if (uid := resolve(item)))
            for source_key, edge in sources.items():
                if not source_key.startswith("edge:") or not name:
                    continue
                src,dst = edge.get("source"),edge.get("target")
                peer = dst if src == name else src if dst == name else None
                uid = resolve(peer)
                record = edge_records.get(source_key)
                if not uid or not record or record["status"] != "approved" or injection_reason(edge.get("description", "")):
                    continue
                if (record["visibility"],record["session_id"]) != (event["visibility"],event["session_id"]):
                    continue
                if not record["deleted_at"] or (record["id"],event["id"]) in merged:
                    participants.add(uid)
        if participants != before:
            repo.save_memory({"id":event["id"],"source":event["source"],"participant_ids":sorted(participants)},now,
                actor="event-link-migration",expected_version=event["version"],db=db)
            result["events"] += 1
            result["links"] += len(participants-before)
    if memory_ids is None:
        repo.set_setting(MARKER,True,db)
    repo.audit(db,"events.linked",result,now)
    return result
