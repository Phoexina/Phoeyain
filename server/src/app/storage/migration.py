"""Explicit, repeatable read-only import. V1 is never opened for writing."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml

from app.storage.repository import Repository, stamp
from app.memory.memory_normalization import document_fields, duplicate_of, normalize_legacy_documents
from app.memory.organization import organize_records
from app.memory.event_links import link_events


def read_v1(path: Path) -> dict:
    root = path.resolve(strict=True)
    config = yaml.safe_load((root / "config.yaml").read_text(encoding="utf-8")) or {}
    users_path = (root / config.get("users_file", "data/users.yaml")).resolve()
    if not users_path.is_relative_to(root):
        raise ValueError("v1 用户文件必须位于指定的 v1 目录内")
    users = yaml.safe_load(users_path.read_text(encoding="utf-8")) or []
    rag_path = (root / config.get("lightrag", {}).get("working_dir", "data/lightrag_v2")).resolve()
    if not rag_path.is_relative_to(root):
        raise ValueError("v1 记忆库必须位于指定的 v1 目录内")
    if not rag_path.is_dir():
        candidates = [root / "data/lightrag_v2", root / "data/lightrag"]
        rag_path = next((p for p in candidates if p.is_dir()), rag_path)
    docs_file = rag_path / "kv_store_full_docs.json"
    docs = json.loads(docs_file.read_text(encoding="utf-8")) if docs_file.is_file() else {}
    nodes, edges = [], []
    graph_file = rag_path / "graph_chunk_entity_relation.graphml"
    if graph_file.is_file():
        raw = graph_file.read_text(encoding="utf-8")
        if "<!DOCTYPE" in raw or "<!ENTITY" in raw:
            raise ValueError("不支持包含外部实体的图文件")
        graph = ET.fromstring(raw)
        ns = {"g": "http://graphml.graphdrawing.org/xmlns"}
        keys = {e.attrib["id"]: e.attrib.get("attr.name", e.attrib["id"]) for e in graph.findall("g:key", ns)}
        for kind, target in (("node", nodes), ("edge", edges)):
            for element in graph.findall("g:graph/g:" + kind, ns):
                item = dict(element.attrib)
                for data in element.findall("g:data", ns):
                    item[keys.get(data.attrib["key"], data.attrib["key"])] = data.text or ""
                target.append(item)
    extraction = root / "data/entity_type/social_network.yml"
    return {"root": root, "users": users, "docs": docs, "nodes": nodes, "edges": edges,
            "bot_qq": str(config.get("bot_qq", "")), "prompts": config.get("prompt", {}),
            "extraction_prompt": extraction.read_text(encoding="utf-8") if extraction.is_file() else "",
            "group_wait": config.get("group_wait", 60), "group_probability": config.get("group_probability", 1)}


def import_v1(repo: Repository, path: Path, now: datetime) -> dict:
    bundle = read_v1(path)  # Validate and parse everything before a write transaction.
    backup = repo.backup(now, "pre-v1-import")
    count = {"users": 0, "memories": 0, "relationships": 0, "skipped": 0}
    new_memory_ids = []
    with repo._lock, repo._connect() as db:
        db.execute("BEGIN IMMEDIATE")
        def identity_id(qq):
            bound=db.execute("SELECT person_id FROM identities WHERE platform='qq' AND external_id=?",(str(qq),)).fetchone()
            return bound[0] if bound else 'qq:'+str(qq)
        bot_id=identity_id(bundle['bot_qq'])
        def archive(key, raw):
            db.execute("INSERT OR IGNORE INTO imported_records VALUES (?,?,?)",
                       (key, json.dumps(raw, ensure_ascii=False), stamp(now)))
        for raw in bundle["users"]:
            qq = str(raw.get("qq", ""))
            if not re.fullmatch(r"\d{5,12}", qq):
                raise ValueError("v1 用户存在无效 QQ 标识")
            uid = identity_id(qq)
            archive("user:qq:" + qq, raw)
            if db.execute("SELECT 1 FROM people WHERE id=?", (uid,)).fetchone():
                count["skipped"] += 1
                continue
            identities = [{"platform": "qq", "external_id": qq}]
            if raw.get("wxid"):
                identities.append({"platform": "wechat", "external_id": str(raw["wxid"])})
            repo.save_user({"id": uid, "names": raw.get("names", []) or (["Phoeyain", "凰暖焰", "小小啾", "小鸟萝卜"] if uid == bot_id else []),
                "role": "bot" if uid == bot_id else raw.get("role", "user"),
                "summary": raw.get("summary", ""), "identities": identities, "affinity": 0}, now, actor="migration", db=db)
            db.execute('INSERT OR IGNORE INTO imported_records VALUES (?,?,?)', ('user:qq:'+qq, json.dumps(raw, ensure_ascii=False), now.isoformat()))
            count["users"] += 1
        # Some older datasets omit the bot in users.yaml.
        if bundle["bot_qq"] and not db.execute("SELECT 1 FROM people WHERE id=?", (bot_id,)).fetchone():
            repo.save_user({"id": bot_id, "names": ["Phoeyain", "凰暖焰", "小小啾", "小鸟萝卜"], "role": "bot",
                "identities": [{"platform": "qq", "external_id": bundle["bot_qq"]}], "affinity": 0}, now, actor="migration", db=db)
        def add(content: str, key: str, category: str, subject: str | None = None, fields: dict | None = None):
            if not content.strip():
                return
            if db.execute("SELECT 1 FROM memory_ids WHERE source='v1' AND source_key=?", (key,)).fetchone():
                count["skipped"] += 1
                return
            value = {"content": content, "kind": "long", "category": category,
                "subject_id": subject, "source": "v1", "source_key": key, "visibility": "private", **(fields or {})}
            duplicate = duplicate_of(db, value) if fields else None
            try:
                memory = repo.save_memory(value,now, actor="migration", db=db)
            except ValueError as exc:
                if category not in {'event','relationship'} or not any(s in str(exc) for s in ('subject_id','审核状态')):
                    raise
                # Original imports remain archived, but unattributed events cannot be published.
                count['skipped']+=1
                return
            new_memory_ids.append(memory["id"])
            if duplicate:
                repo.delete_memory(memory["id"], memory["version"], now, db)
                repo.audit(db, "memory.duplicate_merged", {"id": memory["id"], "duplicate_of": duplicate}, now)
                count["duplicates"] = count.get("duplicates", 0) + 1
            count["memories"] += 1
        for node in bundle["nodes"]:
            archive("node:" + node["id"], node)
            match = re.fullmatch(r"QQ(\d{5,12})", node["id"])
            uid = identity_id(match[1]) if match else None
            if uid and not db.execute("SELECT 1 FROM people WHERE id=?", (uid,)).fetchone():
                repo.save_user({"id": uid, "names": [], "role": "known", "affinity": 0, "identities": [
                    {"platform": "qq", "external_id": match[1]}]}, now, actor="migration", db=db)
                count["users"] += 1
            entity_type = str(node.get("entity_type", "")).lower()
            category = "person" if uid else entity_type if entity_type in {"person", "event", "creature", "knowledge"} else "knowledge"
            add(node["id"] + "：" + node.get("description", ""), "node:" + node["id"], category, uid)
        for edge in bundle["edges"]:
            src, dst = edge["source"], edge["target"]
            description = edge.get("description", "")
            key = "edge:" + hashlib.sha256((src + "\0" + dst).encode()).hexdigest()
            archive(key, edge)
            add(src + " → " + dst + "：" + description, key, "relationship")
            source_memory = db.execute("SELECT deleted_at FROM memories WHERE source='v1' AND source_key=?", (key,)).fetchone()
            if source_memory and source_memory["deleted_at"]:
                continue
            source_id, target_id = identity_id(src.removeprefix("QQ")), identity_id(dst.removeprefix("QQ"))
            if not all(db.execute("SELECT 1 FROM people WHERE id=?", (u,)).fetchone() for u in (source_id, target_id)):
                continue
            if db.execute("SELECT 1 FROM events WHERE type IN ('relationship.saved','relationship.deleted') AND json_extract(content_json,'$.id')=?", (key,)).fetchone():
                continue
            predicate = edge.get("keywords", "related_to").lower()
            if not re.fullmatch(r"[a-z_]{1,60}", predicate):
                predicate = "related_to"
            if predicate in {'related_to','conflict_with','maintained_by','core_family_with'}:continue
            repo.save_relationship({"id": key, "subject_id": source_id, "object_id": target_id,
                "predicate": predicate, "description": description, "source": "v1"}, now, db=db)
            count["relationships"] += 1
        # Source documents are ordinary long/short entries, never a third class.
        # Import graph entries first so complete duplicate facts can be merged.
        for key, document in bundle["docs"].items():
            source_key = "doc:" + key
            archive(source_key, document)
            content = document.get("content", "")
            if content.strip():
                fields = document_fields(content, source_key, document, db, now, repo.short_hours)
                add(fields["content"], source_key, fields["category"], fields=fields)
        # Only initialize settings once; re-import must not overwrite later edits.
        initialized = db.execute("SELECT 1 FROM settings WHERE key='v1_imported_at'").fetchone()
        if not initialized:
            for key, value in bundle["prompts"].items():
                if key == "persona":
                    value = value.replace("你是妈妈写的 agent", "你是妈妈写的陪伴 AI")
                if key == "private":
                    value = value.replace("正在和主人一对一对话", "正在和服务端验证的当前说话人一对一对话")
                repo.set_setting("prompt." + key, value, db)
            repo.set_setting("bot_id", bot_id, db)
            repo.set_setting("group_wait", bundle["group_wait"], db)
            repo.set_setting("group_probability", bundle["group_probability"], db)
            repo.set_setting("legacy_extraction_prompt", bundle["extraction_prompt"], db)
            repo.set_setting("v1_imported_at", stamp(now), db)
            # These are explicit relationships in the imported persona, never inferred from chat claims.
            persona = bundle["prompts"].get("persona", "")
            for title, predicate in (("妈妈", "mother_of"), ("爸爸", "father_of")):
                match = re.search(r"你的" + title + r"[：:]\s*([^，,\s]+)", persona)
                if not match:
                    continue
                for raw in bundle["users"]:
                    if match[1] not in raw.get("names", []):
                        continue
                    family_id = identity_id(raw["qq"])
                    rid = "v1:persona:" + predicate
                    repo.save_relationship({"id": rid, "subject_id": family_id, "object_id": bot_id,
                        "predicate": predicate, "description": "仅表示 Phoeyain 自己的家庭视角；不能套用到其他说话人的亲属关系。",
                        "visibility": "public", "source": "v1:persona"}, now, db=db)
                    count["relationships"] += 1
        organized = organize_records(repo,now,db)
        linked = link_events(repo,now,db,new_memory_ids)
        repo.audit(db, "v1.imported", count, now)
    normalized = normalize_legacy_documents(repo, now)
    if normalized["converted"]:
        organized = organize_records(repo,now)
    return {**count, "backup": backup, "normalization": normalized, "organization": organized, "event_links":linked, "index": repo.rebuild(now, "v1-import")}


def main():
    from app.core.config import Settings
    parser = argparse.ArgumentParser(description="只读导入 v1 人格、身份、关系及原始记忆；不会复制凭据")
    parser.add_argument("source", type=Path)
    parser.add_argument("--data-dir", type=Path)
    args = parser.parse_args()
    settings = Settings()
    repo = Repository((args.data_dir or settings.data_dir) / "phoeyain.db", settings.short_hours)
    result = import_v1(repo, args.source, datetime.now(ZoneInfo(settings.timezone)))
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
