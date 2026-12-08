"""配布版DBの版管理と、短いトランザクションの共通処理。"""
import json
import secrets
import sqlite3
import time
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

SCHEMA_VERSION = 5
DEFAULT_SETTINGS = {
    "onboarding_complete": False,
    "record_open": True,
    "record_playback": False,
    "recommendations": False,
    "personalized_search": False,
    "default_video_action": "internal",
    "youtube_search_daily_limit": 100,
}

POPULAR_SCHEMA = (
    """CREATE TABLE provider_blocks (
        provider TEXT NOT NULL, operation TEXT NOT NULL, reason TEXT NOT NULL,
        blocked_until TEXT NOT NULL, PRIMARY KEY(provider, operation, reason))""",
    """CREATE TABLE popular_pools (
        condition_key TEXT PRIMARY KEY, provider TEXT NOT NULL, genre TEXT NOT NULL,
        method_version TEXT NOT NULL, payload TEXT NOT NULL,
        fetched_at TEXT NOT NULL, expires_at TEXT NOT NULL)""",
    """CREATE TABLE popular_rotations (
        condition_key TEXT PRIMARY KEY, payload TEXT NOT NULL, revision INTEGER NOT NULL)""",
)

SCHEMA = (
    """CREATE TABLE schema_migrations (
        version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)""",
    """CREATE TABLE local_profile (
        profile_id TEXT PRIMARY KEY, created_at TEXT NOT NULL,
        preference_generation INTEGER NOT NULL DEFAULT 0,
        history_generation INTEGER NOT NULL DEFAULT 0,
        home_reset_generation INTEGER NOT NULL DEFAULT 0)""",
    """CREATE TABLE settings (
        name TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT NOT NULL)""",
    """CREATE TABLE history_events (
        event_id INTEGER PRIMARY KEY, profile_id TEXT NOT NULL, video_id TEXT NOT NULL,
        platform TEXT NOT NULL, title TEXT NOT NULL, author_id TEXT NOT NULL,
        author_name TEXT NOT NULL, watched_at TEXT NOT NULL, source TEXT NOT NULL,
        seconds REAL, stored_at TEXT NOT NULL, action_id TEXT, metadata_expires_at TEXT,
        UNIQUE(profile_id, video_id, watched_at, source),
        FOREIGN KEY(profile_id) REFERENCES local_profile(profile_id))""",
    "CREATE INDEX history_time ON history_events(profile_id, watched_at DESC)",
    """CREATE TABLE library_items (
        profile_id TEXT NOT NULL, video_id TEXT NOT NULL,
        liked_at TEXT, saved_at TEXT, updated_at TEXT NOT NULL, revision INTEGER NOT NULL,
        PRIMARY KEY(profile_id, video_id),
        FOREIGN KEY(profile_id) REFERENCES local_profile(profile_id))""",
    """CREATE TABLE video_metadata (
        video_id TEXT PRIMARY KEY, payload TEXT NOT NULL, provenance TEXT NOT NULL,
        fetched_at TEXT NOT NULL, expires_at TEXT NOT NULL, availability TEXT NOT NULL)""",
    """CREATE TABLE imported_history_metadata (
        event_id INTEGER PRIMARY KEY REFERENCES history_events(event_id) ON DELETE CASCADE,
        title TEXT NOT NULL, author_name TEXT NOT NULL, imported_at TEXT NOT NULL)""",
    """CREATE TABLE recommendation_batches (
        batch_id TEXT PRIMARY KEY, condition_hash TEXT NOT NULL, payload TEXT NOT NULL,
        fetched_at TEXT NOT NULL, ranked_at TEXT NOT NULL,
        generation INTEGER NOT NULL, mode TEXT NOT NULL, expires_at TEXT NOT NULL)""",
    """CREATE TABLE recommendation_items (
        batch_id TEXT NOT NULL REFERENCES recommendation_batches(batch_id) ON DELETE CASCADE,
        video_id TEXT NOT NULL, rank INTEGER NOT NULL, reason TEXT,
        PRIMARY KEY(batch_id, video_id))""",
    """CREATE TABLE api_usage (
        day TEXT NOT NULL, provider TEXT NOT NULL, purpose TEXT NOT NULL,
        requests INTEGER NOT NULL DEFAULT 0, cooldown_until TEXT,
        PRIMARY KEY(day, provider, purpose))""",
) + POPULAR_SCHEMA


def utc_now():
    return datetime.now(timezone.utc).isoformat()


class Database:
    """SQLの接続・版確認を統一し、不完全な移行を正常起動にしない。"""

    def __init__(self, path: Path):
        self.path = path

    @contextmanager
    def connect(self, *, write=False):
        connection = sqlite3.connect(self.path, timeout=5)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA trusted_schema=OFF")
        try:
            if write:
                connection.execute("BEGIN IMMEDIATE")
            with connection:
                yield connection
        finally:
            connection.close()

    def initialize(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as connection:
            previous_version = connection.execute("PRAGMA user_version").fetchone()[0]
            if 0 < previous_version < SCHEMA_VERSION:
                # 版更新前にSQLiteの整合したコピーを作る。旧版の原本取り込みとは別。
                with closing(sqlite3.connect(self.path.with_name("migration-backup.sqlite3"))) as backup:
                    connection.backup(backup)
        with self.connect(write=True) as connection:
            version = connection.execute("PRAGMA user_version").fetchone()[0]
            if version > SCHEMA_VERSION:
                raise RuntimeError("このデータは新しい版で保存されています。新しいアプリを起動してください。")
            if version == SCHEMA_VERSION:
                self.profile_id(connection)
                return
            if version == 1:
                connection.execute("ALTER TABLE history_events ADD COLUMN metadata_expires_at TEXT")
                for row in connection.execute("SELECT event_id,stored_at FROM history_events WHERE source!='takeout'").fetchall():
                    expiry = datetime.fromisoformat(row["stored_at"]) + timedelta(days=30)
                    connection.execute("UPDATE history_events SET metadata_expires_at=? WHERE event_id=?",
                                       (expiry.isoformat(), row["event_id"]))
                connection.execute("INSERT INTO schema_migrations VALUES (?,?)", (2, utc_now()))
                version = 2
            if version == 2:
                connection.execute("ALTER TABLE local_profile ADD COLUMN home_reset_generation INTEGER NOT NULL DEFAULT 0")
                connection.execute("INSERT INTO schema_migrations VALUES (?,?)", (3, utc_now()))
                version = 3
            if version == 3:
                connection.execute("INSERT OR IGNORE INTO settings VALUES (?,?,?)",
                                   ("default_video_action", json.dumps("internal"), utc_now()))
                connection.execute("INSERT INTO schema_migrations VALUES (?,?)", (4, utc_now()))
                version = 4
            if version == 4:
                for statement in POPULAR_SCHEMA:
                    connection.execute(statement)
                connection.execute("INSERT OR IGNORE INTO settings VALUES (?,?,?)",
                                   ("youtube_search_daily_limit", "100", utc_now()))
                # 旧方式の人気検索だけを破棄。本人の好み・使用数は保持する。
                connection.execute("DELETE FROM recommendation_batches WHERE mode='popular'")
                connection.execute("INSERT INTO schema_migrations VALUES (?,?)", (5, utc_now()))
                connection.execute("PRAGMA user_version=5")
                return
            # 初期版は空のDBだけを作る。旧DBを誤って上書きしない。
            tables = connection.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            if tables:
                raise RuntimeError("既存DBの形式が異なります。旧版の履歴は移行画面から取り込んでください。")
            for statement in SCHEMA:
                connection.execute(statement)
            now = utc_now()
            connection.execute("INSERT INTO local_profile(profile_id, created_at) VALUES (?, ?)",
                               (secrets.token_hex(32), now))
            connection.executemany("INSERT INTO settings VALUES (?, ?, ?)",
                                   [(key, json.dumps(value), now) for key, value in DEFAULT_SETTINGS.items()])
            connection.execute("INSERT INTO schema_migrations VALUES (?, ?)", (SCHEMA_VERSION, now))
            connection.execute(f"PRAGMA user_version={SCHEMA_VERSION}")

    def prune_backup(self):
        """復旧コピーにも期限を適用し、期限切れのAPI情報を保持しない。"""
        path = self.path.with_name("migration-backup.sqlite3")
        if not path.exists():
            return
        expired = path.stat().st_mtime <= time.time() - 30 * 86400
        connection = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
        try:
            connection.execute("PRAGMA trusted_schema=OFF")
            oldest = connection.execute("SELECT MIN(expires_at) FROM video_metadata").fetchone()[0]
            expired = expired or bool(oldest and oldest <= utc_now())
        finally:
            connection.close()
        if expired:
            path.unlink()

    def profile_id(self, connection=None):
        if connection is None:
            with self.connect() as current:
                return self.profile_id(current)
        rows = connection.execute("SELECT profile_id FROM local_profile").fetchall()
        if len(rows) != 1:
            raise RuntimeError("個人データの所有者情報を確認できません。")
        return rows[0][0]

    def settings(self):
        with self.connect() as connection:
            return {row["name"]: json.loads(row["value"])
                    for row in connection.execute("SELECT name,value FROM settings")}

    def update_settings(self, values):
        def valid(key, value):
            if key == "default_video_action":
                return isinstance(value, str) and value in {"internal", "external"}
            if key == "youtube_search_daily_limit":
                return type(value) is int and 1 <= value <= 1_000_000
            return key in DEFAULT_SETTINGS and type(value) is bool
        if any(not valid(key, value) for key, value in values.items()):
            raise ValueError("設定名または値が不正です。")
        with self.connect(write=True) as connection:
            changed = False
            recommendation_changed = False
            for key, value in values.items():
                old = connection.execute("SELECT value FROM settings WHERE name=?", (key,)).fetchone()
                if old and json.loads(old[0]) == value:
                    continue
                connection.execute("UPDATE settings SET value=?,updated_at=? WHERE name=?",
                                   (json.dumps(value), utc_now(), key))
                changed |= key not in {"default_video_action", "youtube_search_daily_limit"}
                recommendation_changed |= key == "recommendations"
            if changed:
                self.invalidate(connection, purge=recommendation_changed)
        return self.settings()

    @staticmethod
    def invalidate(connection, *, history=False, purge=False):
        connection.execute("UPDATE local_profile SET preference_generation=preference_generation+1")
        if history:
            connection.execute("UPDATE local_profile SET history_generation=history_generation+1")
        if purge:
            # 追加された履歴と、削除・反映設定の変更を区別する。
            # 閲覧中のホームを破棄する必要があるときだけ、この番号を進める。
            connection.execute("UPDATE local_profile SET home_reset_generation=home_reset_generation+1")
            connection.execute("DELETE FROM recommendation_batches WHERE mode='personalized'")

    def generation(self):
        with self.connect() as connection:
            row = connection.execute("SELECT preference_generation,history_generation FROM local_profile").fetchone()
            return tuple(row)

    def home_reset_generation(self):
        with self.connect() as connection:
            return connection.execute("SELECT home_reset_generation FROM local_profile").fetchone()[0]

