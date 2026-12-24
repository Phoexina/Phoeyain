from app.web.api import create_app
from app.core.config import Settings
from app.storage.repository import Repository


def test_clean_start_creates_local_profiles_without_external_accounts(tmp_path):
    settings = Settings(data_dir=tmp_path, v1_path="")
    for _ in range(2):
        repo = Repository(tmp_path / "phoeyain.db")
        create_app(settings, repo)
        assert repo.get_setting("bot_id") == "self"
        assert repo.get_setting("owner_id") == "local-owner"
        assert len(repo.users()) == 2
        assert [p["id"] for p in repo.notebook_people()] == ["local-owner"]
        with repo._connect() as db:
            assert db.execute("SELECT count(*) FROM identities").fetchone()[0] == 0
