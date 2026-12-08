"""表示目標、取得上限、候補保持、再送、個人情報の無効化を検証する。"""
import asyncio
from types import SimpleNamespace

import pytest

from app.models import Video
from app.pagination import CursorError
from app.search import SourceStatus
from app.search_pages import SearchPageService
import app.search_pages as pages_module


def video(index, provider="youtube", kind="regular"):
    identifier = str(index).zfill(11) if provider == "youtube" else "sm" + str(index)
    return Video(id=provider + ":" + identifier, platform=provider, title="テスト動画" + str(index),
                 video_url=("https://www.youtube.com/watch?v=" if provider == "youtube" else
                            "https://www.nicovideo.jp/watch/") + identifier,
                 thumbnail_url="/static/" + provider + "-placeholder.svg",
                 youtube_format=kind if provider == "youtube" else None)


class Provider:
    def __init__(self, pages):
        self.pages = pages
        self.calls = []

    async def _run(self, provider, query, position, requested, selected, sort, after, before, size, genre):
        self.calls.append((provider, position, size, after, before))
        value = self.pages[provider, position]
        if callable(value):
            value = await value()
        items, following = value
        if items is None:
            return [], SourceStatus(status="error", code="upstream_error", has_more=True), position
        return items, SourceStatus(status="ok", count=len(items), has_more=following is not None), following


def service(pages, **kwargs):
    provider = Provider(pages)
    return SearchPageService(provider, SimpleNamespace(read=lambda owner: []), **kwargs), provider


async def search(engine, cursor=None, target="youtube", kind="regular", **kwargs):
    return await engine.run("owner", "格ゲー", cursor, target, "default", "month", kind,
                            personalized=False, **kwargs)


def test_one_match_is_filled_and_surplus_survives_replay():
    async def run():
        engine, provider = service({
            ("youtube", ""): ([video(i, kind="regular" if i == 0 else "shorts") for i in range(6)], "next"),
            ("youtube", "next"): ([video(i) for i in range(6, 56)], None)
        })
        first = await search(engine)
        assert len(first.videos) == 12
        assert [call[2] for call in provider.calls] == [50, 50]
        second = await search(engine, first.next_cursor)
        repeated = await search(engine, first.next_cursor)
        assert len(second.videos) == 12 and repeated == second
        assert len(provider.calls) == 2
        assert not set(v.id for v in first.videos) & set(v.id for v in second.videos)
        pages = [first, second]
        while pages[-1].next_cursor:
            pages.append(await search(engine, pages[-1].next_cursor))
        ids = [v.id for page in pages for v in page.videos]
        assert len(ids) == len(set(ids)) == 51
        assert len({(call[3], call[4]) for call in provider.calls}) == 1
    asyncio.run(run())


def test_three_empty_pages_leave_a_continuation():
    async def run():
        engine, provider = service({("youtube", position):
            ([video(index, kind="shorts")], str(index + 1)) for index, position in enumerate(["", "1", "2"])})
        engine.search.pages["youtube", "3"] = ([video(i) for i in range(100, 112)], None)
        first = await search(engine)
        assert not first.videos and first.next_cursor
        assert first.stop_reasons["youtube"] == "fetch_limit" and len(provider.calls) == 3
        more = await search(engine, first.next_cursor)
        assert len(more.videos) == 12 and not more.next_cursor
    asyncio.run(run())


@pytest.mark.parametrize("target", ["youtube", "niconico"])
def test_single_source_returns_twelve_without_calling_other(target):
    async def run():
        engine, provider = service({(target, "" if target == "youtube" else 0):
            ([video(i, target) for i in range(12)], None)})
        result = await search(engine, target=target, kind="all")
        assert len(result.videos) == 12 and len(provider.calls) == 1 and provider.calls[0][2] == 12
        assert result.sources["niconico" if target == "youtube" else "youtube"].selected is False
    asyncio.run(run())


def test_balanced_sources_fill_shortage_and_deduplicate():
    async def run():
        engine, provider = service({
            ("youtube", ""): ([video(i) for i in range(6)], "next"),
            ("youtube", "next"): ([video(i) for i in range(5, 17)], None),
            ("niconico", 0): ([video(1, "niconico")], None)
        })
        result = await search(engine, target="all", kind="all")
        assert len(result.videos) == len({v.id for v in result.videos}) == 12
        assert result.sources["youtube"].count == 11 and result.sources["niconico"].count == 1
        more = await search(engine, result.next_cursor, target="all", kind="all")
        assert len(more.videos) == 6 and len(provider.calls) == 3
    asyncio.run(run())


def test_retry_only_calls_failure_and_keeps_successful_buffer():
    async def run():
        engine, provider = service({("youtube", ""): (None, ""),
            ("niconico", 0): ([video(i, "niconico") for i in range(20)], None)})
        first = await search(engine, target="all", kind="all")
        assert len(first.videos) == 12 and first.partial and first.retry_cursor
        engine.search.pages["youtube", ""] = ([video(i) for i in range(12)], None)
        retry = await search(engine, first.retry_cursor, target="all", kind="all")
        assert len(retry.videos) == 12 and all(v.platform == "youtube" for v in retry.videos)
        assert not retry.sources["niconico"].requested
        more = await search(engine, retry.next_cursor, target="all", kind="all")
        assert len(more.videos) == 8 and all(v.platform == "niconico" for v in more.videos)
        assert [call[0] for call in provider.calls] == ["youtube", "niconico", "youtube"]
    asyncio.run(run())


def test_deadline_stops_inflight_fetch_without_advancing(monkeypatch):
    monkeypatch.setattr(pages_module, "OPERATION_SECONDS", 0.03)
    async def wait():
        await asyncio.sleep(1)
        return [video(1)], "next"
    async def run():
        engine, provider = service({("youtube", ""): wait})
        result = await search(engine)
        assert result.stop_reasons["youtube"] == "deadline" and result.retry_cursor
        assert len(provider.calls) == 1
        context = engine.pages[result.retry_cursor]["context"]
        assert context["positions"]["youtube"] == ""
    asyncio.run(run())


def test_deletion_during_fetch_cannot_restore_private_context():
    async def run():
        entered, resume = asyncio.Event(), asyncio.Event()
        async def wait():
            entered.set()
            await resume.wait()
            return [video(i) for i in range(12)], "next"
        engine, _ = service({("youtube", ""): wait})
        task = asyncio.create_task(search(engine))
        await entered.wait()
        engine.forget("owner")
        resume.set()
        with pytest.raises(CursorError):
            await task
        assert not engine.pages
    asyncio.run(run())


def test_expired_changed_owner_and_changed_conditions_never_fetch():
    async def run():
        now = [0]
        engine, provider = service({("youtube", ""): ([video(i) for i in range(20)], "next")}, clock=lambda: now[0])
        first = await search(engine)
        with pytest.raises(CursorError):
            await engine.run("other", "格ゲー", first.next_cursor, "youtube", "default", "month", "regular", personalized=False)
        with pytest.raises(CursorError):
            await search(engine, first.next_cursor, kind="shorts")
        now[0] = 1801
        with pytest.raises(CursorError):
            await search(engine, first.next_cursor)
        assert len(provider.calls) == 1
    asyncio.run(run())


def test_context_limits_require_new_search_instead_of_dropping_videos(monkeypatch):
    async def run():
        engine, _ = service({("youtube", ""): ([video(i) for i in range(20)], "next")})
        first = await search(engine)
        monkeypatch.setattr(pages_module, "SEEN_LIMIT", 10)
        with pytest.raises(CursorError):
            await search(engine, first.next_cursor)
    asyncio.run(run())
