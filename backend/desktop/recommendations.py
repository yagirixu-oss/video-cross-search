"""履歴・いいね・保存を使うホーム推薦。候補取得とPC内の再計算を分ける。"""
import asyncio
import hashlib
import json
import re
import secrets
import unicodedata
from collections import Counter, OrderedDict
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
from itertools import zip_longest
from zoneinfo import ZoneInfo

from fastapi import HTTPException

from app.models import Video
from app.personalization import terms
from app.search import ProviderError
from .database import utc_now
from .library import PageTokens

PURPOSE = ContextVar("video_search_purpose", default="search")
REFRESH_SECONDS = 6 * 3600
RECOMMENDATION_LIMIT = 20
HOME_SNAPSHOT_LIMIT = 128


class QuotaTracker:
    """Googleの実残量ではなく、このアプリが発行した検索要求を数える。"""

    def __init__(self, database, now=lambda: datetime.now(timezone.utc)):
        self.database = database
        self.now = now

    def day(self):
        return self.now().astimezone(ZoneInfo("America/Los_Angeles")).date().isoformat()

    def reserve(self, provider):
        if provider != "youtube":
            return
        day, purpose = self.day(), PURPOSE.get()
        with self.database.connect(write=True) as connection:
            blocked = connection.execute("SELECT cooldown_until FROM api_usage WHERE day=? AND provider=? AND purpose='blocked_search'",
                                         (day, provider)).fetchone()
            if blocked and blocked[0] and blocked[0] > self.now().isoformat():
                raise ProviderError("quota_exceeded", "YouTube検索の利用枠の回復を待ってください。")
            row = connection.execute("SELECT requests FROM api_usage WHERE day=? AND provider=? AND purpose=?",
                                     (day, provider, purpose)).fetchone()
            if purpose == "home" and row and row[0] >= RECOMMENDATION_LIMIT:
                raise ProviderError("recommendation_budget_exhausted", "今日のおすすめ用のYouTube取得上限に達しました。")
            connection.execute("""INSERT INTO api_usage(day,provider,purpose,requests) VALUES (?,?,?,1)
                ON CONFLICT(day,provider,purpose) DO UPDATE SET requests=requests+1""", (day, provider, purpose))

    def quota_exceeded(self):
        local = self.now().astimezone(ZoneInfo("America/Los_Angeles"))
        end = (local + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)
        with self.database.connect(write=True) as connection:
            connection.execute("""INSERT INTO api_usage(day,provider,purpose,requests,cooldown_until)
                VALUES (?,'youtube','blocked_search',0,?)
                ON CONFLICT(day,provider,purpose) DO UPDATE SET cooldown_until=excluded.cooldown_until""",
                               (self.day(), end.isoformat()))

    def used(self):
        with self.database.connect() as connection:
            row = connection.execute("SELECT requests FROM api_usage WHERE day=? AND provider='youtube' AND purpose='home'",
                                     (self.day(),)).fetchone()
        return row[0] if row else 0

    def start_refresh(self, condition=""):
        now = self.now()
        purpose = "home_refresh" + (":" + condition if condition else "")
        with self.database.connect(write=True) as connection:
            row = connection.execute("SELECT cooldown_until FROM api_usage WHERE day='all' AND provider='all' AND purpose=?", (purpose,)).fetchone()
            if row and row[0] and row[0] > now.isoformat():
                return max(1, int((datetime.fromisoformat(row[0]) - now).total_seconds()) + 1)
            connection.execute("""INSERT INTO api_usage VALUES ('all','all',?,0,?)
                ON CONFLICT(day,provider,purpose) DO UPDATE SET cooldown_until=excluded.cooldown_until""",
                               (purpose, (now + timedelta(seconds=60)).isoformat()))
        return 0


def preference_profile(events, library, now=None):
    """同じ動画の連打をまとめ、本人の3種類の信号から話題と投稿者を集計する。"""
    now = now or datetime.now(timezone.utc)
    by_video = {}
    for event in events[:1000]:
        if not event.get("title") and not event.get("author_id"):
            continue
        age = max(0, (now - datetime.fromisoformat(event["watched_at"])).total_seconds() / 86400)
        weight = (0.25 if event["source"] == "click" else 1.0) / (1 + age / 90)
        key = event["video_id"]
        if key not in by_video or weight > by_video[key]["weight"]:
            by_video[key] = {"weight": weight, "title": event["title"], "author_id": event.get("author_id"),
                             "platform": event["platform"]}
    for video, liked, saved in library:
        item = by_video.setdefault(video.id, {"weight": 0, "title": video.title,
                                              "author_id": video.author_id, "platform": video.platform})
        item["weight"] += 2 * int(liked) + int(saved)
    topics, authors, seeds = Counter(), Counter(), Counter()
    stop = {"youtube", "video", "official", "shorts", "動画", "公式", "視聴", "ライブ", "実況", "プレイ"}
    for item in by_video.values():
        weight = min(4.0, item["weight"])
        for term in terms(item["title"]):
            topics[term] += weight
        if item["author_id"]:
            authors[item["platform"] + ":" + item["author_id"]] += weight
        title = unicodedata.normalize("NFKC", re.sub(r"https?://\S+", "", item["title"]))
        phrases = set(re.findall(r"[一-龥ぁ-ゖァ-ヺー]{2,20}|[a-zA-Z][a-zA-Z0-9]{1,19}", title))
        for phrase in phrases:
            if phrase.lower() not in stop:
                seeds[phrase] += weight
    selected = []
    for phrase, weight in sorted(seeds.items(), key=lambda item: (-item[1], -len(item[0]), item[0])):
        if any(phrase in existing or existing in phrase for existing in selected):
            continue
        selected.append(phrase)
        if len(selected) == 3:
            break
    return {"topics": dict(topics.most_common(100)), "authors": dict(authors.most_common(100)),
            "count": len(by_video), "seeds": selected}


def rank_candidates(videos, ranks, preference):
    """サイト内を本人向けに並べ替え、最後にサイトを交互にする。"""
    groups, reasons = [], {}
    total = max(1, sum(preference["topics"].values()))
    author_max = max([1, *preference["authors"].values()])
    for provider in ("youtube", "niconico"):
        scored = []
        for index, video in enumerate(v for v in videos if v.platform == provider):
            author = preference["authors"].get(provider + ":" + (video.author_id or ""), 0) / author_max
            topic = min(1, sum(preference["topics"].get(term, 0) for term in terms(video.title)) / total * 4)
            native_rank = ranks.get(video.id, index)
            score = 1 / (native_rank + 4) + 0.20 * author + 0.12 * topic
            scored.append((-score, native_rank, video.id, video))
            if author:
                reasons[video.id] = "このアプリのおすすめ：好みにある投稿者"
            elif topic >= 0.15:
                reasons[video.id] = "このアプリのおすすめ：好みの話題に近い"
        groups.append([entry[3] for entry in sorted(scored, key=lambda entry: entry[:3])])
    return [video for pair in zip_longest(*groups) for video in pair if video is not None], reasons


class RecommendationService:
    def __init__(self, runtime, search):
        self.runtime = runtime
        self.search = search
        self.pages = PageTokens()
        self.lock = asyncio.Lock()
        self.snapshots = OrderedDict()

    def profile(self):
        if not self.runtime.database.settings()["recommendations"]:
            return {"topics": {}, "authors": {}, "count": 0, "seeds": []}
        events = self.runtime.history.read(self.runtime.profile_id)
        return preference_profile(events, self.runtime.library.signals())

    @staticmethod
    def condition(target, genre, mode):
        return hashlib.sha256(json.dumps([target, genre, mode]).encode()).hexdigest()

    def _remember_snapshot(self, target, genre, videos, response, expires_at):
        """今見ている候補と順番を固定し、別のホーム再計算から切り離す。"""
        now = datetime.now(timezone.utc)
        reset = response["home_reset_generation"]
        for identifier, snapshot in list(self.snapshots.items()):
            if snapshot["expires_at"] <= now.isoformat() or snapshot["response"]["home_reset_generation"] != reset:
                self.snapshots.pop(identifier, None)
        expiry = min(now + timedelta(minutes=30), datetime.fromisoformat(expires_at))
        for video in videos:
            if video.metadata_fetched_at:
                expiry = min(expiry, video.metadata_fetched_at + timedelta(days=30))
        identifier = secrets.token_urlsafe(24)
        self.snapshots[identifier] = {
            "target": target, "genre": genre, "videos": videos,
            "response": response, "expires_at": expiry.isoformat(),
        }
        while len(self.snapshots) > HOME_SNAPSHOT_LIMIT:
            self.snapshots.popitem(last=False)
        return identifier

    def _snapshot_page(self, identifier, target, genre, offset, feed="auto"):
        """履歴の追加では続行し、削除・反映設定変更・期限切れでは旧候補を返さない。"""
        snapshot = self.snapshots.get(identifier)
        if not snapshot or snapshot["expires_at"] <= utc_now():
            self.snapshots.pop(identifier, None)
            raise HTTPException(410, "続きを表示する期限が切れました。ホームを開き直してください。")
        if snapshot["target"] != target or snapshot["genre"] != genre or type(offset) is not int or offset < 0:
            raise HTTPException(410, "表示条件が変わりました。ホームを開き直してください。")
        response = snapshot["response"]
        if feed != "auto" and feed != response["mode"]:
            raise HTTPException(410, "表示する一覧が変わりました。ホームを開き直してください。")
        if response["home_reset_generation"] != self.runtime.database.home_reset_generation():
            self.snapshots.pop(identifier, None)
            raise HTTPException(409, "履歴・設定が変更されました。ホームを開き直してください。")
        videos = snapshot["videos"]
        selected = videos[offset:offset + 12]
        next_page = self.pages.encode({"snapshot": identifier, "offset": offset + 12}) if offset + 12 < len(videos) else None
        return {**response, "items": self.runtime.library.decorate(selected), "next_page": next_page,
                "reasons": {video.id: response["reasons"][video.id] for video in selected if video.id in response["reasons"]},
                "recommendation_requests": self.runtime.quota.used()}

    def get(self, target="all", genre="all", page=None, feed="auto"):
        preference = self.profile()
        if page:
            token = self.pages.decode(page)
            return self._snapshot_page(token.get("snapshot"), target, genre, token.get("offset"), feed)
        mode = feed if feed != "auto" else "personalized" if preference["count"] and preference["seeds"] else "popular"
        notice = "好みから検索する話題を選べなかったため、人気動画を表示します。" if preference["count"] and not preference["seeds"] else ""
        key = self.condition(target, genre, mode)
        generation = self.runtime.database.generation()[0]
        reset_generation = self.runtime.database.home_reset_generation()
        feed_state = "ready"
        if mode == "personalized":
            if not self.runtime.database.settings()["recommendations"]:
                feed_state, notice = "disabled", "設定でおすすめをオンにできます。"
            elif not preference["count"]:
                feed_state, notice = "no_preferences", "動画を見たり、いいね・保存をするとおすすめが表示されます。"
            elif not preference["seeds"]:
                feed_state, notice = "no_topics", "おすすめに使える好みがまだありません。"
        if feed_state != "ready":
            return {"mode": mode, "feed": mode, "state": feed_state, "items": [], "sources": {},
                    "next_page": None, "generation": generation, "home_reset_generation": reset_generation,
                    "refresh_due": False, "fetched_at": None, "ranked_at": None, "batch_id": None,
                    "reasons": {}, "notice": notice, "recommendation_requests": self.runtime.quota.used()}
        with self.runtime.database.connect() as connection:
            row = connection.execute("SELECT * FROM recommendation_batches WHERE condition_hash=? AND expires_at>? ORDER BY fetched_at DESC LIMIT 1",
                                     (key, utc_now())).fetchone()
        if row:
            # 古い検索候補をホームへコピーしても、情報自体の30日期限は延長しない。
            expiry = datetime.now(timezone.utc) - timedelta(days=30)
            copied = json.loads(row["payload"])["videos"]
            if any(value.get("metadata_fetched_at") and datetime.fromisoformat(value["metadata_fetched_at"].replace("Z", "+00:00")) <= expiry
                   for value in copied):
                with self.runtime.database.connect(write=True) as connection:
                    connection.execute("DELETE FROM recommendation_batches WHERE batch_id=?", (row["batch_id"],))
                for identifier, snapshot in list(self.snapshots.items()):
                    if snapshot["response"]["batch_id"] == row["batch_id"]:
                        self.snapshots.pop(identifier, None)
                row = None
        if not row:
            return {"mode": mode, "feed": mode, "state": "ready", "items": [], "sources": {}, "next_page": None,
                    "generation": generation, "refresh_due": True, "fetched_at": None, "ranked_at": None,
                    "home_reset_generation": reset_generation,
                    "batch_id": None, "reasons": {}, "notice": notice, "recommendation_requests": self.runtime.quota.used()}
        data = json.loads(row["payload"])
        videos = [Video.model_validate(value) for value in data["videos"]]
        ranked_at = row["ranked_at"]
        if row["generation"] != generation or "order" not in data:
            scoring = preference if mode == "personalized" else {"topics": {}, "authors": {}}
            videos, reasons = rank_candidates(videos, data["ranks"], scoring)
            data["order"] = [video.id for video in videos]
            data["reasons"] = reasons
            ranked_at = utc_now()
            with self.runtime.database.connect(write=True) as connection:
                connection.execute("UPDATE recommendation_batches SET payload=?,ranked_at=?,generation=? WHERE batch_id=?",
                                   (json.dumps(data, ensure_ascii=False), ranked_at, generation, row["batch_id"]))
                connection.execute("DELETE FROM recommendation_items WHERE batch_id=?", (row["batch_id"],))
                connection.executemany("INSERT INTO recommendation_items VALUES (?,?,?,?)",
                    [(row["batch_id"], video.id, index, reasons.get(video.id)) for index, video in enumerate(videos)])
        else:
            by_id = {video.id: video for video in videos}
            videos = [by_id[identifier] for identifier in data["order"] if identifier in by_id]
            reasons = data.get("reasons", {})
        age = (datetime.now(timezone.utc) - datetime.fromisoformat(row["fetched_at"])).total_seconds()
        response = {
            "mode": mode, "feed": mode, "state": "ready", "sources": data["sources"], "generation": generation,
            "home_reset_generation": reset_generation, "batch_id": row["batch_id"],
            "refresh_due": age >= REFRESH_SECONDS, "fetched_at": row["fetched_at"],
            "ranked_at": ranked_at, "reasons": reasons, "notice": notice,
        }
        identifier = self._remember_snapshot(target, genre, videos, response, row["expires_at"])
        return self._snapshot_page(identifier, target, genre, 0)

    async def refresh(self, target="all", genre="all", mode="auto", feed="auto"):
        requested_at = datetime.now(timezone.utc)
        async with self.lock:
            existing = self.get(target, genre, feed=feed)
            if existing["state"] != "ready":
                return existing
            # 同時に更新を要求した別タブへは、先に終えた同じ更新の結果を返す。
            if existing["fetched_at"] and datetime.fromisoformat(existing["fetched_at"]) >= requested_at:
                return existing
            if mode == "auto" and not existing["refresh_due"]:
                return existing
            delay = self.runtime.quota.start_refresh(self.condition(target, genre, existing["mode"]))
            if delay:
                return {**existing, "retry_after_seconds": delay,
                        "notice": f"候補の再取得はあと{delay}秒後にできます。"}
            preference = self.profile()
            generation = self.runtime.database.generation()[0]
            reset_generation = self.runtime.database.home_reset_generation()
            key_generation = self.runtime.key_generation
            personal = existing["mode"] == "personalized"
            selected = ["youtube", "niconico"] if target == "all" else [target]
            queries = preference["seeds"] if personal else [""]
            mode_name = "personalized" if personal else "popular"
            before = requested_at.replace(microsecond=0).isoformat()
            after = (requested_at - timedelta(days=30)).replace(microsecond=0).isoformat() if not personal else None
            gathered, ranks, sources = {}, {}, {}

            async def collect(provider):
                marker = PURPOSE.set("home")
                success, messages, unavailable = False, [], False
                try:
                    for query in queries:
                        videos, source, _ = await self.search._run(provider, query, "" if provider == "youtube" else 0,
                            True, True, "default" if personal else "views", after, before if after else None, 50, genre)
                        if source.status == "ok":
                            success = True
                            for rank, video in enumerate(videos):
                                gathered[video.id] = video
                                ranks[video.id] = min(ranks.get(video.id, rank), rank)
                        elif source.message:
                            messages.append(source.message)
                        unavailable = source.code == "not_configured"
                        if source.code in {"quota_exceeded", "recommendation_budget_exhausted", "not_configured", "cooldown", "busy"}:
                            break
                except asyncio.CancelledError:
                    messages.append("取得を時間内に完了できませんでした。取得済みの候補を表示します。")
                    raise
                finally:
                    PURPOSE.reset(marker)
                    count = sum(v.platform == provider for v in gathered.values())
                    sources[provider] = {"status": "success" if count else "empty" if success else "unconfigured" if unavailable else "error",
                                         "message": " / ".join(dict.fromkeys(messages)), "count": count}

            tasks = [asyncio.create_task(collect(provider)) for provider in selected]
            try:
                _, pending = await asyncio.wait(tasks, timeout=30)
                for task in pending:
                    task.cancel()
                results = await asyncio.gather(*tasks, return_exceptions=True)
                for result in results:
                    if isinstance(result, Exception):
                        raise result
            except asyncio.CancelledError:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                raise
            if reset_generation != self.runtime.database.home_reset_generation() or key_generation != self.runtime.key_generation:
                raise HTTPException(409, "取得中に好み・キー・設定が変わりました。ホームを開き直してください。")
            if not gathered and not any(source["status"] == "empty" for source in sources.values()):
                if existing["batch_id"]:
                    return {**existing, "sources": sources, "notice": "取得できなかったため、前回の候補を表示しています。"}
                return {**existing, "sources": sources, "notice": "候補を取得できませんでした。"}
            self.runtime.library.store(list(gathered.values()))
            if personal:
                for video in self.runtime.library.candidates(genre):
                    if video.platform in selected and video.id not in gathered:
                        gathered[video.id] = video
                        ranks[video.id] = 50
            now = datetime.now(timezone.utc)
            batch = secrets.token_urlsafe(24)
            condition = self.condition(target, genre, mode_name)
            payload = {"videos": [video.model_dump(mode="json") for video in gathered.values()],
                       "ranks": ranks, "sources": sources}
            with self.runtime.database.connect(write=True) as connection:
                connection.execute("DELETE FROM recommendation_batches WHERE condition_hash=? OR expires_at<=?", (condition, now.isoformat()))
                connection.execute("INSERT INTO recommendation_batches VALUES (?,?,?,?,?,?,?,?)",
                    (batch, condition, json.dumps(payload, ensure_ascii=False), now.isoformat(), now.isoformat(),
                     generation, mode_name, (now + timedelta(hours=24)).isoformat()))
            return self.get(target, genre, feed=feed)

