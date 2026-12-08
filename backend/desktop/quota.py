"""このPCの検索要求数と、提供元から確認した待機を永続化する。"""
import json
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from app.search import ProviderError

PURPOSE = ContextVar("video_search_purpose", default="search")
RECOMMENDATION_LIMIT = 20
PACIFIC = ZoneInfo("America/Los_Angeles")


class QuotaTracker:
    def __init__(self, database, now=lambda: datetime.now(timezone.utc)):
        self.database, self.now = database, now

    def day(self):
        return self.now().astimezone(PACIFIC).date().isoformat()

    def reset_at(self):
        local = self.now().astimezone(PACIFIC)
        return (local + timedelta(days=1)).replace(
            hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc).isoformat()

    def _state(self, connection, provider, operation="search"):
        now = self.now().isoformat()
        rows = connection.execute(
            "SELECT reason,blocked_until FROM provider_blocks WHERE provider=? AND operation=? AND blocked_until>?",
            (provider, operation, now)).fetchall()
        blocks = [(row["reason"], row["blocked_until"]) for row in rows]
        if provider == "youtube" and operation == "search":
            # スキーマ4以前に検出した日次ブロックも引き継ぐ。
            old = connection.execute("SELECT cooldown_until FROM api_usage WHERE day=? AND provider='youtube' AND purpose='blocked_search'",
                                     (self.day(),)).fetchone()
            if old and old[0] and old[0] > now:
                blocks.append(("provider_daily_limit", old[0]))
        reason, until = max(blocks, key=lambda item: (item[1], item[0] == "provider_daily_limit"), default=(None, None))
        return {"status": "blocked" if until else "available", "reason": reason, "blocked_until": until}

    def _youtube(self, connection):
        usage = dict(connection.execute("SELECT purpose,requests FROM api_usage WHERE day=? AND provider='youtube' AND purpose IN ('search','home')",
                                        (self.day(),)).fetchall())
        row = connection.execute("SELECT value FROM settings WHERE name='youtube_search_daily_limit'").fetchone()
        limit = json.loads(row[0])
        used = sum(usage.values())
        state = self._state(connection, "youtube")
        if used >= limit and (not state["blocked_until"] or state["blocked_until"] < self.reset_at()):
            state.update(status="blocked", reason="local_daily_limit", blocked_until=self.reset_at())
        return {**state, "estimated": True, "used": used, "limit": limit,
                "remaining_estimate": max(0, limit - used), "reset_at": self.reset_at(),
                "home_used": usage.get("home", 0), "home_limit": RECOMMENDATION_LIMIT}

    @staticmethod
    def _reject(state):
        reason = state["reason"]
        if not reason:
            return
        messages = {
            "local_daily_limit": "このアプリに設定した本日のYouTube検索上限に達しました。",
            "provider_daily_limit": "YouTube検索の利用枠の回復を待ってください。",
            "rate_limited": "検索先の一時的な利用制限中です。再開予定までお待ちください。",
            "busy": "ニコニコ動画が混雑しています。再開予定までお待ちください。",
        }
        code = "quota_exceeded" if reason == "provider_daily_limit" else reason
        raise ProviderError(code, messages.get(reason, "取得先の利用制限中です。"),
                            retry_at=state["blocked_until"], reason=reason)

    def check(self, provider, operation="search"):
        with self.database.connect() as connection:
            state = self._youtube(connection) if provider == "youtube" and operation == "search" else self._state(connection, provider, operation)
            self._reject(state)

    def reserve(self, provider):
        # ロック中に確認と予約を完了し、ネットワーク待機へは持ち出さない。
        with self.database.connect(write=True) as connection:
            state = self._youtube(connection) if provider == "youtube" else self._state(connection, provider)
            self._reject(state)
            if provider != "youtube":
                return
            purpose = PURPOSE.get()
            if purpose == "home" and state["home_used"] >= RECOMMENDATION_LIMIT:
                raise ProviderError("recommendation_budget_exhausted", "今日のおすすめ用のYouTube取得上限に達しました。",
                                    retry_at=self.reset_at())
            connection.execute("""INSERT INTO api_usage(day,provider,purpose,requests) VALUES (?,?,?,1)
                ON CONFLICT(day,provider,purpose) DO UPDATE SET requests=requests+1""", (self.day(), provider, purpose))

    def block(self, provider, reason, until, operation="search"):
        with self.database.connect(write=True) as connection:
            connection.execute("""INSERT INTO provider_blocks VALUES (?,?,?,?)
                ON CONFLICT(provider,operation,reason) DO UPDATE SET blocked_until=MAX(blocked_until,excluded.blocked_until)""",
                (provider, operation, reason, until))

    def quota_exceeded(self):
        until = self.reset_at()
        self.block("youtube", "provider_daily_limit", until)
        return until

    def status(self, configured):
        with self.database.connect() as connection:
            youtube = self._youtube(connection)
            if not configured:
                youtube.update(status="unconfigured", remaining_estimate=None)
            return {"server_time": self.now().isoformat(), "youtube_search": youtube,
                    "niconico_search": self._state(connection, "niconico")}

    def used(self):
        with self.database.connect() as connection:
            return self._youtube(connection)["home_used"]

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
