"""配布版の履歴。既存の履歴APIと同じ操作を、OSユーザーのDBへ保存する。"""
from datetime import datetime, timedelta, timezone

from app.history import MAX_EVENTS
from .database import Database, utc_now


class DesktopHistory:
    def __init__(self, database: Database, backup=None):
        self.database = database
        self.backup = backup

    def _check_owner(self, connection, owner):
        if owner != self.database.profile_id(connection):
            raise ValueError("履歴の所有者が一致しません。")

    def _insert(self, connection, owner, events, *, preserve_stored=False):
        self._check_owner(connection, owner)
        now = utc_now()
        inserted = 0
        for event in events:
            stored_at = event.get("stored_at", now) if preserve_stored else now
            expiry = None
            if event["source"] != "takeout":
                expiry = (datetime.fromisoformat(stored_at) + timedelta(days=30)).isoformat()
                metadata = connection.execute("SELECT expires_at FROM video_metadata WHERE video_id=?",
                                              (event["video_id"],)).fetchone()
                if metadata:
                    expiry = min(expiry, metadata["expires_at"])
            result = connection.execute("""INSERT OR IGNORE INTO history_events
                (profile_id,video_id,platform,title,author_id,author_name,watched_at,source,seconds,stored_at,metadata_expires_at)
                VALUES (?,?,?,?,?,?,?,?,?,?,?)""", (
                    owner, event["video_id"], event["platform"], event["title"][:500],
                    event.get("author_id") or "", event.get("author_name") or "",
                    event["watched_at"], event["source"], event.get("seconds"),
                    stored_at, expiry,
                ))
            if result.rowcount:
                inserted += 1
                if event["source"] == "takeout":
                    connection.execute("INSERT INTO imported_history_metadata VALUES (?,?,?,?)",
                                       (result.lastrowid, event["title"][:500], event.get("author_name") or "", now))
        connection.execute("""DELETE FROM history_events WHERE profile_id=? AND event_id NOT IN
            (SELECT event_id FROM history_events WHERE profile_id=? ORDER BY watched_at DESC,event_id DESC LIMIT ?)""",
                           (owner, owner, MAX_EVENTS))
        if inserted:
            self.database.invalidate(connection, history=True)
        return {"added": inserted, "duplicates": len(events) - inserted, "limit": MAX_EVENTS}

    def add(self, owner, events):
        with self.database.connect(write=True) as connection:
            return self._insert(connection, owner, events)

    def add_open(self, owner, event):
        with self.database.connect(write=True) as connection:
            self._check_owner(connection, owner)
            now = datetime.now(timezone.utc)
            cutoff = (now - timedelta(seconds=60)).isoformat()
            recent = connection.execute("""SELECT 1 FROM history_events
                WHERE profile_id=? AND video_id=? AND source='click' AND stored_at>=? LIMIT 1""",
                                        (owner, event["video_id"], cutoff)).fetchone()
            if recent:
                return {"added": 0, "duplicates": 1, "limit": MAX_EVENTS}
            return self._insert(connection, owner, [{**event, "source": "click", "seconds": None,
                                                     "watched_at": now.isoformat()}])

    def read(self, owner, limit=MAX_EVENTS):
        with self.database.connect(write=True) as connection:
            self._check_owner(connection, owner)
            cutoff = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
            removed = connection.execute("""DELETE FROM history_events
                WHERE profile_id=? AND source!='takeout' AND stored_at<?""", (owner, cutoff)).rowcount
            if removed:
                self.database.invalidate(connection, history=True, purge=True)
            stale = connection.execute("""UPDATE history_events SET title='',author_id='',author_name=''
                WHERE profile_id=? AND source!='takeout' AND metadata_expires_at<=?
                    AND (title!='' OR author_id!='' OR author_name!='')""",
                                       (owner, utc_now())).rowcount
            if stale:
                self.database.invalidate(connection, history=True, purge=True)
            if (stale or removed) and self.backup and self.backup.exists():
                self.backup.unlink()
            rows = connection.execute("""SELECT video_id,platform,title,author_id,author_name,
                watched_at,source,seconds FROM history_events WHERE profile_id=?
                ORDER BY watched_at DESC,event_id DESC LIMIT ?""", (owner, min(MAX_EVENTS, limit))).fetchall()
        return [dict(row) for row in rows]

    def clear(self, owner):
        # 履歴の復旧用コピーを残したまま「削除済み」としない。
        with self.database.connect(write=True) as connection:
            self._check_owner(connection, owner)
            if self.backup and self.backup.exists():
                self.backup.unlink()
            connection.execute("DELETE FROM history_events WHERE profile_id=?", (owner,))
            self.database.invalidate(connection, history=True, purge=True)

