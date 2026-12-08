"""枠の消費・停止・移行と、人気候補の入れ替えを実キーなしで確認する。"""
import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.search import ProviderError, SearchService, retry_seconds
from desktop.popular import PopularRotation
from desktop.quota import PURPOSE, QuotaTracker
from test_desktop_features import sample, upstream_log
from test_desktop_foundation import ORIGIN, Vault, runtime_at, sign_in, event


def test_last_reservation_is_atomic_and_persists(tmp_path):
    runtime = runtime_at(tmp_path)
    runtime.database.update_settings({"youtube_search_daily_limit": 1})
    def reserve(_):
        try:
            QuotaTracker(runtime.database).reserve("youtube")
            return "sent"
        except ProviderError as error:
            return error.code
    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(reserve, range(2))) == ["local_daily_limit", "sent"]
    restarted = runtime_at(tmp_path)
    status = restarted.quota.status(True)["youtube_search"]
    assert status["used"] == 1 and status["remaining_estimate"] == 0
    with pytest.raises(ProviderError):
        restarted.quota.reserve("youtube")
    assert restarted.quota.status(False)["youtube_search"]["remaining_estimate"] is None


@pytest.mark.parametrize("start,reset", [
    ("2026-03-08T08:00:00+00:00", "2026-03-09T07:00:00+00:00"),
    ("2026-11-01T07:00:00+00:00", "2026-11-02T08:00:00+00:00"),
    ("2026-12-08T07:59:59+00:00", "2026-12-08T08:00:00+00:00"),
])
def test_pacific_midnight_and_dst(tmp_path, start, reset):
    runtime = runtime_at(tmp_path)
    clock = [datetime.fromisoformat(start)]
    quota = QuotaTracker(runtime.database, now=lambda: clock[0])
    quota.reserve("youtube")
    quota.quota_exceeded()
    assert quota.reset_at() == reset
    assert quota.status(True)["youtube_search"]["status"] == "blocked"
    clock[0] = datetime.fromisoformat(reset)
    state = quota.status(True)["youtube_search"]
    assert state["used"] == 0 and state["status"] == "available"


def test_provider_limit_overrides_estimate_and_key_or_limit_changes(tmp_path):
    calls = []
    def respond(request):
        calls.append(request)
        return httpx.Response(403, json={"error": {"errors": [{"reason": "quotaExceeded"}]}})
    runtime = runtime_at(tmp_path, Vault("test-key-long"))
    with TestClient(create_app(desktop_runtime=runtime, search_transport=httpx.MockTransport(respond)), base_url=ORIGIN) as client:
        headers = sign_in(client, runtime)
        result = client.get("/api/search?q=game&target=youtube").json()
        assert result["sources"]["youtube"]["reason"] == "provider_daily_limit"
        usage = client.get("/api/usage").json()["youtube_search"]
        assert usage["remaining_estimate"] == 99 and usage["status"] == "blocked"
        client.patch("/api/settings", headers=headers, json={"youtube_search_daily_limit": 200})
        runtime.replace_key(client.app, "another-key-long")
        client.get("/api/search?q=other&target=youtube")
        assert len(calls) == 1
    restarted = runtime_at(tmp_path, Vault("another-key-long"))
    assert restarted.quota.status(True)["youtube_search"]["reason"] == "provider_daily_limit"


@pytest.mark.parametrize("provider,status,header,reason,minimum", [
    ("youtube", 429, "180", "rate_limited", 179),
    ("youtube", 429, "invalid", "rate_limited", 59),
    ("niconico", 503, "", "busy", 299),
])
def test_wait_survives_restart(tmp_path, provider, status, header, reason, minimum):
    runtime = runtime_at(tmp_path, Vault("test-key-long"))
    calls = []
    def respond(request):
        calls.append(request)
        return httpx.Response(status, headers={"Retry-After": header})
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            search = SearchService(client, runtime.youtube_key)
            runtime.connect_search(search)
            return await search._run(provider, "test", "" if provider == "youtube" else 0, True)
    _, source, _ = asyncio.run(run())
    assert source.reason == reason
    assert (datetime.fromisoformat(source.retry_at) - datetime.now(timezone.utc)).total_seconds() >= minimum
    restarted = runtime_at(tmp_path, Vault("test-key-long"))
    with pytest.raises(ProviderError) as error:
        restarted.quota.reserve(provider)
    assert error.value.reason == reason and len(calls) == 1


def test_retry_after_http_date():
    now = datetime(2026, 12, 8, 10, tzinfo=timezone.utc)
    assert retry_seconds("Tue, 08 Dec 2026 10:03:00 GMT", now) == 180
    for value in ("", "-1", "not-a-date", "0", "3"):
        assert retry_seconds(value, now) == 60


def test_usage_auth_settings_and_budget_do_not_reset_home(tmp_path):
    runtime = runtime_at(tmp_path)
    with TestClient(create_app(desktop_runtime=runtime), base_url=ORIGIN) as client:
        assert client.get("/api/usage").status_code == 401
        headers = sign_in(client, runtime)
        assert client.get("/api/usage").json()["youtube_search"]["status"] == "unconfigured"
        before = runtime.database.generation(), runtime.database.home_reset_generation()
        for value in (0, -1, 1.5, True, "100", None, 1000001):
            assert client.patch("/api/settings", headers=headers, json={"youtube_search_daily_limit": value}).status_code == 422
        assert client.patch("/api/settings", json={"youtube_search_daily_limit": 1}).status_code == 403
        assert client.patch("/api/settings", headers=headers, json={"youtube_search_daily_limit": 1}).status_code == 200
        assert before == (runtime.database.generation(), runtime.database.home_reset_generation())


def test_buffered_continuation_and_other_provider_work_after_limit(tmp_path):
    calls, transport = upstream_log()
    runtime = runtime_at(tmp_path, Vault("test-key-long"))
    runtime.database.update_settings({"youtube_search_daily_limit": 1})
    with TestClient(create_app(desktop_runtime=runtime, search_transport=transport), base_url=ORIGIN) as client:
        sign_in(client, runtime)
        params = {"q": "game", "target": "youtube", "youtube_format": "regular"}
        first = client.get("/api/search", params=params).json()
        assert len(first["videos"]) == 12
        assert first["sources"]["youtube"]["buffered_count"] == 38
        second = client.get("/api/search", params={**params, "cursor": first["next_cursor"]}).json()
        assert len(second["videos"]) == 12
        repeated = client.get("/api/search", params={**params, "cursor": first["next_cursor"]}).json()
        assert repeated == second
        blocked = client.get("/api/search?q=other&target=all").json()
        assert blocked["target"] == "all" and blocked["sources"]["youtube"]["code"] == "local_daily_limit"
        assert blocked["sources"]["niconico"]["status"] == "ok"
        assert blocked["retry_cursor"] and blocked["next_cursor"]
        assert len([call for call in calls if call.url.path == "/youtube/v3/search"]) == 1
        assert client.get("/api/usage").json()["youtube_search"]["used"] == 1


def test_cache_and_recommendation_budget_are_counted_per_send(tmp_path):
    calls, transport = upstream_log()
    runtime = runtime_at(tmp_path, Vault("test-key-long"))
    async def run():
        async with httpx.AsyncClient(transport=transport) as client:
            search = SearchService(client, runtime.youtube_key)
            runtime.connect_search(search)
            await search._run("youtube", "game", "", True)
            await search._run("youtube", "game", "", True)
            await search._run("youtube", "unused", "", False)
            marker = PURPOSE.set("home")
            try:
                for _ in range(20):
                    runtime.quota.reserve("youtube")
                with pytest.raises(ProviderError) as error:
                    runtime.quota.reserve("youtube")
                assert error.value.code == "recommendation_budget_exhausted"
            finally:
                PURPOSE.reset(marker)
    asyncio.run(run())
    status = runtime.quota.status(True)["youtube_search"]
    assert status["used"] == 21 and status["home_used"] == 20
    assert len([call for call in calls if call.url.path.endswith("/search")]) == 1


@pytest.mark.parametrize("genre,category", [("all", "0"), ("music", "10"), ("game", "20")])
def test_japan_chart_and_local_rotation_do_not_consume_search(tmp_path, genre, category):
    calls, transport = upstream_log()
    runtime = runtime_at(tmp_path, Vault("test-key-long"))
    with TestClient(create_app(desktop_runtime=runtime, search_transport=transport), base_url=ORIGIN) as client:
        headers = sign_in(client, runtime)
        body = {"target": "youtube", "genre": genre, "feed": "popular", "mode": "manual"}
        first = client.post("/api/home/refresh", headers=headers, json=body).json()
        chart = next(call for call in calls if call.url.path.endswith("/videos"))
        assert dict(chart.url.params) == {"part": "snippet,statistics,contentDetails,status", "chart": "mostPopular", "regionCode": "JP", "maxResults": "50", "videoCategoryId": category}
        count = len(calls)
        seen = set()
        for page in [first] + [client.post("/api/home/refresh", headers=headers, json=body).json() for _ in range(3)]:
            ids = {value["id"] for value in page["items"]}
            assert len(ids) == 12 and not ids & seen
            seen |= ids
        assert len(seen) == 48 and len(calls) == count
        assert runtime.quota.status(True)["youtube_search"]["used"] == 0
        # 元タブは、新しい入れ替え後も元の一覧の続きを取得できる。
        continued = client.get("/api/home", params={"target": "youtube", "genre": genre, "page": first["next_page"]}).json()
        assert len(continued["items"]) == 12 and continued["batch_id"] == first["batch_id"]


@pytest.mark.parametrize("count", [0, 1, 6, 12, 13, 50, 100])
def test_rotation_small_pools_cycle_and_replayed_pages(tmp_path, count):
    runtime = runtime_at(tmp_path)
    rotation = PopularRotation(runtime.database)
    ids = [f'youtube:{index:011d}' for index in range(count)]
    seen = set()
    for attempt in range(10):
        with runtime.database.connect(write=True) as connection:
            order, revision = rotation.plan(connection, "test", ids)
        page = order[:12]
        assert len(set(order)) == len(order) == count
        assert len(page) == min(count, 12)
        unseen = set(ids) - seen
        assert unseen <= set(page) if len(unseen) < 12 else not (set(page) & seen)
        rotation.served("test", revision, page)
        with runtime.database.connect() as connection:
            before = connection.execute("SELECT payload FROM popular_rotations").fetchone()[0]
        rotation.served("test", revision, page)
        with runtime.database.connect() as connection:
            assert before == connection.execute("SELECT payload FROM popular_rotations").fetchone()[0]
        state = json.loads(before)
        seen = set(state["seen"])
        if len(seen) == count:
            seen = set()


def test_auto_pool_refresh_keeps_snapshot_and_get_does_not_rotate(tmp_path):
    calls, transport = upstream_log()
    runtime = runtime_at(tmp_path, Vault("test-key-long"))
    with TestClient(create_app(desktop_runtime=runtime, search_transport=transport), base_url=ORIGIN) as client:
        headers = sign_in(client, runtime)
        first = client.post("/api/home/refresh", headers=headers, json={"target": "youtube"}).json()
        second = client.get("/api/home", params={"target": "youtube", "page": first["next_page"]}).json()
        with runtime.database.connect(write=True) as connection:
            connection.execute("UPDATE popular_pools SET fetched_at=?", ((datetime.now(timezone.utc) - timedelta(hours=7)).isoformat(),))
            connection.execute("DELETE FROM api_usage WHERE purpose LIKE 'home_refresh:%'")
            rotation = connection.execute("SELECT payload FROM popular_rotations").fetchone()[0]
        refreshed = client.post("/api/home/refresh", headers=headers, json={"target": "youtube"}).json()
        assert refreshed["preserve_listing"] and refreshed["batch_id"] == first["batch_id"]
        for _ in range(3):
            assert client.get("/api/home?target=youtube").json()["items"] == first["items"]
        with runtime.database.connect() as connection:
            assert rotation == connection.execute("SELECT payload FROM popular_rotations").fetchone()[0]
        assert client.get("/api/home", params={"target": "youtube", "page": second["next_page"]}).status_code == 200


def test_migrate_four_preserves_counts_blocks_preferences_and_history(tmp_path):
    runtime = runtime_at(tmp_path)
    runtime.database.update_settings({"default_video_action": "external", "record_playback": True})
    runtime.history.add(runtime.profile_id, [event()])
    runtime.library.store([sample()])
    runtime.library.set(sample().id, liked=True, saved=True)
    runtime.quota.reserve("youtube")
    with runtime.database.connect(write=True) as connection:
        for table in ("popular_pools", "popular_rotations", "provider_blocks"):
            connection.execute("DROP TABLE " + table)
        connection.execute("DELETE FROM settings WHERE name='youtube_search_daily_limit'")
        connection.execute("DELETE FROM schema_migrations WHERE version=5")
        connection.execute("INSERT INTO api_usage VALUES (?,'youtube','blocked_search',0,?)", (runtime.quota.day(), runtime.quota.reset_at()))
        connection.execute("PRAGMA user_version=4")
    restarted = runtime_at(tmp_path)
    assert restarted.paths.backup.exists()
    assert restarted.database.settings()["default_video_action"] == "external"
    assert restarted.database.settings()["record_playback"]
    assert len(restarted.history.read(restarted.profile_id)) == 1
    assert restarted.library.list("saved")["items"][0].liked
    status = restarted.quota.status(True)["youtube_search"]
    assert status["used"] == 1 and status["reason"] == "provider_daily_limit"
    assert status["limit"] == 100


def test_video_quota_does_not_block_search(tmp_path):
    runtime = runtime_at(tmp_path, Vault("test-key-long"))
    transport = httpx.MockTransport(lambda request: httpx.Response(403, json={"error": {"errors": [{"reason": "quotaExceeded"}]}}))
    with TestClient(create_app(desktop_runtime=runtime, search_transport=transport), base_url=ORIGIN) as client:
        headers = sign_in(client, runtime)
        result = client.post("/api/home/refresh", headers=headers, json={"target": "youtube"}).json()
        assert result["sources"]["youtube"]["code"] == "video_quota_exceeded"
        status = client.get("/api/usage").json()["youtube_search"]
        assert status["status"] == "available" and status["used"] == 0
