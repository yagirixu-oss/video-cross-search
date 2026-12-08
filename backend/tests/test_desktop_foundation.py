"""配布版の保護・保存・旧版移行を、実キーを使わず確認する。"""
import hashlib
import sqlite3
from datetime import datetime, timezone

import httpx
import pytest
from fastapi.testclient import TestClient

from app.history import HistoryStore
from app.main import create_app
from desktop.credentials import CredentialError
from desktop.database import Database
from desktop.migration import inspect_legacy
from desktop.paths import AppPaths
from desktop.runtime import DesktopRuntime
from desktop.session import Sessions

ORIGIN = "http://127.0.0.1:8010"


class Vault:
    def __init__(self, value=""):
        self.value = value
        self.fail = False

    def get(self):
        return self.value

    def set(self, value):
        if self.fail:
            raise CredentialError("保存できません。")
        self.value = value

    def delete(self):
        if self.fail:
            raise CredentialError("削除できません。")
        self.value = ""


def runtime_at(path, vault=None):
    return DesktopRuntime(AppPaths.discover(path), ORIGIN, credentials=vault or Vault())


def sign_in(client, runtime):
    ticket = runtime.sessions.launch_ticket()
    result = client.post("/api/session", json={"token": ticket}, headers={"Origin": ORIGIN})
    assert result.status_code == 200
    return {"Origin": ORIGIN, "X-CSRF-Token": result.json()["csrf_token"]}


def event(video_id="youtube:aqz-KE-bpKQ", source="takeout"):
    return {"video_id": video_id, "platform": video_id.split(":")[0], "title": "本人の動画",
            "watched_at": datetime.now(timezone.utc).isoformat(), "source": source}


def test_launch_ticket_is_once_and_expires():
    clock = [10.0]
    sessions = Sessions(ORIGIN, "owner", clock=lambda: clock[0])
    ticket = sessions.launch_ticket()
    assert sessions.exchange(ticket)
    assert sessions.exchange(ticket) is None
    expired = sessions.launch_ticket()
    clock[0] = 131
    assert sessions.exchange(expired) is None


def test_host_origin_session_and_csrf_guards(tmp_path):
    runtime = runtime_at(tmp_path)
    with TestClient(create_app(desktop_runtime=runtime), base_url=ORIGIN) as client:
        assert client.get("/health").status_code == 200
        assert client.get("/api/settings").status_code == 401
        assert client.get("/health", headers={"Host": "evil.test:8010"}).status_code == 403
        assert client.get("/api/settings", headers={"Origin": "https://evil.test"}).status_code == 403
        headers = sign_in(client, runtime)
        assert client.get("/api/settings").status_code == 200
        assert client.patch("/api/settings", json={"record_open": False}).status_code == 403
        assert client.patch("/api/settings", headers=headers, json={"record_open": False}).status_code == 200
        opened = {"video_id": "youtube:aqz-KE-bpKQ", "title": "動画"}
        assert client.post("/api/history/open", headers=headers, json=opened).status_code == 409
        response = client.get("/api/settings")
        assert "no-store" in response.headers["cache-control"]
        assert "frame-ancestors 'none'" in response.headers["content-security-policy"]


def test_settings_persist_but_browser_session_does_not(tmp_path):
    first = runtime_at(tmp_path)
    first.database.update_settings({"recommendations": True, "onboarding_complete": True})
    first.history.add(first.profile_id, [event()])
    ticket = first.sessions.launch_ticket()
    second = runtime_at(tmp_path)
    assert second.profile_id == first.profile_id
    assert second.database.settings()["recommendations"] is True
    assert len(second.history.read(second.profile_id)) == 1
    assert second.sessions.exchange(ticket) is None


def test_key_validation_and_failed_save_preserve_old_key(tmp_path):
    vault = Vault("previous-key-value")
    runtime = runtime_at(tmp_path, vault)
    requests = []
    def upstream(request):
        requests.append(request)
        if request.headers.get("x-goog-api-key") == "invalid-key-value":
            return httpx.Response(403, json={"error": "invalid"})
        return httpx.Response(200, json={"items": [{"id": "10", "snippet": {"title": "Music"}}]})
    app = create_app(desktop_runtime=runtime, search_transport=httpx.MockTransport(upstream))
    with TestClient(app, base_url=ORIGIN) as client:
        headers = sign_in(client, runtime)
        for key in ["tiny", "invalid-key-value"]:
            response = client.put("/api/settings/youtube-key", headers=headers, json={"key": key})
            assert response.status_code == 422
            assert key not in response.text
            assert vault.value == "previous-key-value"
        vault.fail = True
        response = client.put("/api/settings/youtube-key", headers=headers, json={"key": "new-valid-key-value"})
        assert response.status_code == 503
        assert runtime.youtube_key == "previous-key-value"
        vault.fail = False
        assert client.put("/api/settings/youtube-key", headers=headers, json={"key": "new-valid-key-value"}).status_code == 200
        assert runtime.youtube_key == "new-valid-key-value"
        assert all("/videoCategories" in str(req.url) and "key=" not in str(req.url) for req in requests)
        assert "new-valid-key-value" not in client.get("/api/settings").text
        assert client.delete("/api/settings/youtube-key", headers=headers).status_code == 200
        assert not vault.value and not runtime.youtube_key


def test_history_deduplication_and_explicit_sources(tmp_path):
    runtime = runtime_at(tmp_path)
    first = event(source="click")
    assert runtime.history.add_open(runtime.profile_id, first)["added"] == 1
    assert runtime.history.add_open(runtime.profile_id, first)["duplicates"] == 1
    playback = event(source="player")
    playback["seconds"] = 10
    assert runtime.history.add(runtime.profile_id, [playback])["added"] == 1
    assert {row["source"] for row in runtime.history.read(runtime.profile_id)} == {"click", "player"}
    runtime.history.clear(runtime.profile_id)
    assert runtime.history.read(runtime.profile_id) == []


def test_future_schema_is_not_overwritten(tmp_path):
    path = tmp_path / "app.sqlite3"
    connection = sqlite3.connect(path)
    connection.execute("PRAGMA user_version=900")
    connection.close()
    with pytest.raises(RuntimeError, match="新しい版"):
        Database(path).initialize()
    with sqlite3.connect(path) as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 900


def test_migration_only_imports_matching_owner_and_keeps_original(tmp_path):
    old_path = tmp_path / "old.sqlite3"
    token = "a" * 64
    owner = hashlib.sha256(token.encode()).hexdigest()
    old = HistoryStore(old_path)
    old.add(owner, [event()])
    old.add("someone-else", [event("niconico:sm9")])
    before = old_path.read_bytes()
    runtime = runtime_at(tmp_path / "new")
    with TestClient(create_app(desktop_runtime=runtime), base_url=ORIGIN) as client:
        headers = sign_in(client, runtime)
        preview = client.post("/api/migration/legacy", content=before,
            headers={**headers, "Content-Type": "application/octet-stream", "X-Legacy-Token": token})
        assert preview.status_code == 200
        assert preview.json()["eligible"] == 1
        assert runtime.history.read(runtime.profile_id) == []
        commit = client.post("/api/migration/legacy", headers=headers, json={"ticket": preview.json()["ticket"]})
        assert commit.status_code == 200
        assert commit.json()["added"] == 1
        assert client.post("/api/migration/legacy", headers=headers, json={"ticket": preview.json()["ticket"]}).status_code == 409
    assert old_path.read_bytes() == before
    assert [row["video_id"] for row in runtime.history.read(runtime.profile_id)] == ["youtube:aqz-KE-bpKQ"]
    with pytest.raises(ValueError, match="一致する履歴"):
        inspect_legacy(old_path, "b" * 64)


def test_failed_schema_creation_rolls_back(tmp_path, monkeypatch):
    import desktop.database as module
    monkeypatch.setattr(module, "SCHEMA", module.SCHEMA[:2] + ("NOT VALID SQL",))
    path = tmp_path / "app.sqlite3"
    with pytest.raises(sqlite3.Error):
        Database(path).initialize()
    with sqlite3.connect(path) as connection:
        assert connection.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall() == []
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 0
