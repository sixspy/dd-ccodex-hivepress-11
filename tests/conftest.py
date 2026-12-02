"""测试夹具：独立临时库。"""
from __future__ import annotations

import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture()
def client(tmp_path, monkeypatch):
    db_path = tmp_path / "test_hivepress.db"
    monkeypatch.setenv("HIVEPRESS_DB", str(db_path))
    # 强制重载连接
    import app as app_mod
    import backend.identity as identity

    app_mod._CONN = None
    identity._TOKENS.clear()
    with TestClient(app_mod.app) as c:
        yield c
    app_mod._CONN = None
    identity._TOKENS.clear()


@pytest.fixture()
def auth(client):
    r = client.post("/api/login", json={"login_name": "keeper", "password": "hive-demo"})
    assert r.status_code == 200, r.text
    token = r.json()["token"]
    return {"Authorization": f"Bearer {token}"}
