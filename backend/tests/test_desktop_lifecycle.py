"""期限、更新、キャンセル等、通常の成功操作だけでは検出できない境界を検証。"""
import asyncio
import json
from datetime import datetime, timedelta, timezone
import sqlite3

import httpx
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.main import create_app
from app.search import SearchService, ProviderError
from desktop.database import Database, SCHEMA_VERSION, utc_now
from desktop.recommendations import QuotaTracker, PURPOSE
from test_desktop_foundation import ORIGIN, Vault, runtime_at, sign_in, event
from test_desktop_features import sample, upstream_log


def test_expired_library_refresh_uses_video_ids_without_youtube_search(tmp_path):
    requests, transport = upstream_log()
    runtime = runtime_at(tmp_path, Vault("test-valid-key"))
    videos = [sample(1), sample(2), sample(9, platform="niconico")]
    runtime.library.store(videos)
    for video in videos:
        runtime.library.set(video.id, saved=True)
    with runtime.database.connect(write=True) as connection:
        connection.execute("UPDATE video_metadata SET expires_at='2000-01-01T00:00:00+00:00'")
    with TestClient(create_app(desktop_runtime=runtime, search_transport=transport), base_url=ORIGIN) as client:
        sign_in(client, runtime)
        data = client.get("/api/library?kind=saved").json()
        assert data["unavailable_metadata"] == []
        assert all(video["saved"] for video in data["items"])
        count = len(requests)
        client.get("/api/library?kind=saved").raise_for_status()
        assert len(requests) == count
    youtube = [request for request in requests if request.url.host == "www.googleapis.com"]
    assert not any(request.url.path.endswith("/search") for request in youtube)
    assert len([request for request in youtube if request.url.path.endswith("/videos")]) == 1
    nico = next(request for request in requests if request.url.host == "snapshot.search.nicovideo.jp")
    assert nico.url.params["filters[contentId][0]"] == "sm9"


def test_copying_metadata_does_not_extend_its_expiry(tmp_path):
    runtime = runtime_at(tmp_path)
    fetched = datetime.now(timezone.utc) - timedelta(days=29)
    video = sample().model_copy(update={"metadata_fetched_at": fetched})
    runtime.library.store([video])
    runtime.library.store([video])
    runtime.history.add_open(runtime.profile_id, event(video.id))
    with runtime.database.connect(write=True) as connection:
        expiry = connection.execute("SELECT metadata_expires_at FROM history_events").fetchone()[0]
        assert datetime.fromisoformat(expiry) == fetched + timedelta(days=30)
        connection.execute("UPDATE history_events SET metadata_expires_at='2000-01-01T00:00:00+00:00'")
    result = runtime.history.read(runtime.profile_id)
    assert len(result) == 1 and result[0]["title"] == "" and result[0]["author_id"] == ""


def test_schema_update_backups_previous_state_and_preserves_preferences(tmp_path):
    runtime = runtime_at(tmp_path)
    runtime.database.update_settings({"recommendations": True})
    # 実際の初期開発版と同じ列・版へ戻し、新版起動での移行を確認。
    with runtime.database.connect(write=True) as connection:
        connection.execute("ALTER TABLE history_events DROP COLUMN metadata_expires_at")
        connection.execute("ALTER TABLE local_profile DROP COLUMN home_reset_generation")
        connection.execute("DELETE FROM schema_migrations WHERE version>=2")
        connection.execute("INSERT OR IGNORE INTO schema_migrations VALUES (1,'2026-12-08T00:00:00+00:00')")
        for table in ("popular_pools", "popular_rotations", "provider_blocks"):
            connection.execute("DROP TABLE " + table)
        connection.execute("DELETE FROM settings WHERE name='youtube_search_daily_limit'")
        connection.execute("PRAGMA user_version=1")
    Database(runtime.paths.database).initialize()
    assert runtime.database.settings()["recommendations"]
    with sqlite3.connect(runtime.paths.database) as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
    with sqlite3.connect(runtime.paths.backup) as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 1


def test_schema_two_upgrade_preserves_records_and_separates_home_reset(tmp_path):
    runtime = runtime_at(tmp_path)
    runtime.database.update_settings({"record_open": False, "recommendations": True})
    runtime.history.add(runtime.profile_id, [event()])
    profile = runtime.profile_id
    generation = runtime.database.generation()
    with runtime.database.connect(write=True) as connection:
        connection.execute("ALTER TABLE local_profile DROP COLUMN home_reset_generation")
        connection.execute("DELETE FROM schema_migrations WHERE version>=3")
        connection.execute("DELETE FROM settings WHERE name='default_video_action'")
        connection.execute("INSERT OR IGNORE INTO schema_migrations VALUES (2,?)", (utc_now(),))
        for table in ("popular_pools", "popular_rotations", "provider_blocks"):
            connection.execute("DROP TABLE " + table)
        connection.execute("DELETE FROM settings WHERE name='youtube_search_daily_limit'")
        connection.execute("PRAGMA user_version=2")
    runtime.database.initialize()
    assert runtime.database.profile_id() == profile
    assert runtime.database.generation() == generation
    assert runtime.database.home_reset_generation() == 0
    assert runtime.database.settings()["record_open"] is False
    assert runtime.database.settings()["recommendations"] is True
    assert len(runtime.history.read(profile)) == 1
    with sqlite3.connect(runtime.paths.backup) as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 2
    connection.close()
    runtime.history.clear(profile)
    assert runtime.database.home_reset_generation() == 1
    runtime.database.initialize()
    assert runtime.database.home_reset_generation() == 1


def test_quota_resets_at_pacific_midnight_instead_of_japan_midnight(tmp_path):
    runtime = runtime_at(tmp_path)
    now = [datetime(2026, 12, 8, 7, 59, 59, tzinfo=timezone.utc)]
    quota = QuotaTracker(runtime.database, lambda: now[0])
    marker = PURPOSE.set("home")
    try:
        for _ in range(20):
            quota.reserve("youtube")
        with pytest.raises(ProviderError):
            quota.reserve("youtube")
        now[0] += timedelta(seconds=1)
        assert quota.used() == 0
        quota.reserve("youtube")
        assert quota.used() == 1
    finally:
        PURPOSE.reset(marker)


def test_preference_change_during_home_fetch_discards_old_result(tmp_path):
    runtime = runtime_at(tmp_path, Vault("test-valid-key"))
    _, transport = upstream_log()

    async def scenario():
        async with httpx.AsyncClient(transport=transport) as client:
            search = SearchService(client, runtime.youtube_key)
            runtime.connect_search(search)
            original = runtime.home.popular.pools.fetch
            started, resume = asyncio.Event(), asyncio.Event()

            async def delayed(*args, **kwargs):
                started.set()
                await resume.wait()
                return await original(*args, **kwargs)

            runtime.home.popular.pools.fetch = delayed
            task = asyncio.create_task(runtime.home.refresh(target="youtube"))
            await started.wait()
            runtime.database.update_settings({"recommendations": True})
            resume.set()
            with pytest.raises(HTTPException) as rejected:
                await task
            assert rejected.value.status_code == 409
            assert runtime.home.get("youtube")["batch_id"] is None

    asyncio.run(scenario())


def test_home_snapshot_cannot_extend_original_metadata_expiry(tmp_path):
    runtime = runtime_at(tmp_path, Vault("test-valid-key"))
    _, transport = upstream_log()
    with TestClient(create_app(desktop_runtime=runtime, search_transport=transport), base_url=ORIGIN) as client:
        headers = sign_in(client, runtime)
        original = client.post("/api/home/refresh", headers=headers, json={"target": "youtube"}).json()
        assert original["items"]
        with runtime.database.connect(write=True) as connection:
            raw = connection.execute("SELECT payload FROM recommendation_batches").fetchone()[0]
            payload = json.loads(raw)
            payload["videos"][0]["metadata_fetched_at"] = (datetime.now(timezone.utc) - timedelta(days=31)).isoformat()
            connection.execute("UPDATE recommendation_batches SET payload=?", (json.dumps(payload),))
        current = client.get("/api/home?target=youtube").json()
        assert current["items"] == [] and current["refresh_due"]
        expired = client.get("/api/home", params={"target": "youtube", "page": original["next_page"]})
        assert expired.status_code == 410
