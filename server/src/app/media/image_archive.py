"""Shared image files and the chat references that point to them."""
from __future__ import annotations

from datetime import timedelta
from hashlib import sha256
import sqlite3

from app.media.qq_images import DownloadedImage


ACTIVE = """m.category='conversation' AND m.message_role='user'
    AND m.visibility IN ('session','public') AND m.deleted_at IS NULL AND m.status='approved'
    AND (m.expires_at IS NULL OR julianday(m.expires_at)>julianday(?))"""
IMAGE_ROWS = "FROM chat_images i JOIN short_term_records m ON m.id=i.message_id"
ANALYSIS_RETENTION = timedelta(days=5)
STICKER_REACTIONS = (
    "开心", "赞同", "得意", "喜欢", "羡慕", "感谢", "撒娇", "害羞", "尴尬", "难过", "委屈", "疲惫", "震惊", "疑惑",
    "无语", "嫌弃", "生气", "害怕", "安慰", "无意义冒泡", "其他反应", "含义不明确",
)


def clear_legacy_sticker_label(db, table):
    db.execute(f"""UPDATE {table}
        SET reaction=CASE WHEN reaction='玩梗' THEN NULL ELSE reaction END,
            description=CASE WHEN description='玩梗' THEN NULL
                WHEN description LIKE '%，表情包玩梗图' THEN substr(description,1,length(description)-length('，表情包玩梗图'))
                ELSE description END
        WHERE reaction='玩梗' OR description='玩梗' OR description LIKE '%，表情包玩梗图'""")


def initialize_images(repo):
    with repo.image_connection() as images:
        images.execute("BEGIN IMMEDIATE")
        columns = {row[1] for row in images.execute("PRAGMA table_info(images)")}
        if "content" in columns:
            images.execute("ALTER TABLE images RENAME TO images_with_payload")
        images.execute("""CREATE TABLE IF NOT EXISTS images (
            digest TEXT PRIMARY KEY, mime TEXT NOT NULL, kind TEXT, description TEXT, reaction TEXT)""")
        if "manual_sticker" not in {row[1] for row in images.execute("PRAGMA table_info(images)")}:
            images.execute("ALTER TABLE images ADD COLUMN manual_sticker INTEGER NOT NULL DEFAULT 0")
        if "content" in columns:
            for digest, mime, content in images.execute("SELECT digest,mime,content FROM images_with_payload"):
                if sha256(content).hexdigest() != digest:
                    raise ValueError("图片迁移校验失败")
                repo.write_image_file(digest, content)
                if repo.image_file_path(digest).read_bytes() != content:
                    raise ValueError("图片文件与旧缓存不一致")
                images.execute("INSERT INTO images(digest,mime) VALUES (?,?)", (digest,mime))
            images.execute("DROP TABLE images_with_payload")
        clear_legacy_sticker_label(images, "images")
    migrated = []
    with repo._lock, repo._connect() as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""CREATE TABLE IF NOT EXISTS chat_images (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            message_id TEXT NOT NULL REFERENCES short_term_records(id),
            position INTEGER NOT NULL,
            mime TEXT,
            kind TEXT,
            description TEXT,
            last_attempt TEXT,
            digest TEXT,
            UNIQUE(message_id,position))""")
        if "digest" not in {row["name"] for row in db.execute("PRAGMA table_info(chat_images)")}:
            db.execute("ALTER TABLE chat_images ADD COLUMN digest TEXT")
        if "source_label" not in {row["name"] for row in db.execute("PRAGMA table_info(chat_images)")}:
            db.execute("ALTER TABLE chat_images ADD COLUMN source_label TEXT")
        if "native_sticker" not in {row["name"] for row in db.execute("PRAGMA table_info(chat_images)")}:
            db.execute("ALTER TABLE chat_images ADD COLUMN native_sticker INTEGER NOT NULL DEFAULT 0")
        db.execute("""CREATE TABLE IF NOT EXISTS native_sticker_analysis (
            digest TEXT PRIMARY KEY, description TEXT, reaction TEXT, last_attempt TEXT)""")
        db.execute("CREATE INDEX IF NOT EXISTS chat_images_digest ON chat_images(digest)")
        db.execute("""CREATE TABLE IF NOT EXISTS image_analysis (
            digest TEXT PRIMARY KEY,
            kind TEXT,
            description TEXT,
            last_used_at TEXT NOT NULL,
            last_attempt TEXT)""")
        reactions = ",".join("?" for _ in STICKER_REACTIONS)
        for table in ("chat_images", "image_analysis"):
            if "reaction" in {row["name"] for row in db.execute(f"PRAGMA table_info({table})")}:
                continue
            db.execute(f"ALTER TABLE {table} ADD COLUMN reaction TEXT")
            reset_attempt = ",last_attempt=NULL" if table == "image_analysis" else ""
            db.execute(f"""UPDATE {table}
                SET reaction=CASE WHEN description IN ({reactions}) THEN description END,
                    description=NULL{reset_attempt} WHERE kind='sticker'""", STICKER_REACTIONS)
        for table in ("chat_images", "image_analysis", "native_sticker_analysis"):
            clear_legacy_sticker_label(db, table)
        previous = db.execute("SELECT * FROM chat_images WHERE mime IS NOT NULL ORDER BY id").fetchall()
        with repo.image_connection() as images:
            imported = {row[0] for row in images.execute("SELECT digest FROM images")}
        for row in previous:
            path = repo._image_path(row["id"], row["message_id"])
            if row["digest"] in imported:
                if path.is_file():
                    migrated.append((path, row["digest"]))
                continue
            try:
                if not path.is_file():
                    db.execute("UPDATE chat_images SET mime=NULL WHERE id=?", (row["id"],))
                    continue
                original = DownloadedImage(row["mime"], path.read_bytes())
            except OSError:
                continue
            digest = repo.retain_image(original)
            imported.add(digest)
            migrated.append((path, digest))
            created_at = db.execute("SELECT created_at FROM short_term_records WHERE id=?",
                                    (row["message_id"],)).fetchone()[0]
            db.execute("UPDATE chat_images SET digest=? WHERE id=?", (digest, row["id"]))
            record_image_use(db, digest, created_at, row["kind"], row["description"], row["last_attempt"], row["reaction"])
        with repo.image_connection() as images:
            images.executemany("""UPDATE images SET kind=coalesce(kind,?),description=coalesce(description,?),
                reaction=coalesce(reaction,?) WHERE digest=?""",
                db.execute("""SELECT a.kind,a.description,a.reaction,a.digest FROM image_analysis a
                    WHERE a.kind IS NOT NULL AND NOT EXISTS(SELECT 1 FROM native_sticker_analysis s WHERE s.digest=a.digest)
                    UNION ALL SELECT i.kind,i.description,i.reaction,i.digest FROM chat_images i
                    WHERE i.digest IS NOT NULL AND i.kind IS NOT NULL AND
                    (i.native_sticker=1 OR NOT EXISTS(SELECT 1 FROM native_sticker_analysis s WHERE s.digest=i.digest))"""))
    for old_path, digest in migrated:
        try:
            if old_path.read_bytes() == repo.image_file_path(digest).read_bytes():
                old_path.unlink()
        except OSError:
            continue


def record_image_use(db, digest, used_at, kind=None, description=None, last_attempt=None, reaction=None):
    db.execute("""INSERT INTO image_analysis(digest,kind,description,last_used_at,last_attempt,reaction)
        VALUES (?,?,?,?,?,?) ON CONFLICT(digest) DO UPDATE SET
        kind=CASE WHEN image_analysis.description IS NULL THEN coalesce(excluded.kind,image_analysis.kind) ELSE image_analysis.kind END,
        description=coalesce(image_analysis.description,excluded.description),
        reaction=coalesce(image_analysis.reaction,excluded.reaction),
        last_used_at=CASE WHEN julianday(excluded.last_used_at)>julianday(image_analysis.last_used_at)
                          THEN excluded.last_used_at ELSE image_analysis.last_used_at END,
        last_attempt=coalesce(image_analysis.last_attempt,excluded.last_attempt)""",
        (digest, kind, description, used_at, last_attempt, reaction))


def image_metadata(row):
    kind, description = row["kind"], row["description"]
    metadata = {"image_id": row["id"], "kind": kind, "available": bool(row["mime"])}
    if row["source_label"]:metadata["source_label"]=row["source_label"]
    if kind == "sticker":
        metadata["reaction"] = row["reaction"] or ("含义不明确" if row["native_sticker"] else None)
    if kind != "sticker" or description:
        metadata["description"] = description
    return metadata


def photo_message_text(content, images):
    if content == '[图片：暂未取得标准图]' and any(image.get('available') for image in images):
        return '[图片附件]'
    return content


class ConversationImages:
    def image_database_path(self):
        return self.path.with_name(self.path.stem + "-images.db")

    def image_connection(self):
        return sqlite3.connect(self.image_database_path(), timeout=15)

    def image_file_path(self, digest):
        return self.path.parent / "images" / digest

    def write_image_file(self, digest, content):
        path = self.image_file_path(digest)
        if not path.is_file():
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary = path.with_suffix(".tmp")
            temporary.write_bytes(content)
            temporary.replace(path)

    def retain_image(self, image, description=None, kind=None):
        digest = sha256(image.content).hexdigest()
        with self.image_connection() as db:
            db.execute("BEGIN IMMEDIATE")
            self.write_image_file(digest, image.content)
            db.execute("""INSERT INTO images(digest,mime,kind,description) VALUES (?,?,?,?)
                ON CONFLICT(digest) DO UPDATE SET kind=coalesce(images.kind,excluded.kind),
                    description=coalesce(images.description,excluded.description)""", (digest, image.mime, kind, description))
        return digest

    def read_image(self, digest):
        if digest:
            with self.image_connection() as db:
                row = db.execute("SELECT mime FROM images WHERE digest=?", (digest,)).fetchone()
            if row:
                try:
                    return DownloadedImage(row[0], self.image_file_path(digest).read_bytes())
                except FileNotFoundError:
                    pass
        return None

    def memory_images(self, now, source, limit, offset):
        condition = {
            "all": "chat.count>0 OR diary.count>0 OR i.kind='sticker'",
            "picture": "i.kind IS NOT 'sticker' AND (chat.count>0 OR diary.count>0)",
            "chat": "chat.count>0",
            "diary": "diary.count>0",
            "sticker": "i.kind='sticker'",
        }[source]
        selection = f"""WITH chat AS (
            SELECT i.digest,count(DISTINCT i.message_id) AS count,max(julianday(m.created_at)) AS latest
            {IMAGE_ROWS} WHERE {ACTIVE} AND m.long_checkpoint IS NULL AND i.digest IS NOT NULL GROUP BY i.digest
          ), diary AS (
            SELECT image_digest,count(*) AS count,max(day) AS latest FROM daily_diaries
            WHERE image_digest IS NOT NULL GROUP BY image_digest
          )
          SELECT i.digest,i.kind,i.description,i.reaction,coalesce(chat.count,0) AS chat_refs,
                 coalesce(diary.count,0) AS diary_refs,diary.latest AS diary_day,
                 strftime('%Y-%m-%dT%H:%M:%SZ',chat.latest) AS latest_chat
          FROM archive.images i LEFT JOIN chat ON chat.digest=i.digest
          LEFT JOIN diary ON diary.image_digest=i.digest WHERE {condition}"""
        with self._connect() as db:
            db.execute("ATTACH DATABASE ? AS archive", (str(self.image_database_path()),))
            db.execute("BEGIN")
            args = (now.isoformat(),)
            total = db.execute(f"SELECT count(*) FROM ({selection})", args).fetchone()[0]
            rows = db.execute(selection + """ ORDER BY
                max(coalesce(chat.latest,0),coalesce(julianday(diary.latest),0)) DESC,i.digest LIMIT ? OFFSET ?""",
                (*args, limit, offset)).fetchall()
        return {"total": total, "items": [dict(row) for row in rows], "reaction_options": STICKER_REACTIONS}

    def _apply_manual_sticker(self, db, digest, now, description, reaction):
        db.execute("""UPDATE archive.images SET kind='sticker',description=?,reaction=?,manual_sticker=1
            WHERE digest=?""", (description, reaction, digest))
        record_image_use(db, digest, now.isoformat())
        db.execute("UPDATE image_analysis SET kind='sticker',description=?,reaction=? WHERE digest=?",
                   (description or "", reaction, digest))
        db.execute("""INSERT INTO native_sticker_analysis(digest,description,reaction) VALUES (?,?,?)
            ON CONFLICT(digest) DO UPDATE SET description=excluded.description,reaction=excluded.reaction""",
            (digest, description or "", reaction))
        db.execute("UPDATE chat_images SET kind='sticker',description=?,reaction=? WHERE digest=?",
                   (description or "", reaction, digest))

    def update_image_metadata(self, digest, now, *, description=None, reaction=None, kind=None):
        with self._lock, self._connect() as db:
            db.execute("ATTACH DATABASE ? AS archive", (str(self.image_database_path()),))
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM archive.images WHERE digest=?", (digest,)).fetchone()
            if row is None:
                return None
            if kind is not None and kind != "sticker":
                raise ValueError("只能将图片转为表情包")
            if reaction is not None and ((kind or row["kind"]) != "sticker" or reaction not in STICKER_REACTIONS):
                raise ValueError("请为表情包选择有效的情绪判断")
            description = row["description"] if description is None else description
            reaction = row["reaction"] if reaction is None else reaction
            if kind == "sticker" or row["manual_sticker"]:
                reaction = reaction or "含义不明确"
                self._apply_manual_sticker(db, digest, now, description, reaction)
                return {"kind": "sticker", "description": description, "reaction": reaction}
            if (description, reaction) == (row["description"], row["reaction"]):
                return {"description": description, "reaction": reaction}
            db.execute("UPDATE archive.images SET description=?,reaction=? WHERE digest=?", (description, reaction, digest))
            native = db.execute("SELECT 1 FROM native_sticker_analysis WHERE digest=?", (digest,)).fetchone() is not None
            if native:
                db.execute("UPDATE native_sticker_analysis SET description=?,reaction=? WHERE digest=?", (description, reaction, digest))
            else:
                record_image_use(db, digest, now.isoformat(), row["kind"], description, reaction=reaction)
                db.execute("UPDATE image_analysis SET description=?,reaction=? WHERE digest=?", (description, reaction, digest))
            db.execute("UPDATE chat_images SET description=?,reaction=? WHERE digest=? AND native_sticker=?",
                       (description, reaction, digest, native))
        return {"description": description, "reaction": reaction}

    def register_images(self, sources):
        jobs = []
        with self._lock, self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            for mid, attachments in sources.items():
                db.executemany("INSERT OR IGNORE INTO chat_images(message_id,position) VALUES (?,?)",
                               ((mid, position) for position in range(len(attachments))))
                for position,attachment in enumerate(attachments):
                    db.execute("""UPDATE chat_images SET source_label=?,native_sticker=max(native_sticker,?),
                        kind=CASE WHEN ? THEN 'sticker' ELSE kind END,
                        description=CASE WHEN ? AND native_sticker=0 THEN NULL ELSE description END,
                        reaction=CASE WHEN ? AND native_sticker=0 THEN NULL ELSE reaction END
                        WHERE message_id=? AND position=?""",
                        (attachment.source_label, attachment.native_sticker, attachment.native_sticker,
                         attachment.native_sticker, attachment.native_sticker, mid, position))
                for row in db.execute("""SELECT i.id,i.position FROM chat_images i JOIN short_term_records m ON m.id=i.message_id
                    WHERE i.message_id=? AND i.mime IS NULL AND m.long_checkpoint IS NULL""", (mid,)):
                    if row["position"] < len(attachments):
                        jobs.append((row["id"], attachments[row["position"]]))
        return jobs

    def _image_path(self, image_id, message_id):
        source = sha256(message_id.encode()).hexdigest()
        return self.path.parent / "qq-images" / f"{image_id}-{source}.bin"

    def store_image(self, image_id, image, now):
        with self._lock, self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(f"""SELECT i.mime,i.message_id,i.digest,i.native_sticker {IMAGE_ROWS}
                WHERE i.id=? AND {ACTIVE} AND m.long_checkpoint IS NULL""",
                             (image_id, now.isoformat())).fetchone()
            if not row:
                return None
            if row["mime"]:
                return row["digest"]
            digest = self.retain_image(image)
            with self.image_connection() as images:
                mime, manual, description, reaction = images.execute(
                    "SELECT mime,manual_sticker,description,reaction FROM images WHERE digest=?", (digest,)).fetchone()
            if manual:
                db.execute("""UPDATE chat_images SET mime=?,digest=?,kind='sticker',description=?,reaction=?
                    WHERE id=?""", (mime, digest, description or "", reaction, image_id))
                return digest
            if row["native_sticker"]:
                db.execute("INSERT OR IGNORE INTO native_sticker_analysis(digest) VALUES (?)", (digest,))
                cached = db.execute("SELECT description,reaction FROM native_sticker_analysis WHERE digest=?", (digest,)).fetchone()
                with self.image_connection() as images:
                    images.execute("UPDATE images SET kind='sticker',description=?,reaction=? WHERE digest=?",
                                   (cached["description"], cached["reaction"], digest))
                db.execute("UPDATE chat_images SET mime=?,digest=?,kind='sticker',description=?,reaction=? WHERE id=?",
                           (image.mime, digest, cached["description"], cached["reaction"], image_id))
                return digest
            record_image_use(db, digest, now.isoformat())
            archived = None
            if not db.execute("SELECT 1 FROM native_sticker_analysis WHERE digest=?", (digest,)).fetchone():
                with self.image_connection() as images:
                    archived = images.execute("""SELECT kind,description,reaction FROM images
                        WHERE digest=? AND description IS NOT NULL""", (digest,)).fetchone()
            if archived:
                record_image_use(db, digest, now.isoformat(), *archived)
            cached = db.execute("SELECT kind,description,reaction FROM image_analysis WHERE digest=?", (digest,)).fetchone()
            db.execute("UPDATE chat_images SET mime=?,digest=?,kind=?,description=?,reaction=? WHERE id=?",
                       (image.mime, digest, cached["kind"], cached["description"], cached["reaction"], image_id))
            return digest

    def claim_image_caption(self, image_id, now, retry_before):
        with self._lock, self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(f"""SELECT i.mime,i.message_id,i.digest,i.native_sticker {IMAGE_ROWS} WHERE i.id=? AND {ACTIVE}
                AND i.mime IS NOT NULL AND i.description IS NULL AND i.digest IS NOT NULL""",
                (image_id, now.isoformat())).fetchone()
            if not row:
                return None
            digest = row["digest"]
            native = row["native_sticker"]
            table = "native_sticker_analysis" if native else "image_analysis"
            kind_field = "'sticker' AS kind" if native else "kind"
            cached = db.execute(f"""SELECT {kind_field},description,reaction,
                last_attempt IS NOT NULL AND julianday(last_attempt)>julianday(?) AS waiting
                FROM {table} WHERE digest=?""", (retry_before.isoformat(), digest)).fetchone()
            if cached and cached["description"] is not None:
                db.execute("""UPDATE chat_images SET kind=?,description=?,reaction=?
                    WHERE digest=? AND native_sticker=? AND description IS NULL""",
                           (cached["kind"], cached["description"], cached["reaction"], digest, native))
                return None
            if cached and cached["waiting"]:
                return None
            image = self.read_image(digest)
            if image is None:
                db.execute("UPDATE chat_images SET mime=NULL WHERE id=?", (image_id,))
                return None
            if native:
                db.execute("""INSERT INTO native_sticker_analysis(digest,last_attempt) VALUES (?,?)
                    ON CONFLICT(digest) DO UPDATE SET last_attempt=excluded.last_attempt""", (digest, now.isoformat()))
            else:
                db.execute("""INSERT INTO image_analysis(digest,last_used_at,last_attempt) VALUES (?,?,?)
                    ON CONFLICT(digest) DO UPDATE SET last_attempt=excluded.last_attempt""",
                    (digest, now.isoformat(), now.isoformat()))
            return image

    def complete_native_sticker_caption(self, digest, description, reaction):
        with self._lock, self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""UPDATE native_sticker_analysis SET description=?,reaction=?
                WHERE digest=? AND description IS NULL""", (description, reaction, digest))
            cached = db.execute("SELECT description,reaction FROM native_sticker_analysis WHERE digest=?", (digest,)).fetchone()
            if cached:
                with self.image_connection() as images:
                    images.execute("UPDATE images SET kind='sticker',description=?,reaction=? WHERE digest=?",
                                   (cached["description"], cached["reaction"], digest))
                db.execute("""UPDATE chat_images SET kind='sticker',description=?,reaction=?
                    WHERE digest=? AND native_sticker=1 AND description IS NULL""",
                    (cached["description"], cached["reaction"], digest))

    def complete_image_caption(self, digest, kind, description, reaction=None):
        with self._lock, self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""UPDATE image_analysis SET
                kind=CASE WHEN kind='sticker' AND reaction IS NOT NULL THEN kind ELSE ? END,
                description=?,reaction=coalesce(reaction,?)
                WHERE digest=? AND description IS NULL""", (kind, description, reaction, digest))
            cached = db.execute("SELECT kind,description,reaction FROM image_analysis WHERE digest=?", (digest,)).fetchone()
            if cached:
                if not db.execute("SELECT 1 FROM native_sticker_analysis WHERE digest=?", (digest,)).fetchone():
                    with self.image_connection() as images:
                        images.execute("UPDATE images SET kind=?,description=?,reaction=? WHERE digest=?",
                                       (cached["kind"],cached["description"],cached["reaction"],digest))
                db.execute("""UPDATE chat_images SET kind=?,description=?,reaction=?
                    WHERE digest=? AND native_sticker=0 AND description IS NULL""",
                           (cached["kind"], cached["description"], cached["reaction"], digest))

    def pending_image_captions(self, now, retry_before):
        with self._connect() as db:
            rows = db.execute(f"""SELECT min(i.id) AS id,i.digest {IMAGE_ROWS}
                LEFT JOIN image_analysis a ON a.digest=i.digest AND i.native_sticker=0
                LEFT JOIN native_sticker_analysis s ON s.digest=i.digest AND i.native_sticker=1 WHERE {ACTIVE}
                AND i.mime IS NOT NULL AND i.description IS NULL AND i.digest IS NOT NULL
                AND (coalesce(s.description,a.description) IS NOT NULL OR coalesce(s.last_attempt,a.last_attempt) IS NULL
                     OR julianday(coalesce(s.last_attempt,a.last_attempt))<=julianday(?))
                GROUP BY i.digest,i.native_sticker ORDER BY coalesce(s.last_attempt,a.last_attempt) IS NOT NULL,
                    julianday(coalesce(s.last_attempt,a.last_attempt)),id LIMIT 32""",
                (now.isoformat(), retry_before.isoformat()))
            return [(row["id"], row["digest"]) for row in rows]

    def prune_image_analysis(self, end, db):
        return db.execute("DELETE FROM image_analysis WHERE julianday(last_used_at)<=julianday(?)",
                          ((end - ANALYSIS_RETENTION).isoformat(),)).rowcount

    def images_for_history(self, session_id, message_ids, now):
        if not message_ids:
            return {}
        args = [session_id, now.isoformat(), *message_ids]
        placeholders = ",".join("?" for _ in message_ids)
        result = {}
        with self._connect() as db:
            for row in db.execute(f"""SELECT i.* {IMAGE_ROWS} WHERE m.session_id=? AND {ACTIVE}
                    AND i.message_id IN ({placeholders}) ORDER BY i.message_id,i.position""", args):
                metadata = image_metadata(row)
                if not (metadata.get("reaction") or metadata.get("description")):
                    metadata["recognition_notice"] = "暂不支持图像识别"
                result.setdefault(row["message_id"], []).append(metadata)
        return result

    def find_chat_images(self, session_id, query, now):
        with self._connect() as db:
            rows = db.execute(f"""SELECT i.*,m.created_at {IMAGE_ROWS} WHERE m.session_id=? AND {ACTIVE}
                AND (instr(lower(coalesce(i.description,'')),lower(?))>0
                    OR instr(lower(coalesce(i.reaction,'')),lower(?))>0 OR instr(lower(m.content),lower(?))>0)
                ORDER BY i.id DESC LIMIT 12""", (session_id, now.isoformat(), query, query, query))
            return [{**image_metadata(row), "time": row["created_at"]} for row in rows]

    def open_chat_image(self, session_id, image_id, now):
        with self._lock, self._connect() as db:
            row = db.execute(f"""SELECT i.*,m.subject_id,m.created_at {IMAGE_ROWS}
                WHERE m.session_id=? AND i.id=? AND {ACTIVE} AND i.mime IS NOT NULL""",
                (session_id, image_id, now.isoformat())).fetchone()
            if row:
                original = self.read_image(row["digest"])
                if original:
                    return dict(row), original
        return None

    def prune_chat_images(self, now):
        with self._lock, self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            rows = db.execute(f"SELECT i.id,i.message_id {IMAGE_ROWS} WHERE NOT ({ACTIVE})", (now.isoformat(),)).fetchall()
            self.release_checkpointed_images(db)
            db.executemany("DELETE FROM chat_images WHERE id=?", ((row["id"],) for row in rows))
            for row in rows:
                path = self._image_path(row["id"], row["message_id"])
                path.unlink(missing_ok=True)
                path.with_suffix(".tmp").unlink(missing_ok=True)
        # Sweep only after chat reference removals are committed. Hold the main
        # write reservation so a new diary or message cannot add a reference mid-sweep.
        with self._lock, self._connect() as db, self.image_connection() as images:
            db.execute("BEGIN IMMEDIATE")
            referenced = {row[0] for row in db.execute("""SELECT digest FROM chat_images WHERE mime IS NOT NULL
                UNION SELECT image_digest FROM daily_diaries WHERE image_digest IS NOT NULL""")}
            unused = [(row[0],) for row in images.execute("SELECT digest FROM images WHERE kind IS NOT 'sticker'")
                      if row[0] not in referenced]
            for digest, in unused:
                self.image_file_path(digest).unlink(missing_ok=True)
            images.executemany("DELETE FROM images WHERE digest=?", unused)

    def release_checkpointed_images(self, db):
        db.execute("""UPDATE chat_images SET mime=NULL,digest=NULL WHERE digest IS NOT NULL AND message_id IN
            (SELECT id FROM short_term_records WHERE long_checkpoint IS NOT NULL)""")
