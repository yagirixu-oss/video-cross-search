"""動画情報の期限と、本人のいいね・保存を別々に管理する。"""
import base64
import asyncio
import hashlib
import hmac
import json
import secrets
import time
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException
import httpx

from app.models import Video
from app.search import ProviderError
from app.genres import GenreLookupError
from .database import utc_now


class PageTokens:
    def __init__(self):
        self.secret = secrets.token_bytes(32)

    def encode(self, data):
        raw = json.dumps({**data, "expires": time.time() + 1800}, separators=(",", ":")).encode()
        body = base64.urlsafe_b64encode(raw).decode().rstrip("=")
        return body + "." + hmac.new(self.secret, body.encode(), hashlib.sha256).hexdigest()

    def decode(self, token):
        try:
            body, signature = token.split(".")
            if len(token) > 4096 or not hmac.compare_digest(signature, hmac.new(self.secret, body.encode(), hashlib.sha256).hexdigest()):
                raise ValueError
            data = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
            if data["expires"] <= time.time():
                raise ValueError
            return data
        except (ValueError, TypeError, KeyError, UnicodeError):
            raise HTTPException(410, "続きを表示する期限が切れました。一覧を開き直してください。") from None


class LibraryRepository:
    def __init__(self, database):
        self.database = database
        self.pages = PageTokens()
        self.refresh_lock = asyncio.Lock()
        self.retry_at = {}

    def store(self, videos):
        self.database.prune_backup()
        now = datetime.now(timezone.utc)
        with self.database.connect(write=True) as connection:
            for video in videos:
                fetched = video.metadata_fetched_at or now
                expiry = (fetched + timedelta(days=30)).isoformat()
                payload = video.model_copy(update={"liked": False, "saved": False, "library_revision": 0,
                                                   "metadata_fetched_at": fetched})
                connection.execute("""INSERT INTO video_metadata VALUES (?,?,?,?,?,?)
                    ON CONFLICT(video_id) DO UPDATE SET payload=excluded.payload,
                    provenance=excluded.provenance,fetched_at=excluded.fetched_at,
                    expires_at=excluded.expires_at,availability=excluded.availability""",
                    (video.id, payload.model_dump_json(), "api", fetched.isoformat(), expiry, "available"))
            # 期限の情報だけ残し、古い画面からクリックしてもタイトルの期限を延長しない。
            expired = connection.execute("""UPDATE video_metadata SET payload='{}',availability='expired'
                WHERE expires_at<=? AND availability!='expired'""", (now.isoformat(),)).rowcount
            if expired:
                self.database.invalidate(connection, purge=True)
                self.database.path.with_name("migration-backup.sqlite3").unlink(missing_ok=True)

    async def refresh_missing(self, identifiers, search):
        """通信中にDBをロックせず、連打で同じ失敗を照会し続けない。"""
        async with self.refresh_lock:
            now = time.monotonic()
            missing = []
            with self.database.connect() as connection:
                for identifier in identifiers[:24]:
                    valid = connection.execute("SELECT 1 FROM video_metadata WHERE video_id=? AND expires_at>?",
                                               (identifier, utc_now())).fetchone()
                    if not valid and self.retry_at.get(identifier, 0) <= now:
                        missing.append(identifier)
                        self.retry_at[identifier] = now + 60

            async def fetch(platform):
                keys = [identifier.split(":", 1)[1] for identifier in missing if identifier.startswith(platform + ":")]
                try:
                    return await asyncio.wait_for(search.lookup(platform, keys), timeout=12)
                except (httpx.HTTPError, ProviderError, GenreLookupError, ValueError, asyncio.TimeoutError):
                    return []

            groups = await asyncio.gather(fetch("youtube"), fetch("niconico"))
            self.store([video for group in groups for video in group])
            self.retry_at = {key: expiry for key, expiry in self.retry_at.items() if expiry > time.monotonic()}

    def decorate(self, videos):
        with self.database.connect() as connection:
            flags = {row["video_id"]: dict(row) for row in connection.execute("SELECT * FROM library_items")}
        return [video.model_copy(update={"liked": bool(flags.get(video.id, {}).get("liked_at")),
                                         "saved": bool(flags.get(video.id, {}).get("saved_at")),
                                         "library_revision": flags.get(video.id, {}).get("revision", 0)})
                for video in videos]

    def set(self, identifier, *, liked=None, saved=None, expected_revision=0):
        with self.database.connect(write=True) as connection:
            profile = self.database.profile_id(connection)
            row = connection.execute("SELECT * FROM library_items WHERE profile_id=? AND video_id=?",
                                     (profile, identifier)).fetchone()
            before = dict(row) if row else {"liked_at": None, "saved_at": None, "revision": 0}
            desired_like = bool(before["liked_at"]) if liked is None else liked
            desired_save = bool(before["saved_at"]) if saved is None else saved
            if (desired_like, desired_save) == (bool(before["liked_at"]), bool(before["saved_at"])):
                return {"liked": desired_like, "saved": desired_save, "library_revision": before["revision"]}
            if expected_revision != before["revision"]:
                raise HTTPException(409, {"message": "別の画面で登録状態が変わったため、最新の状態を表示しました。",
                    "latest": {"liked": bool(before["liked_at"]), "saved": bool(before["saved_at"]),
                               "library_revision": before["revision"]}})
            known = connection.execute("SELECT 1 FROM video_metadata WHERE video_id=? AND expires_at>?",
                                       (identifier, utc_now())).fetchone()
            if not known and row is None:
                raise HTTPException(422, "動画情報を取得してから登録してください。")
            now = utc_now()
            like_date = (before["liked_at"] or now) if desired_like else None
            save_date = (before["saved_at"] or now) if desired_save else None
            revision = before["revision"] + 1
            if not desired_like and not desired_save:
                connection.execute("DELETE FROM library_items WHERE profile_id=? AND video_id=?", (profile, identifier))
                revision = 0
            else:
                connection.execute("""INSERT INTO library_items VALUES (?,?,?,?,?,?)
                    ON CONFLICT(profile_id,video_id) DO UPDATE SET liked_at=excluded.liked_at,
                    saved_at=excluded.saved_at,updated_at=excluded.updated_at,revision=excluded.revision""",
                    (profile, identifier, like_date, save_date, now, revision))
            self.database.invalidate(connection)
            return {"liked": desired_like, "saved": desired_save, "library_revision": revision}

    @staticmethod
    def missing(identifier):
        platform, key = identifier.split(":", 1)
        url = f"https://www.youtube.com/watch?v={key}" if platform == "youtube" else f"https://www.nicovideo.jp/watch/{key}"
        return Video(id=identifier, platform=platform, title=f"動画情報を確認できません（{key}）",
                     thumbnail_url=f"/static/{platform}-placeholder.svg", video_url=url)

    def list(self, kind, page=None):
        column = {"liked": "liked_at", "saved": "saved_at"}[kind]
        condition, args = "", []
        if page:
            data = self.pages.decode(page)
            if data.get("kind") != kind:
                raise HTTPException(410, "一覧の種類が変わりました。開き直してください。")
            condition = f" AND (l.{column} < ? OR (l.{column} = ? AND l.video_id < ?))"
            args = [data["date"], data["date"], data["id"]]
        with self.database.connect() as connection:
            rows = connection.execute(f"""SELECT l.*,m.payload,m.expires_at FROM library_items l
                LEFT JOIN video_metadata m ON l.video_id=m.video_id
                WHERE l.{column} IS NOT NULL {condition}
                ORDER BY l.{column} DESC,l.video_id DESC LIMIT 25""", args).fetchall()
        next_page = None
        if len(rows) > 24:
            last = rows[23]
            next_page = self.pages.encode({"kind": kind, "date": last[column], "id": last["video_id"]})
        videos, expired = [], []
        for row in rows[:24]:
            if row["payload"] and row["expires_at"] > utc_now():
                videos.append(Video.model_validate_json(row["payload"]))
            else:
                videos.append(self.missing(row["video_id"]))
                expired.append(row["video_id"])
        return {"items": self.decorate(videos), "next_page": next_page, "unavailable_metadata": expired}

    def signals(self):
        self.store([])
        with self.database.connect() as connection:
            rows = connection.execute("""SELECT l.*,m.payload FROM library_items l
                JOIN video_metadata m ON m.video_id=l.video_id WHERE m.expires_at>?""", (utc_now(),)).fetchall()
        return [(Video.model_validate_json(row["payload"]), bool(row["liked_at"]), bool(row["saved_at"])) for row in rows]

    def candidates(self, genre="all"):
        with self.database.connect() as connection:
            rows = connection.execute("SELECT payload FROM video_metadata WHERE expires_at>? ORDER BY fetched_at DESC LIMIT 500",
                                      (utc_now(),)).fetchall()
        videos = [Video.model_validate_json(row[0]) for row in rows]
        return [video for video in videos if genre == "all" or video.common_genre == genre]

