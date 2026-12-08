"""配布物を別プロセスで起動し、専用データで再起動・単一起動・終了を確認。"""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time

import httpx


def wait_ready(process, directory):
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError("配布物が準備前に終了しました。")
        try:
            state = json.loads((directory / "instance.json").read_text(encoding="utf-8"))
            origin = "http://127.0.0.1:" + str(state["port"])
            with httpx.Client(base_url=origin, trust_env=False, timeout=2) as client:
                assert client.get("/health").json()["status"] == "ok"
            return state, origin
        except (OSError, ValueError, httpx.HTTPError):
            time.sleep(0.1)
    raise RuntimeError("配布物の起動確認が時間切れです。")


def check(executable):
    with tempfile.TemporaryDirectory(prefix="vcs-smoke-") as temporary:
        directory = Path(temporary)
        arguments = [str(executable), "--data-dir", str(directory), "--port", "0", "--no-browser"]
        previous_port = None
        for restart in range(2):
            process = subprocess.Popen(arguments, creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
            try:
                state, origin = wait_ready(process, directory)
                with httpx.Client(base_url=origin, trust_env=False, timeout=8) as client:
                    assert client.get("/api/history").status_code == 401
                    ticket = client.post("/api/launcher/open", headers={"Authorization": "Bearer " + state["control_secret"]}).json()["ticket"]
                    session = client.post("/api/session", headers={"Origin": origin}, json={"token": ticket})
                    session.raise_for_status()
                    headers = {"Origin": origin, "X-CSRF-Token": session.json()["csrf_token"]}
                    assert "asset_version" in session.json()
                    assert client.get("/").status_code == 200
                    assert client.get("/ui/desktop/main.js").status_code == 200
                    assert client.get("/ui/desktop/usage.js").status_code == 200
                    assert "youtube_search" in client.get("/api/usage").json()
                    player_origin = "http://localhost:" + str(state["port"])
                    assert client.get(player_origin + "/ui/desktop/player-frame.html").status_code == 200
                    assert client.get(player_origin + "/ui/desktop/player-frame.js").status_code == 200
                    assert client.get(player_origin + "/api/settings").status_code == 403
                    settings = client.get("/api/settings").json()
                    if restart:
                        assert settings["settings"]["onboarding_complete"]
                        assert settings["settings"]["default_video_action"] == "external"
                        assert settings["settings"]["youtube_search_daily_limit"] == 123
                    else:
                        assert not settings["settings"]["onboarding_complete"]
                        assert settings["settings"]["default_video_action"] == "internal"
                        client.patch("/api/settings", headers=headers, json={
                            "onboarding_complete": True, "default_video_action": "external", "youtube_search_daily_limit": 123
                        }).raise_for_status()
                    duplicate = subprocess.run(arguments, timeout=15, creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
                    assert duplicate.returncode == 0
                    assert json.loads((directory / "instance.json").read_text())["port"] == state["port"]
                    client.post("/api/app/quit", headers=headers, json={}).raise_for_status()
                assert process.wait(timeout=15) == 0
                assert not (directory / "instance.json").exists()
                previous_port = state["port"]
            finally:
                if process.poll() is None:
                    process.terminate()
                    process.wait(timeout=15)
        print("PASS: packaged startup, session protection, assets, duplicate launch, settings persistence, shutdown")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("executable", type=Path)
    check(parser.parse_args().executable.resolve())
