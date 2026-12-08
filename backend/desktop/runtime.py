"""起動中だけ存在する接続・キー・セッションを組み立てる。"""
import asyncio

from app.metadata import MetadataService
from app.genres import GenreCatalog
from app.pagination import CursorCodec
from .credentials import CredentialError, CredentialStore
from .database import Database, utc_now
from .history import DesktopHistory
from .library import LibraryRepository
from .recommendations import RecommendationService
from .quota import QuotaTracker
from .session import Sessions


class DesktopRuntime:
    def __init__(self, paths, origin, credentials=None, on_quit=None):
        paths.prepare()
        self.paths = paths
        self.database = Database(paths.database)
        self.database.initialize()
        self.database.prune_backup()
        self.profile_id = self.database.profile_id()
        self.history = DesktopHistory(self.database, paths.backup)
        self.library = LibraryRepository(self.database)
        self.history.read(self.profile_id)
        self.library.store([])
        with self.database.connect(write=True) as connection:
            connection.execute("DELETE FROM recommendation_batches WHERE expires_at<=?", (utc_now(),))
            connection.execute("DELETE FROM popular_pools WHERE expires_at<=?", (utc_now(),))
            connection.execute("DELETE FROM popular_rotations WHERE condition_key NOT IN (SELECT condition_hash FROM recommendation_batches WHERE mode='popular')")
        self.quota = QuotaTracker(self.database)
        self.home = None
        self.sessions = Sessions(origin, self.profile_id)
        self.credentials = credentials if credentials is not None else CredentialStore()
        self.credential_error = None
        self.youtube_key = ""
        try:
            self.youtube_key = self.credentials.get()
        except CredentialError as exc:
            self.credential_error = str(exc)
        self.on_quit = on_quit
        self.key_lock = asyncio.Lock()
        self.key_generation = 0
        self.recording_generation = 0
        self.migrations = {}

    def connect_search(self, search):
        search.missing_key_message = "設定画面でYouTube APIキーを登録すると、YouTubeも利用できます。"
        search.before_fetch = self.quota.reserve
        search.on_quota_exceeded = self.quota.quota_exceeded
        search.check_fetch = self.quota.check
        search.on_block = self.quota.block
        self.home = RecommendationService(self, search)

    def replace_key(self, application, value):
        """保存が成功した後にだけ呼び、古いキーのキャッシュを引き継がない。"""
        self.youtube_key = value
        self.credential_error = None
        self.key_generation += 1
        current = application.state.search_service
        current._youtube_key = value
        current._metadata = MetadataService(current.client, value)
        current.genres = GenreCatalog(current.client, value)
        current._cache.clear()
        current._cursors = CursorCodec()
        application.state.personal_search.forget(self.profile_id)
        with self.database.connect(write=True) as connection:
            self.database.invalidate(connection, purge=True)
            connection.execute("DELETE FROM recommendation_batches")
            connection.execute("DELETE FROM popular_pools WHERE provider='youtube'")
            connection.execute("DELETE FROM popular_rotations")

