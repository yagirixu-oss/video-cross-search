"""ダブルクリックでローカルサーバーと既定ブラウザを起動する。"""
import argparse
import asyncio
import ctypes
import json
import os
import socket
import subprocess
import sys
import time
import webbrowser
from pathlib import Path

import httpx
import uvicorn

from .paths import AppPaths
from .runtime import DesktopRuntime
from .eventlog import configure, record


class InstanceLock:
    """OSが解放するファイルロックを使い、終了済みPIDとの取り違えを防ぐ。"""

    def __init__(self, path):
        self.path = path
        self.stream = None

    def acquire(self):
        self.stream = self.path.open("a+b")
        if self.path.stat().st_size == 0:
            self.stream.write(b"0")
            self.stream.flush()
        self.stream.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(self.stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            self.stream.close()
            self.stream = None
            return False

    def close(self):
        if self.stream:
            self.stream.close()
            self.stream = None


def reserve_socket(preferred=8000):
    """空き確認だけで終えず、確保したソケットをサーバーへ引き渡す。"""
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    if os.name == "nt":
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    try:
        try:
            listener.bind(("127.0.0.1", preferred))
        except OSError:
            if not preferred:
                raise
            listener.bind(("127.0.0.1", 0))
        listener.listen(128)
        listener.setblocking(False)
        return listener
    except BaseException:
        listener.close()
        raise


def open_existing(control_file, *, browser=True):
    """本人だけが読める制御ファイルから、起動中アプリの新しい画面を開く。"""
    for _ in range(30):
        try:
            state = json.loads(control_file.read_text(encoding="utf-8"))
            port = state["port"]
            if type(port) is not int or not 1 <= port <= 65535:
                raise ValueError
            origin = f"http://127.0.0.1:{port}"
            with httpx.Client(trust_env=False, timeout=2) as client:
                response = client.post(origin + "/api/launcher/open",
                    headers={"Authorization": "Bearer " + state["control_secret"]})
                response.raise_for_status()
                ticket = response.json()["ticket"]
            if browser:
                webbrowser.open(origin + "/#launch=" + ticket)
            return True
        except (OSError, ValueError, KeyError, httpx.HTTPError):
            time.sleep(0.1)
    return False


def show_error(message):
    """配布版は端末がなくても失敗理由を確認できるようにする。"""
    if sys.platform == "win32":
        ctypes.windll.user32.MessageBoxW(None, message, "Video Cross Search", 0x10)
    elif sys.platform == "darwin":
        subprocess.run(["osascript", "-e", 'on run argv\ndisplay dialog (item 1 of argv) with title "Video Cross Search" buttons {"OK"} default button "OK"\nend run', message],
                       capture_output=True, check=False)
    elif sys.stderr:
        print(message, file=sys.stderr)


async def serve(runtime, listener, control_file, browser):
    from app.main import create_app
    app = create_app(desktop_runtime=runtime)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=listener.getsockname()[1],
                                          log_config=None, access_log=False, log_level="warning"))
    runtime.on_quit = lambda: setattr(server, "should_exit", True)
    task = asyncio.create_task(server.serve(sockets=[listener]))
    try:
        for _ in range(200):
            if task.done():
                await task
                raise RuntimeError("サーバーを起動できませんでした。")
            if server.started:
                break
            await asyncio.sleep(0.05)
        else:
            raise RuntimeError("起動準備が時間内に完了しませんでした。")
        temporary = control_file.with_suffix(".tmp")
        temporary.write_text(json.dumps({"port": listener.getsockname()[1],
                                          "control_secret": runtime.sessions.control_secret}), encoding="utf-8")
        temporary.replace(control_file)
        if browser:
            ticket = runtime.sessions.launch_ticket()
            webbrowser.open(runtime.sessions.origin + "/#launch=" + ticket)
        record("application", "started")
        await task
    finally:
        server.should_exit = True
        if not task.done():
            await task
        control_file.unlink(missing_ok=True)
        record("application", "stopped")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Video Cross Search launcher")
    parser.add_argument("--data-dir", type=Path, help="開発・検証用の独立した保存先")
    parser.add_argument("--no-browser", action="store_true", help="自動確認用。通常は指定しない")
    parser.add_argument("--port", type=int, default=8000, help="優先するローカルポート")
    args = parser.parse_args(argv)
    lock, listener = None, None
    try:
        paths = AppPaths.discover(args.data_dir)
        paths.prepare()
        configure(paths.data)
        lock = InstanceLock(paths.data / "instance.lock")
        control = paths.data / "instance.json"
        if not lock.acquire():
            if not open_existing(control, browser=not args.no_browser):
                raise RuntimeError("別の起動処理が進行中です。少し待って開き直してください。")
            return 0
        listener = reserve_socket(args.port)
        origin = f"http://127.0.0.1:{listener.getsockname()[1]}"
        runtime = DesktopRuntime(paths, origin)
        asyncio.run(serve(runtime, listener, control, not args.no_browser))
        return 0
    except Exception as error:
        record("application", "startup_failed")
        # 生の例外や外部URLを利用者向けログに書かない。
        message = str(error) if isinstance(error, RuntimeError) else "起動できませんでした。保存先の権限と配布ファイルを確認してください。"
        if args.no_browser:
            if sys.stderr:
                print(message, file=sys.stderr)
        else:
            show_error(message)
        return 1
    finally:
        if listener:
            listener.close()
        if lock:
            lock.close()


if __name__ == "__main__":
    raise SystemExit(main())

