"""閲覧中に履歴が増えても、ホームの表示順と続きが失われないことを確認する。"""
import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from test_desktop_features import sample, upstream_log
from test_desktop_foundation import ORIGIN, Vault, runtime_at, sign_in


@pytest.mark.parametrize("source", ["click", "player"])
@pytest.mark.parametrize("personalized", [False, True])
def test_home_continues_original_order_after_recording(tmp_path, monkeypatch, source, personalized):
    requests, transport = upstream_log()
    runtime = runtime_at(tmp_path, Vault("test-valid-key"))
    runtime.database.update_settings({"recommendations": True, "record_playback": True})
    if personalized:
        chosen = sample(1)
        runtime.library.store([chosen])
        runtime.library.set(chosen.id, saved=True)
    clock = [100.0]
    monkeypatch.setattr("app.history_api.time", SimpleNamespace(monotonic=lambda: clock[0]))

    with TestClient(create_app(desktop_runtime=runtime, search_transport=transport), base_url=ORIGIN) as client:
        headers = sign_in(client, runtime)
        first = client.post("/api/home/refresh", headers=headers, json={"target": "youtube"}).json()
        second = client.get("/api/home", params={"target": "youtube", "page": first["next_page"]}).json()
        with runtime.database.connect() as connection:
            row = connection.execute("SELECT payload FROM recommendation_batches WHERE batch_id=?", (first["batch_id"],)).fetchone()
            original_order = json.loads(row["payload"])["order"]
        chosen_id = second["items"][-1]["id"]
        if source == "click":
            recorded = client.post("/api/history/open", headers=headers,
                                   json={"video_id": chosen_id, "title": "音楽の演奏", "author_id": "author-24"})
        else:
            permit = client.get("/api/playback/youtube/" + chosen_id.split(":")[1]).json()["permit"]
            clock[0] += 11
            recorded = client.post("/api/history/playback", headers=headers, json={"permit": permit, "seconds": 10})
        assert recorded.status_code == 200
        assert client.get("/api/history").json()["total"] == 1
        assert client.get("/api/settings").json()["home_reset_generation"] == first["home_reset_generation"]

        # 別タブが最新の好みでホームを開いても、元タブの続きは元の順を保つ。
        fresh = client.get("/api/home", params={"target": "youtube"}).json()
        assert fresh["generation"] > first["generation"]
        request_count = len(requests)
        response = client.get("/api/home", params={"target": "youtube", "page": second["next_page"]})
        assert response.status_code == 200, response.text
        third = response.json()
        shown = first["items"] + second["items"] + third["items"]
        assert [video["id"] for video in shown] == original_order[:36]
        assert len({video["id"] for video in shown}) == 36
        assert len(requests) == request_count  # 続きのための再検索はしない。
        assert client.get("/api/home", params={"target": "youtube", "page": second["next_page"]}).json()["items"] == third["items"]


@pytest.mark.parametrize("revoke", ["delete_history", "disable_recommendations", "delete_key"])
def test_home_snapshot_is_revoked_when_data_or_permission_is_removed(tmp_path, revoke):
    _, transport = upstream_log()
    runtime = runtime_at(tmp_path, Vault("test-valid-key"))
    runtime.database.update_settings({"recommendations": True})
    chosen = sample(1)
    runtime.library.store([chosen])
    runtime.library.set(chosen.id, saved=True)
    with TestClient(create_app(desktop_runtime=runtime, search_transport=transport), base_url=ORIGIN) as client:
        headers = sign_in(client, runtime)
        first = client.post("/api/home/refresh", headers=headers, json={"target": "youtube"}).json()
        if revoke == "delete_history":
            result = client.delete("/api/history", headers=headers)
        elif revoke == "disable_recommendations":
            result = client.patch("/api/settings", headers=headers, json={"recommendations": False})
        else:
            result = client.delete("/api/settings/youtube-key", headers=headers)
        assert result.status_code == 200
        settings = client.get("/api/settings").json()
        assert settings["home_reset_generation"] > first["home_reset_generation"]
        assert client.get("/api/home", params={"target": "youtube", "page": first["next_page"]}).status_code == 409


def test_home_snapshot_rejects_changed_filters_and_expiry(tmp_path):
    _, transport = upstream_log()
    runtime = runtime_at(tmp_path, Vault("test-valid-key"))
    with TestClient(create_app(desktop_runtime=runtime, search_transport=transport), base_url=ORIGIN) as client:
        headers = sign_in(client, runtime)
        first = client.post("/api/home/refresh", headers=headers, json={"target": "youtube"}).json()
        page = first["next_page"]
        assert client.get("/api/home", params={"target": "niconico", "page": page}).status_code == 410
        assert client.get("/api/home", params={"target": "youtube", "genre": "game", "page": page}).status_code == 410
        snapshot_id = runtime.home.pages.decode(page)["snapshot"]
        runtime.home.snapshots[snapshot_id]["expires_at"] = "2000-01-01T00:00:00+00:00"
        assert client.get("/api/home", params={"target": "youtube", "page": page}).status_code == 410
