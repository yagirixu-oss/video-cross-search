"""外部の取得ページと、画面へ返す12本を分けて管理する。"""
import asyncio
import copy
import secrets
import time
from collections import OrderedDict
from itertools import zip_longest

from .filters import publication_window
from .pagination import CURSOR_TTL, CursorError
from .personalization import preferences, rerank
from .search import PLATFORMS, SearchResponse, SourceStatus

DISPLAY_GOAL = 12
SCAN_LIMIT = 3
OPERATION_SECONDS = 20
CONTEXT_LIMIT = 256
SEEN_LIMIT = 10000
BUFFER_LIMIT = 200


class SearchPageService:
    """続きは不変のスナップショット。再送では同じページを返す。"""

    def __init__(self, search, history, clock=time.monotonic):
        self.search = search
        self.history = history
        self.clock = clock
        self.pages = OrderedDict()
        self.generations = {}

    def forget(self, owner):
        self.generations[owner] = self.generations.get(owner, 0) + 1
        self.pages = OrderedDict((key, value) for key, value in self.pages.items()
                                 if value["context"]["owner"] != owner)

    def _remember(self, context, active):
        if not active:
            return None
        token = "page." + secrets.token_urlsafe(32)
        self.pages[token] = {"context": copy.deepcopy(context), "active": active,
                             "result": None, "lock": asyncio.Lock()}
        for key, entry in list(self.pages.items()):
            if entry["context"]["expires"] <= self.clock():
                self.pages.pop(key, None)
        while len(self.pages) > CONTEXT_LIMIT:
            self.pages.popitem(last=False)
        return token

    def _validate(self, context, owner, condition):
        if (context["owner"] != owner or context["condition"] != condition
                or context["expires"] <= self.clock()
                or context["generation"] != self.generations.get(owner, 0)
                or len(context["seen"]) > SEEN_LIMIT
                or any(len(items) > BUFFER_LIMIT for items in context["buffers"].values())):
            raise CursorError("検索の続きが無効か期限切れです。同じ条件で検索し直してください。")

    async def run(self, owner, query, cursor, target, sort, period,
                  youtube_format="all", genre="all", personalized=True):
        condition = (query, target, sort, period, youtube_format, genre, personalized)
        selected = list(PLATFORMS) if target == "all" else [target]
        if cursor:
            entry = self.pages.get(cursor)
            if entry is None:
                raise CursorError("検索の続きが無効か期限切れです。検索し直してください。")
            async with entry["lock"]:
                context = entry["context"]
                self._validate(context, owner, condition)
                if entry["result"] is None:
                    entry["result"] = await self._collect(copy.deepcopy(context), entry["active"])
                self._validate(context, owner, condition)
                return entry["result"].model_copy(deep=True)
        after, before = publication_window(period)
        preference = preferences(self.history.read(owner), query) if personalized else {
            "count": 0, "topics": {}, "authors": {}}
        context = {"owner": owner, "condition": condition, "selected": selected,
                   "generation": self.generations.get(owner, 0), "expires": self.clock() + CURSOR_TTL,
                   "after": after, "before": before, "preference": preference,
                   "positions": {p: ("" if p == "youtube" else 0) for p in selected},
                   "buffers": {p: [] for p in selected}, "seen": set(), "ranks": {},
                   "rank_counts": {p: 0 for p in selected}}
        return await self._collect(context, selected)

    async def _collect(self, context, active):
        query, target, sort, period, youtube_format, genre, personalized = context["condition"]
        selected = context["selected"]
        enabled = personalized and sort == "default" and context["preference"]["count"] > 0
        counts = {p: 0 for p in selected}
        failures, reasons = set(), {}
        sources = {p: SourceStatus(status="ok" if p in selected else "skipped",
                                  selected=p in selected, requested=p in active) for p in PLATFORMS}
        deadline = self.clock() + OPERATION_SECONDS

        async def fill(provider, goal):
            buffer = context["buffers"][provider]
            while (len(buffer) < goal and context["positions"][provider] is not None
                   and provider in active and provider not in failures):
                if counts[provider] >= SCAN_LIMIT:
                    reasons[provider] = "fetch_limit"
                    break
                remaining = deadline - self.clock()
                if remaining <= 0:
                    reasons[provider] = "deadline"
                    break
                counts[provider] += 1
                size = 50 if provider == "youtube" and youtube_format != "all" else max(goal, 18 if enabled else 0)
                try:
                    videos, status, position = await asyncio.wait_for(self.search._run(
                        provider, query, context["positions"][provider], True, True, sort,
                        context["after"], context["before"], size, genre), remaining)
                except asyncio.TimeoutError:
                    reasons[provider] = "deadline"
                    failures.add(provider)
                    sources[provider] = SourceStatus(status="error", code="timeout", has_more=True,
                        message="取得に時間がかかっています。続きから再試行できます。")
                    break
                old = sources[provider]
                status.fetched_count = old.fetched_count + len(videos)
                status.format_counts = dict(old.format_counts)
                status.metadata_warning = status.metadata_warning or old.metadata_warning
                sources[provider] = status
                if status.status != "ok":
                    reasons[provider] = "provider_error"
                    if status.status == "error":
                        failures.add(provider)
                    else:
                        context["positions"][provider] = None
                    break
                context["positions"][provider] = position
                known = context["seen"] | {video.id for video in buffer}
                for video in videos:
                    rank = context["rank_counts"][provider]
                    context["rank_counts"][provider] += 1
                    if provider == "youtube":
                        kind = video.youtube_format or "unknown"
                        status.format_counts[kind] = status.format_counts.get(kind, 0) + 1
                        if youtube_format != "all" and kind != youtube_format:
                            continue
                    if video.id not in known:
                        known.add(video.id)
                        context["ranks"][video.id] = rank
                        buffer.append(video)

        goal = DISPLAY_GOAL // len(selected)
        await asyncio.gather(*(fill(p, goal) for p in selected))
        # 片方が不足しても、もう片方の候補を捨てずに12本まで補う。
        if len(selected) == 2:
            await asyncio.gather(*(fill(p, DISPLAY_GOAL - min(goal, len(context["buffers"][other])))
                                  for p, other in (selected, selected[::-1])))
        self._validate(context, context["owner"], context["condition"])
        buffers = context["buffers"]
        preference_reasons = {}
        if enabled:
            for provider in selected:
                # 既存の順位式に、元サイトの取得順位を渡す。
                buffers[provider], labels = rerank(buffers[provider], context["preference"], context["ranks"])
                preference_reasons.update(labels)
        amounts = {p: min(goal, len(buffers[p])) if p in active else 0 for p in selected}
        spare = DISPLAY_GOAL - sum(amounts.values())
        for provider in selected:
            extra = min(spare, len(buffers[provider]) - amounts[provider]) if provider in active else 0
            amounts[provider] += extra
            spare -= extra
        groups = []
        for provider in selected:
            amount = amounts[provider]
            groups.append(buffers[provider][:amount])
            buffers[provider] = buffers[provider][amount:]
            status = sources[provider]
            status.count = amount
            status.has_more = bool(buffers[provider]) or context["positions"][provider] is not None
            status.buffered_count = len(buffers[provider])
            reasons.setdefault(provider, "filled" if amount >= goal else "exhausted")
        videos = [video for row in zip_longest(*groups) for video in row if video is not None]
        context["seen"].update(video.id for video in videos)
        # 順位情報も未表示の候補だけ保持し、長い検索によるメモリ増加を抑える。
        pending_ids = {video.id for items in buffers.values() for video in items}
        context["ranks"] = {key: value for key, value in context["ranks"].items() if key in pending_ids}
        remaining = [p for p in selected if sources[p].has_more]
        result = SearchResponse(query=query, target=target, sort=sort, period=period,
            youtube_format=youtube_format, genre=genre, published_after=context["after"],
            published_before=context["before"], videos=videos, sources=sources, max_per_site=DISPLAY_GOAL,
            display_goal=DISPLAY_GOAL, stop_reasons=reasons,
            partial=any(sources[p].status not in ("ok", "skipped") for p in selected),
            personalized=enabled, preference_reasons={v.id: preference_reasons[v.id] for v in videos if v.id in preference_reasons},
            personalization_note=("このアプリの履歴を使い、取得した候補内の順番を調整しています。" if enabled else
                "履歴の補正は標準順で使えます。今回は指定の並び順を優先しています。" if personalized and sort != "default" else
                "履歴がまだないため、標準の順番で表示しています。" if personalized else None),
            next_cursor=self._remember(context, remaining), retry_cursor=self._remember(context, sorted(failures)))
        return result
