"""Read voice notes already downloaded by WeChat."""
from contextlib import closing
from pathlib import Path
from messaging.protocol import MAX_VOICE_BYTES, SILK_HEADERS


class WeChatVoice:
    def __init__(self, reader):
        self.reader = reader

    def read_audio(self, target, row):
        server_id = int(row.get('wechat_server_id') or 0)
        if not server_id:
            return None
        self.reader._refresh_db_files()
        for database, _, _ in self.reader._db_files:
            if not Path(database).name.startswith('media_'):
                continue
            with closing(self.reader._open(database)) as db:
                found = db.execute('''SELECT v.voice_data FROM VoiceInfo v
                    JOIN Name2Id n ON n.rowid=v.chat_name_id
                    WHERE n.user_name=? AND v.svr_id=? AND length(v.voice_data) BETWEEN 10 AND ?
                    ORDER BY length(v.voice_data) DESC LIMIT 1''', (target, server_id, MAX_VOICE_BYTES)).fetchone()
                if found and found[0].startswith(SILK_HEADERS):
                    return found[0]
