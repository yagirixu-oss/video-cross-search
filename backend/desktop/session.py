"""ブラウザへ渡す一回限りの起動券と、ローカルAPIのセッション。"""
import secrets
import threading
import time
from collections import OrderedDict

from starlette.responses import JSONResponse
from .eventlog import record


class Sessions:
    def __init__(self, origin, profile_id, clock=time.monotonic):
        self.origin = origin
        self.host = origin.removeprefix("http://")
        self.profile_id = profile_id
        self.clock = clock
        self.tickets = OrderedDict()
        self.sessions = OrderedDict()
        self.lock = threading.RLock()
        self.control_secret = secrets.token_urlsafe(32)

    def launch_ticket(self):
        with self.lock:
            now = self.clock()
            self.tickets = OrderedDict((key, expiry) for key, expiry in self.tickets.items() if expiry > now)
            token = secrets.token_urlsafe(32)
            self.tickets[token] = now + 120
            while len(self.tickets) > 32:
                self.tickets.popitem(last=False)
            return token

    def exchange(self, ticket):
        with self.lock:
            expiry = self.tickets.pop(ticket, 0)
            if expiry <= self.clock():
                return None
            session, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
            self.sessions[session] = csrf
            while len(self.sessions) > 64:
                self.sessions.popitem(last=False)
            return session, csrf

    def authenticate(self, cookie):
        with self.lock:
            return self.sessions.get(cookie or "")


def failure(status, code, message):
    return JSONResponse({"error": {"code": code, "message": message, "retryable": False}},
                        status_code=status, headers={"Cache-Control": "no-store"})


class LocalAccessMiddleware:
    """Host・Origin・起動セッションをASGI境界で確認する。"""

    def __init__(self, app, sessions):
        self.app = app
        self.sessions = sessions

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = {k.decode().lower(): v.decode() for k, v in scope["headers"]}
        path, method = scope["path"], scope["method"]
        error = None
        player_paths = {"/ui/desktop/player-frame.html", "/ui/desktop/player-frame.js", "/ui/desktop/player-frame.css"}
        local_player_host = "localhost:" + self.sessions.host.rsplit(":", 1)[1]
        player_resource = path in player_paths and method == "GET"
        alias_resource = player_resource and headers.get("host") == local_player_host
        if headers.get("host") != self.sessions.host and not alias_resource:
            error = failure(403, "invalid_host", "起動したアプリのアドレスから開いてください。")
        elif headers.get("origin") not in (None, self.sessions.origin) and not (
                alias_resource and headers.get("origin") == "http://" + local_player_host):
            error = failure(403, "invalid_origin", "別のサイトからの操作は受け付けません。")
        elif path.startswith("/api/"):
            from http.cookies import SimpleCookie
            cookies = SimpleCookie()
            try:
                cookies.load(headers.get("cookie", ""))
                cookie = cookies.get("vcs_session")
                csrf = self.sessions.authenticate(cookie.value if cookie else None)
            except Exception:
                csrf = None
            is_exchange = path == "/api/session" and method == "POST"
            is_control = path == "/api/launcher/open" and method == "POST"
            if is_control:
                expected = "Bearer " + self.sessions.control_secret
                if not secrets.compare_digest(headers.get("authorization", ""), expected):
                    error = failure(401, "launcher_denied", "起動用の許可がありません。")
            elif is_exchange:
                if headers.get("origin") != self.sessions.origin:
                    error = failure(403, "invalid_origin", "起動した画面から操作してください。")
            elif not csrf:
                error = failure(401, "session_expired", "起動用ファイルからアプリを開き直してください。")
            elif method not in ("GET", "HEAD", "OPTIONS") and (
                headers.get("origin") != self.sessions.origin
                or not secrets.compare_digest(headers.get("x-csrf-token", ""), csrf)
            ):
                error = failure(403, "csrf_failed", "画面を再読み込みしてから操作してください。")
            if not error and csrf:
                scope.setdefault("state", {})["desktop_owner"] = self.sessions.profile_id
                scope["state"]["csrf_token"] = csrf
        if error is not None:
            record("api", "request_rejected", secrets.token_hex(8))
            return await error(scope, receive, send)

        async def guarded_send(message):
            if message["type"] == "http.response.start":
                if message["status"] >= 400 and path.startswith("/api/"):
                    record("api", "http_" + str(message["status"]), secrets.token_hex(8))
                values = list(message.get("headers", []))
                values.extend([
                    (b"cache-control", b"no-store"),
                    (b"x-content-type-options", b"nosniff"),
                    (b"referrer-policy", b"strict-origin-when-cross-origin"),
                    (b"content-security-policy", (
                        "default-src 'self'; script-src 'self' https://www.youtube.com https://s.ytimg.com; "
                        "style-src 'self'; img-src 'self' https: data:; connect-src 'self'; "
                        f"frame-src 'self' http://{local_player_host} https://www.youtube.com https://www.youtube-nocookie.com https://embed.nicovideo.jp; "
                        "object-src 'none'; base-uri 'self'; "
                        + (f"frame-ancestors {self.sessions.origin}; " if player_resource else "frame-ancestors 'none'; ")
                        + "form-action 'self'"
                    ).encode()),
                ])
                if not player_resource:
                    values.append((b"x-frame-options", b"DENY"))
                message["headers"] = values
            await send(message)
        await self.app(scope, receive, guarded_send)

