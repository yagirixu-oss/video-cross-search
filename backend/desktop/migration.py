"""同じPCの旧履歴DBから、ブラウザ専用キーに一致する本人の記録だけを移す。"""
import hashlib
import math
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.history import history_time, MAX_EVENTS

MAX_LEGACY_BYTES = 50 * 1024 * 1024
VIDEO_ID = re.compile(r"^(youtube:[A-Za-z0-9_-]{11}|niconico:(?:sm|so|nm)?[0-9]+)$")
LEGACY_COLUMNS = {"owner", "video_id", "platform", "title", "author_id", "author_name",
                  "watched_at", "source", "seconds", "stored_at"}


def inspect_legacy(path: Path, token: str):
    """DB内容を実行せず読み取り、日時・種類を検証してプレビューを作る。"""
    if not re.fullmatch(r"[a-f0-9]{64}", token):
        raise ValueError("旧版を使ったブラウザの識別情報が見つかりません。")
    if path.stat().st_size > MAX_LEGACY_BYTES:
        raise ValueError("旧DBは50MiB以内のファイルを指定してください。")
    owner = hashlib.sha256(token.encode()).hexdigest()
    connection = sqlite3.connect(path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True, timeout=2)
    connection.row_factory = sqlite3.Row
    try:
        connection.execute("PRAGMA trusted_schema=OFF")
        connection.execute("PRAGMA query_only=ON")
        schema = connection.execute("SELECT type FROM sqlite_master WHERE name='history'").fetchone()
        if not schema or schema[0] != "table":
            raise ValueError("旧版の履歴テーブルが見つかりません。")
        columns = {row[1] for row in connection.execute("PRAGMA table_info(history)")}
        if columns != LEGACY_COLUMNS:
            raise ValueError("この旧DBの形式には対応していません。原本は変更していません。")
        # 悪意ある巨大DBや重い問い合わせを長時間実行しない。
        steps = [0]
        def interrupt_long_query():
            steps[0] += 1
            return int(steps[0] > 2000)
        connection.set_progress_handler(interrupt_long_query, 1000)
        total = connection.execute("SELECT count(*) FROM history WHERE owner=?", (owner,)).fetchone()[0]
        rows = connection.execute("""SELECT * FROM history WHERE owner=?
            ORDER BY watched_at DESC LIMIT ?""", (owner, MAX_EVENTS)).fetchall()
        if not total:
            raise ValueError("このブラウザに一致する履歴はありません。旧版と同じブラウザ・アドレスから移行してください。")
        cutoff = datetime.now(timezone.utc) - timedelta(days=30)
        accepted, excluded = [], total - len(rows)
        for row in rows:
            event = dict(row)
            watched, stored = history_time(event["watched_at"]), history_time(event["stored_at"])
            valid = (isinstance(event["video_id"], str) and VIDEO_ID.fullmatch(event["video_id"])
                     and event["platform"] == event["video_id"].split(":")[0]
                     and event["source"] in {"click", "player", "manual", "takeout"}
                     and isinstance(event["title"], str) and event["title"].strip() and watched and stored)
            valid = valid and all(event[name] is None or isinstance(event[name], str)
                                  for name in ("author_id", "author_name"))
            seconds = event["seconds"]
            valid = valid and (seconds is None or type(seconds) in (int, float) and math.isfinite(seconds) and 0 <= seconds <= 86400)
            if not valid or (event["source"] != "takeout" and datetime.fromisoformat(stored) < cutoff):
                excluded += 1
                continue
            event.update(watched_at=watched, stored_at=stored)
            for name in ("author_id", "author_name"):
                event[name] = (event[name] or "")[:200]
            accepted.append(event)
        return {"total": total, "eligible": len(accepted), "excluded": excluded, "events": accepted}
    finally:
        connection.close()

