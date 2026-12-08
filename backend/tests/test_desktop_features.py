"""ジャンル、独立した評価、ホームの候補再利用と利用数を検証する。"""
import asyncio
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.main import create_app
from app.models import Video
from app.search import SearchService, ProviderError
from desktop.recommendations import preference_profile, rank_candidates, PURPOSE
from test_desktop_foundation import ORIGIN, Vault, runtime_at, sign_in, event


def sample(number=1, title="音楽の演奏", platform="youtube"):
    key = str(number).zfill(11) if platform == "youtube" else "sm" + str(number)
    url = "https://www.youtube.com/watch?v=" + key if platform == "youtube" else "https://www.nicovideo.jp/watch/" + key
    return Video(id=platform + ":" + key, platform=platform, title=title,
                 thumbnail_url="https://example.org/image.jpg", video_url=url, author_id="author-" + str(number),
                 native_genre="10" if platform == "youtube" else "音楽・サウンド", common_genre="music")


def upstream_log():
    requests = []
    def respond(request):
        requests.append(request)
        path, params = request.url.path, request.url.params
        if path.endswith("videoCategories"):
            return httpx.Response(200, json={"items": [
                {"id": "10", "snippet": {"title": "Music"}}, {"id": "20", "snippet": {"title": "Gaming"}}]})
        if path.endswith("/search") and request.url.host == "www.googleapis.com":
            size = int(params["maxResults"])
            items = [{"id": {"kind": "youtube#video", "videoId": str(index).zfill(11)},
                      "snippet": {"title": f"音楽の演奏 {index}", "liveBroadcastContent": "none",
                                  "channelTitle": "投稿者", "channelId": "author-" + str(index)}} for index in range(1, size + 1)]
            return httpx.Response(200, json={"items": items, "nextPageToken": "next"} if not params.get("pageToken") else {"items": []})
        if path.endswith("/videos"):
            return httpx.Response(200, json={"items": [{"id": identifier,
                "snippet": {"title": "音楽の演奏", "liveBroadcastContent": "none", "categoryId": "10", "channelTitle": "投稿者", "channelId": "author-" + str(int(identifier)), "publishedAt": "2026-12-01T00:00:00Z"},
                "statistics": {"viewCount": "100"}, "contentDetails": {"duration": "PT5M"},
                "status": {"madeForKids": False, "embeddable": True}}
                for identifier in (params["id"].split(",") if "id" in params else [str(i).zfill(11) for i in range(1, 51)])]})
        if "snapshot.search.nicovideo.jp" == request.url.host:
            return httpx.Response(200, json={"meta": {"status": 200, "totalCount": 1}, "data": [{
                "contentId": "sm9", "title": "音楽", "genre": "音楽・サウンド", "userId": 1, "viewCounter": 10,
                "startTime": "2026-12-01T00:00:00Z"}]})
        if "getthumbinfo" in path:
            return httpx.Response(200, text='<nicovideo_thumb_response status="ok"><thumb><video_id>sm9</video_id><user_nickname>投稿者</user_nickname></thumb></nicovideo_thumb_response>')
        raise AssertionError(str(request.url))
    return requests, httpx.MockTransport(respond)


def test_library_independent_flags_idempotent_retry_and_revision(tmp_path):
    runtime = runtime_at(tmp_path)
    video = sample()
    runtime.library.store([video])
    first = runtime.library.set(video.id, liked=True)
    assert first == {"liked": True, "saved": False, "library_revision": 1}
    assert runtime.library.set(video.id, liked=True) == first
    second = runtime.library.set(video.id, saved=True, expected_revision=1)
    assert second["liked"] and second["saved"]
    with pytest.raises(HTTPException) as conflict:
        runtime.library.set(video.id, liked=False, expected_revision=1)
    assert conflict.value.status_code == 409
    third = runtime.library.set(video.id, liked=False, expected_revision=2)
    assert not third["liked"] and third["saved"]
    restarted = runtime_at(tmp_path)
    assert restarted.library.list("saved")["items"][0].saved
    assert restarted.library.list("liked")["items"] == []


def test_library_cursor_and_expired_metadata(tmp_path):
    runtime = runtime_at(tmp_path)
    videos = [sample(index) for index in range(1, 28)]
    runtime.library.store(videos)
    for video in videos:
        runtime.library.set(video.id, saved=True)
    first = runtime.library.list("saved")
    second = runtime.library.list("saved", first["next_page"])
    assert len(first["items"]) == 24 and len(second["items"]) == 3
    assert not ({v.id for v in first["items"]} & {v.id for v in second["items"]})
    with runtime.database.connect(write=True) as connection:
        connection.execute("UPDATE video_metadata SET expires_at='2000-01-01T00:00:00+00:00'")
    result = runtime.library.list("saved")
    assert len(result["unavailable_metadata"]) == 24
    assert all("確認できません" in video.title and video.saved for video in result["items"])


@pytest.mark.parametrize("signal", ["history", "liked", "saved"])
def test_each_signal_affects_preference_and_rank(signal):
    neutral = sample(1, "ゲーム攻略")
    chosen = sample(2, "音楽の演奏")
    events = [{**event(chosen.id), "title": chosen.title, "author_id": chosen.author_id}] if signal == "history" else []
    library = [(chosen, signal == "liked", signal == "saved")] if signal != "history" else []
    profile = preference_profile(events, library)
    ranked, reasons = rank_candidates([neutral, chosen], {neutral.id: 0, chosen.id: 1}, profile)
    assert ranked[0].id == chosen.id
    assert profile["seeds"] and chosen.id in reasons
    empty = preference_profile([], [])
    assert rank_candidates([neutral, chosen], {neutral.id: 0, chosen.id: 1}, empty)[0][0].id == neutral.id


def test_repeated_clicks_do_not_inflate_profile():
    clicked = {**event(), "source": "click", "title": "音楽"}
    now = datetime.now(timezone.utc)
    once = preference_profile([clicked], [], now=now)
    repeated = preference_profile([clicked] * 100, [], now=now)
    assert once["topics"] == repeated["topics"]
    assert once["count"] == repeated["count"] == 1


def test_home_popular_lazy_pages_and_cache(tmp_path):
    requests, transport = upstream_log()
    runtime = runtime_at(tmp_path, Vault("test-valid-key"))
    with TestClient(create_app(desktop_runtime=runtime, search_transport=transport), base_url=ORIGIN) as client:
        headers = sign_in(client, runtime)
        assert client.get("/api/home?target=youtube").json()["refresh_due"]
        assert requests == []
        data = client.post("/api/home/refresh", headers=headers, json={"target": "youtube"}).json()
        assert data["mode"] == "popular"
        assert len(data["items"]) == 12
        searches = [req for req in requests if req.url.path.endswith("/search")]
        assert searches == []
        chart = next(req for req in requests if req.url.path.endswith("/videos"))
        assert chart.url.params["chart"] == "mostPopular"
        assert chart.url.params["regionCode"] == "JP"
        assert "publishedAfter" not in chart.url.params
        more = client.get("/api/home", params={"target": "youtube", "page": data["next_page"]}).json()
        assert len(more["items"]) == 12
        assert not ({v["id"] for v in data["items"]} & {v["id"] for v in more["items"]})
        assert not [req for req in requests if req.url.path.endswith("/search")]
        cached = client.post("/api/home/refresh", headers=headers, json={"target": "youtube"}).json()
        assert cached["batch_id"] == data["batch_id"]
        manual = client.post("/api/home/refresh", headers=headers, json={"target": "youtube", "mode": "manual"}).json()
        assert manual["batch_id"] != data["batch_id"]
        assert not ({v["id"] for v in data["items"] + more["items"]} & {v["id"] for v in manual["items"]})
        assert runtime.quota.used() == 0


def test_home_signal_changes_reuse_candidates_and_preserve_viewed_pages(tmp_path):
    requests, transport = upstream_log()
    runtime = runtime_at(tmp_path, Vault("test-valid-key"))
    chosen = sample(30)
    runtime.library.store([chosen])
    runtime.library.set(chosen.id, saved=True)
    runtime.database.update_settings({"recommendations": True})
    with TestClient(create_app(desktop_runtime=runtime, search_transport=transport), base_url=ORIGIN) as client:
        headers = sign_in(client, runtime)
        first = client.post("/api/home/refresh", headers=headers, json={"target": "youtube"}).json()
        assert first["mode"] == "personalized"
        count = len(requests)
        runtime.library.set(chosen.id, liked=True, expected_revision=1)
        second = client.get("/api/home?target=youtube").json()
        assert second["generation"] != first["generation"]
        assert len(requests) == count
        assert client.get("/api/home", params={"target": "youtube", "page": first["next_page"]}).status_code == 200
        client.patch("/api/settings", headers=headers, json={"recommendations": False})
        assert client.get("/api/home?target=youtube").json()["mode"] == "popular"
        assert client.get("/api/home?target=youtube").json()["items"] == []


def test_genre_pagination_and_no_keyword_nico(tmp_path):
    requests, transport = upstream_log()
    runtime = runtime_at(tmp_path, Vault("test-valid-key"))
    with TestClient(create_app(desktop_runtime=runtime, search_transport=transport), base_url=ORIGIN) as client:
        sign_in(client, runtime)
        result = client.get("/api/search", params={"q": "音楽", "target": "youtube", "genre": "music"}).json()
        searches = [req for req in requests if req.url.path.endswith("/search")]
        assert searches[0].url.params["videoCategoryId"] == "10"
        assert all(video["common_genre"] == "music" for video in result["videos"])
        assert client.get("/api/search", params={"q": "音楽", "target": "youtube", "genre": "game", "cursor": result["next_cursor"]}).status_code == 410
    async def probe():
        async with httpx.AsyncClient(transport=transport) as client:
            service = SearchService(client, "")
            await service.search("", target="niconico", genre="music")
    asyncio.run(probe())
    nico = next(req for req in requests if req.url.host == "snapshot.search.nicovideo.jp")
    assert "targets" not in nico.url.params
    assert nico.url.params["filters[genre][0]"] == "音楽・サウンド"


def test_daily_home_budget_persists_and_does_not_block_normal_search(tmp_path):
    runtime = runtime_at(tmp_path)
    marker = PURPOSE.set("home")
    try:
        for _ in range(20):
            runtime.quota.reserve("youtube")
        with pytest.raises(ProviderError, match="取得上限"):
            runtime.quota.reserve("youtube")
    finally:
        PURPOSE.reset(marker)
    assert runtime_at(tmp_path).quota.used() == 20
    runtime.quota.reserve("youtube")
    runtime.quota.quota_exceeded()
    with pytest.raises(ProviderError, match="回復"):
        runtime.quota.reserve("youtube")
