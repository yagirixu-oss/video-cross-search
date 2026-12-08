"""共通ジャンルを元サイトの分類へ対応付ける。独自の分類推測はしない。"""
import asyncio
import time
from typing import Literal

import httpx

Genre = Literal["all", "music", "game"]
NICO_GENRES = {"music": "音楽・サウンド", "game": "ゲーム"}
LABELS = {"all": "すべて", "music": "音楽", "game": "ゲーム"}


class GenreLookupError(ValueError):
    pass


class GenreCatalog:
    def __init__(self, client, key):
        self.client = client
        self.key = key
        self.youtube = {}
        self.expires = 0.0
        self.lock = asyncio.Lock()

    def accept(self, payload):
        mapping = {}
        for item in payload.get("items", []):
            if not isinstance(item, dict) or not isinstance(item.get("snippet"), dict):
                continue
            name = item["snippet"].get("title")
            kind = {"Music": "music", "Gaming": "game"}.get(name)
            identifier = item.get("id")
            if kind and isinstance(identifier, str) and identifier.isdigit():
                mapping[kind] = identifier
        self.youtube = mapping
        self.expires = time.monotonic() + 86400

    async def youtube_id(self, genre):
        if genre == "all":
            return None
        async with self.lock:
            if self.expires <= time.monotonic():
                try:
                    response = await self.client.get("https://www.googleapis.com/youtube/v3/videoCategories",
                        params={"part": "snippet", "regionCode": "JP", "hl": "en"},
                        headers={"X-Goog-Api-Key": self.key}, timeout=5)
                    response.raise_for_status()
                    payload = response.json()
                    if not isinstance(payload, dict) or not isinstance(payload.get("items"), list):
                        raise ValueError
                    self.accept(payload)
                except (httpx.HTTPError, ValueError, TypeError):
                    raise GenreLookupError("YouTubeのジャンル一覧を確認できませんでした。再試行してください。") from None
            if genre not in self.youtube:
                raise GenreLookupError("指定したYouTubeジャンルを確認できませんでした。")
            return self.youtube[genre]

    def common(self, platform, native):
        mapping = self.youtube if platform == "youtube" else NICO_GENRES
        return next((kind for kind, value in mapping.items() if value == native), None)

