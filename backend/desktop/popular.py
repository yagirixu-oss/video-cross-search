"""日本向け人気候補の取得と、通信を使わない一巡管理。"""
import asyncio
import hashlib
import json
import random
import secrets
from datetime import datetime, timedelta, timezone
from itertools import zip_longest

import httpx
from fastapi import HTTPException

from app.genres import GenreLookupError
from app.metadata import YOUTUBE_VIDEOS_ENDPOINT, apply_youtube_metadata
from app.models import Video
from app.search import ProviderError, parse_youtube
from .database import utc_now

METHOD = "jp-chart-nico-month-v1"
REFRESH_SECONDS = 6 * 3600


def interleave(identifiers):
    groups = [[value for value in identifiers if value.startswith(provider + ":")]
              for provider in ("youtube", "niconico")]
    return [value for pair in zip_longest(*groups) for value in pair if value is not None]


class PopularRotation:
    """表示したIDだけを消費するシャッフルバッグ。GETの再送は進めない。"""

    def __init__(self, database):
        self.database = database

    def plan(self, connection, condition, identifiers):
        row = connection.execute("SELECT * FROM popular_rotations WHERE condition_key=?", (condition,)).fetchone()
        state = json.loads(row["payload"]) if row else {"seen": [], "cycle": 0, "last": [], "plans": {}}
        revision = row["revision"] + 1 if row else 1
        identifiers = list(dict.fromkeys(identifiers))
        seen = set(state["seen"]) & set(identifiers)
        unseen = [key for key in identifiers if key not in seen]
        if not unseen:
            state["cycle"] += 1
            seen, unseen = set(), identifiers[:]
        random.shuffle(unseen)
        # 次の一巡でも、直前に画面にあった候補を後ろへ回す。
        last = set(state["last"])
        unseen = interleave([key for key in unseen if key not in last]) + interleave([key for key in unseen if key in last])
        rest = [key for key in identifiers if key in seen]
        random.shuffle(rest)
        last = set(state["last"])
        rest = interleave([key for key in rest if key not in last]) + interleave([key for key in rest if key in last])
        order = unseen + rest
        now = utc_now()
        plans = {key: value for key, value in state["plans"].items() if value["expires_at"] > now}
        plans = dict(list(plans.items())[-127:])
        plans[str(revision)] = {"order": order, "boundary": len(unseen), "cycle": state["cycle"],
                                "served": [], "expires_at": (datetime.now(timezone.utc) + timedelta(minutes=30)).isoformat()}
        state.update(seen=list(seen), plans=plans, last=[], display_revision=revision)
        connection.execute("""INSERT INTO popular_rotations VALUES (?,?,?)
            ON CONFLICT(condition_key) DO UPDATE SET payload=excluded.payload,revision=excluded.revision""",
            (condition, json.dumps(state), revision))
        return order, revision

    def served(self, condition, revision, identifiers):
        with self.database.connect(write=True) as connection:
            row = connection.execute("SELECT payload FROM popular_rotations WHERE condition_key=?", (condition,)).fetchone()
            if not row:
                return
            state = json.loads(row[0])
            plan = state["plans"].get(str(revision))
            if not plan:
                return
            served = set(plan["served"])
            fresh = [key for key in identifiers if key not in served]
            if not fresh:
                return
            for key in fresh:
                if key not in plan["order"]:
                    continue
                cycle = plan["cycle"] + int(plan["order"].index(key) >= plan["boundary"])
                if cycle > state["cycle"]:
                    state.update(cycle=cycle, seen=[])
                if key not in state["seen"]:
                    state["seen"].append(key)
                if revision == state["display_revision"] and key not in state["last"]:
                    state["last"].append(key)
                served.add(key)
            plan["served"] = list(served)
            connection.execute("UPDATE popular_rotations SET payload=? WHERE condition_key=?", (json.dumps(state), condition))


class PopularPoolService:
    """サイト・ジャンル単位の候補を6時間再利用し、元の順位も保存する。"""

    def __init__(self, runtime, search):
        self.runtime, self.search = runtime, search

    @staticmethod
    def key(provider, genre):
        return f"{METHOD}:{provider}:{genre}"

    def read(self, provider, genre):
        with self.runtime.database.connect() as connection:
            row = connection.execute("SELECT * FROM popular_pools WHERE condition_key=? AND expires_at>?",
                                     (self.key(provider, genre), utc_now())).fetchone()
        return dict(row) if row else None

    async def fetch(self, provider, genre):
        if provider == "youtube":
            if not self.search._youtube_key:
                raise ProviderError("not_configured", self.search.missing_key_message)
            async with self.search._locks[provider]:
                self.runtime.quota.check(provider, "videos")
                category = await self.search.genres.youtube_id(genre)
                response = await self.search.client.get(YOUTUBE_VIDEOS_ENDPOINT,
                    params={"part": "snippet,statistics,contentDetails,status", "chart": "mostPopular",
                            "regionCode": "JP", "maxResults": 50, "videoCategoryId": category or "0"},
                    headers={"X-Goog-Api-Key": self.search._youtube_key}, timeout=12)
                payload = self.search.response_payload(provider, response, "videos")
                raw = payload.get("items")
                if not isinstance(raw, list):
                    raise ProviderError("invalid_response", "YouTubeの人気候補を読み取れませんでした。")
                search_shape = {"items": [{**item, "id": {"kind": "youtube#video", "videoId": item.get("id")}}
                                          for item in raw if isinstance(item, dict)
                                          and isinstance(item.get("status", {}), dict)
                                          and item.get("status", {}).get("privacyStatus", "public") == "public"]}
                videos = parse_youtube(search_shape, 50)
                apply_youtube_metadata(videos, payload)
                for video in videos:
                    video.common_genre = self.search.genres.common(provider, video.native_genre)
                return videos, None
        now = datetime.now(timezone.utc).replace(microsecond=0)
        videos, source, _ = await self.search._run(provider, "", 0, True, True, "views",
            (now - timedelta(days=30)).isoformat(), now.isoformat(), 50, genre)
        if source.status != "ok":
            raise ProviderError(source.code, source.message, retry_at=source.retry_at, reason=source.reason)
        version = None
        try:
            response = await self.search.client.get("https://snapshot.search.nicovideo.jp/api/v2/snapshot/version", timeout=2)
            response.raise_for_status()
            value = response.json().get("last_modified")
            if isinstance(value, str):
                version = value
        except (httpx.HTTPError, ValueError, TypeError, AttributeError):
            pass
        return videos, version

    async def collect(self, provider, genre):
        existing = self.read(provider, genre)
        now = datetime.now(timezone.utc)
        if existing and (now - datetime.fromisoformat(existing["fetched_at"])).total_seconds() < REFRESH_SECONDS:
            return existing, None, False
        delay = self.runtime.quota.start_refresh(self.key(provider, genre))
        if delay:
            return existing, {"status": "error", "message": f"候補の再取得はあと{delay}秒後にできます。", "count": 0}, False
        try:
            videos, version = await asyncio.wait_for(self.fetch(provider, genre), 20)
            fetched = datetime.now(timezone.utc)
            expiry = min([fetched + timedelta(days=30)] +
                         [video.metadata_fetched_at + timedelta(days=30) for video in videos if video.metadata_fetched_at])
            payload = {"videos": [video.model_dump(mode="json") for video in videos],
                       "ranks": {video.id: index for index, video in enumerate(videos)}, "upstream_version": version}
            row = {"condition_key": self.key(provider, genre), "provider": provider, "genre": genre,
                   "method_version": METHOD, "payload": json.dumps(payload, ensure_ascii=False),
                   "fetched_at": fetched.isoformat(), "expires_at": expiry.isoformat()}
            return row, None, True
        except (ProviderError, GenreLookupError, httpx.HTTPError, asyncio.TimeoutError) as error:
            if getattr(error, "code", None) == "video_quota_exceeded":
                self.runtime.quota.block(provider, "video_daily_limit", self.runtime.quota.reset_at(), "videos")
            source = {"status": "unconfigured" if getattr(error, "code", None) == "not_configured" else "error",
                      "message": error.message if isinstance(error, ProviderError) else "人気候補を取得できませんでした。時間を空けて再試行してください。",
                      "code": getattr(error, "code", None), "retry_at": getattr(error, "retry_at", None), "count": 0}
            return existing, source, False


class PopularService:
    """人気欄の現在の表示を固定し、自動再取得と手動入れ替えを分ける。"""

    def __init__(self, home):
        self.home, self.runtime = home, home.runtime
        self.pools = PopularPoolService(home.runtime, home.search)
        self.rotation = PopularRotation(home.runtime.database)

    @staticmethod
    def condition(target, genre):
        return hashlib.sha256(json.dumps([METHOD, target, genre]).encode()).hexdigest()

    def get(self, target, genre):
        condition = self.condition(target, genre)
        with self.runtime.database.connect() as connection:
            row = connection.execute("SELECT * FROM recommendation_batches WHERE condition_hash=? AND expires_at>?",
                                     (condition, utc_now())).fetchone()
        response = {"mode": "popular", "feed": "popular", "state": "ready", "sources": {}, "items": [],
                    "next_page": None, "generation": self.runtime.database.generation()[0],
                    "home_reset_generation": self.runtime.database.home_reset_generation(), "batch_id": None,
                    "refresh_due": True, "fetched_at": None, "ranked_at": None, "reasons": {}, "notice": "",
                    "recommendation_requests": self.runtime.quota.used()}
        if not row:
            return response
        data = json.loads(row["payload"])
        cutoff = datetime.now(timezone.utc) - timedelta(days=30)
        if any(value.get("metadata_fetched_at") and datetime.fromisoformat(value["metadata_fetched_at"].replace("Z", "+00:00")) <= cutoff
               for value in data["videos"]):
            with self.runtime.database.connect(write=True) as connection:
                connection.execute("DELETE FROM recommendation_batches WHERE batch_id=?", (row["batch_id"],))
            for identifier, snapshot in list(self.home.snapshots.items()):
                if snapshot["response"]["batch_id"] == row["batch_id"]:
                    self.home.snapshots.pop(identifier, None)
            return response
        selected = ("youtube", "niconico") if target == "all" else (target,)
        pools = [self.pools.read(provider, genre) for provider in selected]
        due = any(pool is None or (datetime.now(timezone.utc) - datetime.fromisoformat(pool["fetched_at"])).total_seconds() >= REFRESH_SECONDS for pool in pools)
        by_id = {value["id"]: Video.model_validate(value) for value in data["videos"]}
        videos = [by_id[key] for key in data["order"] if key in by_id]
        response.update(batch_id=row["batch_id"], sources=data["sources"], fetched_at=row["fetched_at"],
                        ranked_at=row["ranked_at"], refresh_due=due, notice=data.get("notice", ""),
                        rotation_condition=condition, rotation_revision=data["rotation_revision"])
        identifier = self.home._remember_snapshot(target, genre, videos, response, row["expires_at"])
        return self.home._snapshot_page(identifier, target, genre, 0, "popular")

    async def refresh(self, target, genre, mode):
        requested_at = utc_now()
        async with self.home.lock:
            existing = self.get(target, genre)
            if existing["ranked_at"] and existing["ranked_at"] >= requested_at:
                return existing
            if mode == "auto" and not existing["refresh_due"]:
                return {**existing, "preserve_listing": bool(existing["batch_id"])}
            reset = self.runtime.database.home_reset_generation()
            key_generation = self.runtime.key_generation
            selected = ("youtube", "niconico") if target == "all" else (target,)
            results = await asyncio.gather(*(self.pools.collect(provider, genre) for provider in selected))
            if reset != self.runtime.database.home_reset_generation() or key_generation != self.runtime.key_generation:
                raise HTTPException(409, "取得中にキー・設定が変わりました。ホームを開き直してください。")
            videos, sources, expiries, fetched = {}, {}, [], []
            with self.runtime.database.connect(write=True) as connection:
                connection.execute("DELETE FROM popular_pools WHERE expires_at<=?", (utc_now(),))
                for provider, (pool, error, changed) in zip(selected, results):
                    if pool:
                        if changed:
                            connection.execute("INSERT OR REPLACE INTO popular_pools VALUES (?,?,?,?,?,?,?)", tuple(pool.values()))
                        data = json.loads(pool["payload"])
                        for value in data["videos"]:
                            videos[value["id"]] = value
                        expiries.append(pool["expires_at"])
                        fetched.append(pool["fetched_at"])
                        sources[provider] = {"status": "success" if data["videos"] else "empty", "count": len(data["videos"]),
                                             "message": error["message"] + " 保存済みの候補を使います。" if error else "",
                                             "fetched_at": pool["fetched_at"], "upstream_version": data.get("upstream_version")}
                    else:
                        sources[provider] = error
            if mode == "auto" and existing["batch_id"]:
                return {**self.get(target, genre), "sources": sources, "preserve_listing": True}
            if not expiries:
                return {**existing, "sources": sources, "preserve_listing": bool(existing["batch_id"]),
                        "notice": "人気候補を取得できませんでした。"}
            condition = self.condition(target, genre)
            now = utc_now()
            with self.runtime.database.connect(write=True) as connection:
                order, revision = self.rotation.plan(connection, condition, list(videos))
                payload = {"videos": list(videos.values()), "order": order, "sources": sources, "rotation_revision": revision,
                           "notice": "候補が少ないため、入れ替えても同じ動画が含まれます。" if 0 < len(videos) <= 12 else ""}
                connection.execute("DELETE FROM recommendation_batches WHERE condition_hash=? OR expires_at<=?", (condition, now))
                connection.execute("INSERT INTO recommendation_batches VALUES (?,?,?,?,?,?,?,?)",
                    (secrets.token_urlsafe(24), condition, json.dumps(payload, ensure_ascii=False), min(fetched), now,
                     self.runtime.database.generation()[0], "popular", min(expiries)))
            self.runtime.library.store([Video.model_validate(value) for value in videos.values()])
            return self.get(target, genre)
