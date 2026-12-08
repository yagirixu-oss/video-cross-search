"""配布版の初回設定・キー管理・旧版移行のHTTP窓口。"""
import asyncio
import secrets
import sqlite3
import tempfile
import time
from pathlib import Path
from typing import Literal

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, ConfigDict, Field, SecretStr, StrictBool, StrictInt
from starlette.responses import JSONResponse

from . import VERSION
from .credentials import CredentialError
from .database import utc_now
from .migration import MAX_LEGACY_BYTES, inspect_legacy
from .session import LocalAccessMiddleware
from .migration import VIDEO_ID
from app.genres import LABELS, Genre
from app.search import SearchTarget


class SettingsChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    onboarding_complete: StrictBool | None = None
    record_open: StrictBool | None = None
    record_playback: StrictBool | None = None
    recommendations: StrictBool | None = None
    personalized_search: StrictBool | None = None
    default_video_action: Literal["internal", "external"] | None = None
    youtube_search_daily_limit: StrictInt | None = Field(default=None, ge=1, le=1_000_000)


class KeyChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: SecretStr = Field(min_length=10, max_length=256)


class LaunchExchange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    token: str = Field(min_length=20, max_length=100)


class LibraryChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    liked: StrictBool | None = None
    saved: StrictBool | None = None
    expected_revision: int = Field(default=0, ge=0)


class HomeRefresh(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target: SearchTarget = "all"
    genre: Genre = "all"
    mode: Literal["auto", "manual"] = "auto"
    feed: Literal["auto", "popular", "personalized"] = "auto"


async def limited_body(request, limit):
    content = bytearray()
    async for chunk in request.stream():
        content.extend(chunk)
        if len(content) > limit:
            raise HTTPException(413, "ファイルが大きすぎます。指定の上限を確認してください。")
    return bytes(content)


def install_desktop(application, runtime):
    """既存の検索・再生APIへ、配布版の保護と設定APIを加える。"""
    application.state.desktop = runtime
    application.add_middleware(LocalAccessMiddleware, sessions=runtime.sessions)
    router = APIRouter()

    def version_info():
        from app.main import asset_version
        return {"app_version": VERSION, "asset_version": asset_version(True)}

    @application.exception_handler(RequestValidationError)
    async def invalid_input(request, error):
        # Pydanticの生入力にはキーが含まれ得る。入力値そのものを応答へ戻さない。
        return JSONResponse({"error": {"code": "invalid_input", "message": "入力の形式を確認してください。",
                                       "retryable": False}}, status_code=422)

    @application.exception_handler(CredentialError)
    async def vault_error(request, error):
        return JSONResponse({"error": {"code": "credential_store_error", "message": str(error),
                                       "retryable": True}}, status_code=503)

    @application.exception_handler(sqlite3.Error)
    async def database_error(request, error):
        return JSONResponse({"error": {"code": "database_error", "message": "個人データの保存・読込に失敗しました。",
                                       "retryable": True}}, status_code=503)

    @router.post("/api/session")
    def exchange(payload: LaunchExchange):
        result = runtime.sessions.exchange(payload.token)
        if result is None:
            raise HTTPException(401, "起動用ファイルからアプリを開き直してください。")
        session, csrf = result
        response = JSONResponse({"csrf_token": csrf, **version_info()})
        response.set_cookie("vcs_session", session, httponly=True, samesite="strict", path="/")
        return response

    @router.get("/api/session")
    def current_session(request: Request):
        return {"csrf_token": request.state.csrf_token, **version_info()}

    @router.post("/api/launcher/open")
    def reopen():
        return {"ticket": runtime.sessions.launch_ticket()}

    @router.get("/api/settings")
    def settings():
        return {"settings": runtime.database.settings(), "youtube_configured": bool(runtime.youtube_key),
                "credential_error": runtime.credential_error, "app_version": VERSION,
                "data_directory": str(runtime.paths.data), "generation": runtime.database.generation()[0],
                "home_reset_generation": runtime.database.home_reset_generation()}

    @router.patch("/api/settings")
    def change_settings(payload: SettingsChange, request: Request):
        values = payload.model_dump(exclude_unset=True)
        if any(value is None for value in values.values()):
            raise HTTPException(422, "設定の値を指定してください。")
        previous = runtime.database.settings()
        result = runtime.database.update_settings(values)
        if previous["record_playback"] != result["record_playback"]:
            runtime.recording_generation += 1
        if previous["personalized_search"] and not result["personalized_search"]:
            request.app.state.personal_search.forget(runtime.profile_id)
        return {"settings": result, "generation": runtime.database.generation()[0]}

    @router.get("/api/usage")
    def usage():
        return runtime.quota.status(bool(runtime.youtube_key))

    @router.put("/api/settings/youtube-key")
    async def set_key(payload: KeyChange, request: Request):
        value = payload.key.get_secret_value().strip()
        if not value or any(char.isspace() for char in value):
            raise HTTPException(422, "APIキーの入力を確認してください。")
        async with runtime.key_lock:
            client = request.app.state.search_service.client
            try:
                response = await client.get("https://www.googleapis.com/youtube/v3/videoCategories",
                    params={"part": "snippet", "regionCode": "JP", "hl": "en"},
                    headers={"X-Goog-Api-Key": value}, timeout=8)
                response.raise_for_status()
                data = response.json()
                if not isinstance(data, dict) or not isinstance(data.get("items"), list) or not data["items"]:
                    raise ValueError
            except (httpx.HTTPError, ValueError, TypeError):
                raise HTTPException(422, "接続を確認できません。APIキー・APIの有効化・利用制限・通信状態を確認してください。") from None
            async with request.app.state.search_service._locks["youtube"]:
                await asyncio.to_thread(runtime.credentials.set, value)
                runtime.replace_key(request.app, value)
                request.app.state.search_service.genres.accept(data)
            return {"youtube_configured": True}

    @router.delete("/api/settings/youtube-key")
    async def delete_key(request: Request):
        async with runtime.key_lock:
            async with request.app.state.search_service._locks["youtube"]:
                await asyncio.to_thread(runtime.credentials.delete)
                runtime.replace_key(request.app, "")
            return {"youtube_configured": False}

    @router.post("/api/migration/legacy")
    async def migrate(request: Request):
        if runtime.database.settings().get("legacy_migrated"):
            raise HTTPException(409, "旧版からの移行は完了しています。")
        if request.headers.get("content-type", "").split(";")[0] == "application/json":
            import json
            try:
                payload = json.loads(await limited_body(request, 1024))
                context = runtime.migrations.pop(payload.get("ticket", ""), None)
            except (ValueError, AttributeError):
                context = None
            if not context or context["expires"] < time.monotonic():
                raise HTTPException(410, "移行の確認期限が切れました。ファイルをもう一度選んでください。")
            # 読み取り・書き込みの直列化により、二重確定でも重複しない。
            with runtime.database.connect(write=True) as connection:
                already = connection.execute("SELECT value FROM settings WHERE name='legacy_migrated'").fetchone()
                if already:
                    raise HTTPException(409, "旧版からの移行は完了しています。")
                result = runtime.history._insert(connection, runtime.profile_id, context["events"], preserve_stored=True)
                connection.execute("INSERT INTO settings VALUES ('legacy_migrated','true',?)", (utc_now(),))
            return {**result, "migrated": True}
        content = await limited_body(request, MAX_LEGACY_BYTES)
        temp_path = None
        try:
            with tempfile.NamedTemporaryFile(dir=runtime.paths.data, suffix=".sqlite3", delete=False) as stream:
                stream.write(content)
                temp_path = Path(stream.name)
            result = await asyncio.to_thread(inspect_legacy, temp_path, request.headers.get("x-legacy-token", ""))
        except (ValueError, sqlite3.Error, OSError) as exc:
            message = str(exc) if isinstance(exc, ValueError) else "旧DBを読み取れません。旧アプリを終了し、履歴DBを確認してください。"
            raise HTTPException(422, message) from None
        finally:
            if temp_path is not None:
                temp_path.unlink(missing_ok=True)
        ticket = secrets.token_urlsafe(32)
        runtime.migrations.clear()
        runtime.migrations[ticket] = {"events": result.pop("events"), "expires": time.monotonic() + 120}
        return {**result, "ticket": ticket}

    @router.get("/api/genres")
    def genres():
        return {"items": [{"id": key, "label": label} for key, label in LABELS.items()]}

    @router.get("/api/library")
    async def library(request: Request, kind: Literal["liked", "saved"], page: str | None = None):
        data = runtime.library.list(kind, page)
        if data["unavailable_metadata"]:
            await runtime.library.refresh_missing(data["unavailable_metadata"], request.app.state.search_service)
        return runtime.library.list(kind, page)

    @router.get("/api/home")
    def home(target: SearchTarget = "all", genre: Genre = "all", page: str | None = None,
             feed: Literal["auto", "popular", "personalized"] = "auto"):
        return runtime.home.get(target, genre, page, feed)

    @router.post("/api/home/refresh")
    async def refresh_home(payload: HomeRefresh, request: Request):
        async def watch_disconnect():
            while not await request.is_disconnected():
                await asyncio.sleep(0.2)
        work = asyncio.create_task(runtime.home.refresh(**payload.model_dump()))
        disconnected = asyncio.create_task(watch_disconnect())
        try:
            done, _ = await asyncio.wait([work, disconnected], return_when=asyncio.FIRST_COMPLETED)
            if work in done:
                return await work
            work.cancel()
            await asyncio.gather(work, return_exceptions=True)
            return JSONResponse({"stopped": True}, status_code=499)
        finally:
            disconnected.cancel()
            if not work.done():
                work.cancel()
            await asyncio.gather(work, disconnected, return_exceptions=True)

    @router.put("/api/library/{platform}/{video_id}")
    def library_update(platform: Literal["youtube", "niconico"], video_id: str, payload: LibraryChange):
        identifier = platform + ":" + video_id
        if not VIDEO_ID.fullmatch(identifier) or payload.liked is None and payload.saved is None:
            raise HTTPException(422, "動画と登録状態を指定してください。")
        return runtime.library.set(identifier, **payload.model_dump())

    @router.post("/api/app/quit")
    async def quit_app():
        if runtime.on_quit is not None:
            asyncio.get_running_loop().call_later(0.3, runtime.on_quit)
        return {"stopping": True}

    application.include_router(router)

