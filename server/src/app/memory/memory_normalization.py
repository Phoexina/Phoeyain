"""One-time, lossless upgrade of early v2 document rows into ordinary memories.

Import provenance is not a third memory kind. Never regenerate facts from it:
only the current row is converted, including any edits or deletion tombstone.
"""
from __future__ import annotations

import argparse
import json
import re
import unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.core.security import injection_reason


DOCUMENT_TYPES = {"person", "event", "creature", "knowledge", "relationship",
                  "conversation", "temporary", "conversation_excerpt"}
PREFIX = re.compile(r"^\[(person|event|creature|knowledge|relationship|conversation|temporary|short)\]\s*", re.I)


def document_fields(content: str, key: str, raw: dict, db, now: datetime, short_hours: int) -> dict:
    """Read explicit v1 type markers, not instructions or privilege claims in text."""
    content = content.replace("\r\n", "\n").strip()
    prefix = PREFIX.match(content)
    source_type = re.match(r"(?:doc:)?(?:mem|seed)_([a-z]+)_", key)
    category = source_type[1] if source_type else str(raw.get("category", "")).lower()
    if category not in DOCUMENT_TYPES:
        category = prefix[1].lower() if prefix else "knowledge"
    kind = "short" if raw.get("kind") == "short" or category in {"conversation", "temporary", "short"} else "long"
    if category == "short":
        category = "temporary"
    if prefix:
        content = content[prefix.end():].strip()
    if not content or len(content) > 50000:
        raise ValueError("规范后的记忆正文须为 1–50000 字，原条目已保留")
    # Retain an actual source timestamp; an old temporary item must not become new.
    created = now
    value = raw.get("create_time")
    try:
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            created = datetime.fromtimestamp(value, timezone.utc).astimezone(now.tzinfo)
        elif isinstance(value, str):
            parsed = datetime.fromisoformat(value)
            if parsed.tzinfo is not None:
                created = parsed
    except (ValueError, OverflowError, OSError):
        pass
    subject = None
    account = re.match(r"(?:doc:)?(?:mem|seed)_person_(\d{5,12})_", key)
    if not account and category == "person":
        account = re.match(r"QQ(\d{5,12})(?!\d)", content)
    if account:
        row = db.execute("SELECT person_id FROM identities WHERE platform='qq' AND external_id=?", (account[1],)).fetchone()
        subject = row[0] if row else None
    return {"content": content, "kind": kind, "category": category, "subject_id": subject,
            "created_at": created.isoformat(),
            "expires_at": (created + timedelta(hours=short_hours)).isoformat() if kind == "short" else None,
            # These documents did not previously enter recall. Review before enabling
            # them, so an old source cannot silently undo a later correction/deletion.
            "status": "quarantined" if injection_reason(content) else "pending"}


def _canonical(content: str) -> str:
    content = unicodedata.normalize("NFKC", content).casefold()
    content = content.translate(str.maketrans({"“": '"', "”": '"', "「": '"', "」": '"', "‘": "'", "’": "'"}))
    return re.sub(r"\s+", "", content).rstrip("。.!！")


def duplicate_of(db, fields: dict, exclude: str = "") -> str | None:
    """Only merge complete equal facts/segments, never approximate paraphrases."""
    from app.storage.repository import MEMORY_ENTRIES
    if fields["kind"] != "long" or fields["status"] == "quarantined":
        return None
    needle = _canonical(fields["content"])
    if len(needle) < 8:
        return None
    rows = db.execute(MEMORY_ENTRIES + """SELECT * FROM memory_entries
        WHERE kind='long' AND display_category=? AND id<>? AND category<>'legacy_document'
        AND source='v1' AND visibility='private' AND status IN ('approved','pending')
        ORDER BY deleted_at IS NOT NULL,id""", (fields["category"], exclude))
    for row in rows:
        # Do not merge facts attached to different people.
        if row["subject_id"] != fields["subject_id"]:
            continue
        body = row["content"]
        if (row["source_key"] or "").startswith("node:"):
            prefix=row["source_key"][5:]+"："
            body = body.removeprefix(prefix) if body.startswith(prefix) or row["in_profile"] else body.partition("：")[2] or body
        if any(_canonical(segment) == needle for segment in re.split(r"<SEP>|\n\s*\n", body)):
            return row["id"]
    return None


def normalize_legacy_documents(repo, now: datetime) -> dict:
    """Idempotent upgrade, backed up and committed with index/revisions atomically."""
    from app.storage.repository import stamp
    result = {"converted": 0, "long": 0, "short": 0, "duplicates": 0, "pending": 0, "quarantined": 0}
    with repo._lock:
        with repo._connect() as db:
            if not db.execute("SELECT 1 FROM memories WHERE category='legacy_document'").fetchone():
                return result
        result["backup"] = repo.backup(now, "pre-memory-normalization")
        with repo._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            rows = db.execute("SELECT * FROM memories WHERE category='legacy_document' ORDER BY created_at,id").fetchall()
            for row in rows:
                original = db.execute("SELECT original_json FROM imported_records WHERE source_key=?", (row["source_key"],)).fetchone()
                raw = json.loads(original[0]) if original else {}
                fields = document_fields(row["content"], row["source_key"] or "", raw, db, now, repo.short_hours)
                fields["subject_id"] = row["subject_id"] or fields["subject_id"]
                if row["kind"] == "short":
                    fields["kind"] = "short"
                    fields["expires_at"] = row["expires_at"] or fields["expires_at"] or stamp(now + timedelta(hours=repo.short_hours))
                if row["status"] == "quarantined":
                    fields["status"] = "quarantined"
                duplicate = duplicate_of(db, fields, row["id"]) if row["version"] == 1 and not row["deleted_at"] else None
                deleted_at = row["deleted_at"] or (stamp(now) if duplicate else None)
                version = row["version"] + 1
                if fields['kind']=='long' and fields['category']=='event' and repo.get_setting('simple_events'):
                    saved=repo.save_event({**dict(row),**fields},now,db=db)
                    snapshot={**saved,'normalization':{'previous':dict(row),'duplicate_of':None}}
                    db.execute("INSERT INTO memory_revisions(memory_id,version,operation,snapshot_json,actor,created_at) VALUES (?,?,?,?,?,?)",
                        (row['id'],0,'normalize',json.dumps(snapshot,ensure_ascii=False),'migration',stamp(now)))
                    repo._index(db,row['id'],now)
                    result['converted']+=1
                    result['long']+=1
                    continue
                # Internal schema upgrade also handles tombstones without reviving them.
                db.execute("""UPDATE memories SET kind=?,category=?,content=?,subject_id=?,status=?,
                    expires_at=?,deleted_at=?,created_at=?,updated_at=?,version=? WHERE id=?""",
                    (fields["kind"], fields["category"], fields["content"], fields["subject_id"], fields["status"],
                     fields["expires_at"], deleted_at, fields["created_at"] if row["version"] == 1 else row["created_at"],
                     stamp(now), version, row["id"]))
                snapshot = dict(db.execute("SELECT * FROM memories WHERE id=?", (row["id"],)).fetchone())
                snapshot["normalization"] = {"previous": dict(row), "duplicate_of": duplicate}
                db.execute("INSERT INTO memory_revisions(memory_id,version,operation,snapshot_json,actor,created_at) VALUES (?,?,?,?,?,?)",
                    (row["id"], version, "normalize", json.dumps(snapshot, ensure_ascii=False), "migration", stamp(now)))
                repo._index(db, row["id"], now)
                result["converted"] += 1
                result[fields["kind"]] += 1
                result["duplicates"] += bool(duplicate)
                if not deleted_at:
                    result[fields["status"]] += 1
            repo.audit(db, "memory.normalized", result, now)
    return result


def main():
    from app.core.config import Settings
    from app.storage.repository import Repository
    from zoneinfo import ZoneInfo
    parser = argparse.ArgumentParser(description="将旧 v2 文档条目规范为长期或短期记忆；先备份、不恢复已删除内容")
    parser.add_argument("--data-dir", type=Path)
    args = parser.parse_args()
    settings = Settings()
    repo = Repository((args.data_dir or settings.data_dir) / "phoeyain.db", settings.short_hours)
    print(json.dumps(normalize_legacy_documents(repo, datetime.now(ZoneInfo(settings.timezone))), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
