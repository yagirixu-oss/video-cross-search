"""配布版のHTTP入口で2段ホーム、設定移行、プレーヤー用別名の境界を確認する。"""
import sqlite3

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from desktop.database import SCHEMA_VERSION
from test_desktop_features import sample, upstream_log
from test_desktop_foundation import ORIGIN, Vault, runtime_at, sign_in


def test_both_home_feeds_keep_independent_pages_after_history(tmp_path):
    calls, transport = upstream_log()
    runtime = runtime_at(tmp_path, Vault("test-valid-key"))
    runtime.database.update_settings({"recommendations": True})
    runtime.library.store([sample(1)])
    runtime.library.set(sample(1).id, saved=True)
    with TestClient(create_app(desktop_runtime=runtime, search_transport=transport), base_url=ORIGIN) as client:
        headers = sign_in(client, runtime)
        popular = client.post("/api/home/refresh", headers=headers, json={"feed": "popular", "target": "youtube"}).json()
        personal = client.post("/api/home/refresh", headers=headers, json={"feed": "personalized", "target": "youtube"}).json()
        assert popular["mode"] == "popular" and personal["mode"] == "personalized"
        assert len(popular["items"]) == len(personal["items"]) == 12
        assert popular["batch_id"] != personal["batch_id"]
        assert client.get("/api/home", params={"feed": "personalized", "target": "youtube", "page": popular["next_page"]}).status_code == 410
        count = len(calls)
        client.post("/api/history/open", headers=headers, json={"video_id": sample(25).id, "title": "新しいゲーム"})
        for feed, first in [("popular", popular), ("personalized", personal)]:
            second = client.get("/api/home", params={"feed": feed, "target": "youtube", "page": first["next_page"]}).json()
            assert len(second["items"]) == 12 and second["batch_id"] == first["batch_id"]
            assert not {v["id"] for v in first["items"]} & {v["id"] for v in second["items"]}
            cooldown = client.post("/api/home/refresh", headers=headers, json={"feed": feed, "target": "youtube", "mode": "manual"}).json()
            if feed == "personalized":
                assert cooldown["retry_after_seconds"] > 0
            else:
                assert cooldown["batch_id"] != first["batch_id"]
        assert len(calls) == count


@pytest.mark.parametrize("enabled,state", [(False, "disabled"), (True, "no_preferences")])
def test_empty_personal_feed_does_not_fetch_popular(tmp_path, enabled, state):
    calls, transport = upstream_log()
    runtime = runtime_at(tmp_path)
    runtime.database.update_settings({"recommendations": enabled})
    with TestClient(create_app(desktop_runtime=runtime, search_transport=transport), base_url=ORIGIN) as client:
        headers = sign_in(client, runtime)
        response = client.post("/api/home/refresh", headers=headers, json={"feed": "personalized"})
        assert response.json()["state"] == state and not response.json()["items"]
        assert not response.json()["refresh_due"] and not calls


def test_click_setting_migrates_and_never_invalidates_recording_or_home(tmp_path):
    runtime = runtime_at(tmp_path)
    with runtime.database.connect(write=True) as connection:
        connection.execute("DELETE FROM settings WHERE name='default_video_action'")
        connection.execute("DELETE FROM schema_migrations WHERE version>=4")
        for table in ("popular_pools", "popular_rotations", "provider_blocks"):
            connection.execute("DROP TABLE " + table)
        connection.execute("DELETE FROM settings WHERE name='youtube_search_daily_limit'")
        connection.execute("PRAGMA user_version=3")
    runtime.database.initialize()
    assert runtime.database.settings()["default_video_action"] == "internal"
    with sqlite3.connect(runtime.paths.backup) as backup:
        assert backup.execute("PRAGMA user_version").fetchone()[0] == 3
    backup.close()
    before = runtime.database.generation(), runtime.database.home_reset_generation(), runtime.recording_generation
    with TestClient(create_app(desktop_runtime=runtime), base_url=ORIGIN) as client:
        headers = sign_in(client, runtime)
        assert client.patch("/api/settings", headers=headers, json={"default_video_action": "external"}).status_code == 200
        assert before == (runtime.database.generation(), runtime.database.home_reset_generation(), runtime.recording_generation)
        for values in [{"default_video_action": True}, {"default_video_action": "invalid"}, {"record_open": "true"}]:
            assert client.patch("/api/settings", headers=headers, json=values).status_code == 422
    restarted = runtime_at(tmp_path)
    assert restarted.database.settings()["default_video_action"] == "external"
    with restarted.database.connect() as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION


def test_localhost_allows_only_player_assets_and_cannot_read_private_api(tmp_path):
    runtime = runtime_at(tmp_path)
    with TestClient(create_app(desktop_runtime=runtime), base_url=ORIGIN) as client:
        sign_in(client, runtime)
        alias = "localhost:" + runtime.sessions.host.rsplit(":", 1)[1]
        for name in ("html", "js", "css"):
            response = client.get("/ui/desktop/player-frame." + name, headers={"host": alias})
            assert response.status_code == 200
            assert "frame-ancestors " + ORIGIN in response.headers["content-security-policy"]
            assert "x-frame-options" not in response.headers
        for path in ("/", "/api/history", "/api/settings", "/api/session", "/ui/desktop/main.js"):
            assert client.get(path, headers={"host": alias}).status_code == 403
        assert client.post("/ui/desktop/player-frame.html", headers={"host": alias}).status_code == 403
        assert client.get("/ui/desktop/player-frame.html", headers={"host": "evil.example"}).status_code == 403
        assert client.get("/").headers["x-frame-options"] == "DENY"


def test_desktop_api_displays_twelve_and_freezes_search_conditions(tmp_path):
    calls, transport = upstream_log()
    runtime = runtime_at(tmp_path, Vault("test-valid-key"))
    with TestClient(create_app(desktop_runtime=runtime, search_transport=transport), base_url=ORIGIN) as client:
        sign_in(client, runtime)
        params = {"q": "音楽", "target": "youtube", "youtube_format": "regular"}
        first = client.get("/api/search", params=params).json()
        assert len(first["videos"]) == first["display_goal"] == 12
        assert [r.url.params["maxResults"] for r in calls if r.url.path.endswith("/search")] == ["50"]
        second = client.get("/api/search", params={**params, "cursor": first["next_cursor"]}).json()
        assert len(second["videos"]) == 12
        assert client.get("/api/search", params={**params, "sort": "views", "cursor": first["next_cursor"]}).status_code == 410
        assert not {v["id"] for v in first["videos"]} & {v["id"] for v in second["videos"]}
        assert len([r for r in calls if r.url.path.endswith("/search")]) == 1
