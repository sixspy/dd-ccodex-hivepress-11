"""hivepress-11 · 总览页缺边假绿（mirage）测试。

盯点：总览/看板不得把「主档已封存但边表零行」的桶批映成齐套假绿。
齐套灯只允许由边表同行驱动；缺边一律红灯，并在封存页逐桶批暴露。
"""
from __future__ import annotations

from tests.hp_f11_edge_kit import _ready_closed_fill


def test_dashboard_never_greens_missing_edge(client, auth):
    """缺边桶批不得计入齐套，看板必须显式报警。"""
    fill_id = _ready_closed_fill(client, auth, fill_code="F11-MIRAGE-1")
    assert client.post(f"/api/fills/{fill_id}/seal", headers=auth).status_code == 200

    # 制造事故现场：主档封存、边表缺行
    import app as app_mod

    conn = app_mod.db()
    conn.execute("DELETE FROM seal_edges WHERE fill_id=?", (fill_id,))
    conn.commit()

    drums = client.get("/api/dashboard", headers=auth).json()["drums"]
    # 封存主档仍计数（账上确有封存），但齐套数必须为 0，且总齐套灯灭
    assert drums["sealed_fills"] == 1
    assert drums["edge_ready_fills"] == 0
    assert drums["missing_edge_fills"] == 1
    assert drums["all_sealed_edge_ready"] is False


def test_dashboard_green_only_when_main_and_edge_aligned(client, auth):
    """主档与边表同行后，齐套灯才准亮绿。"""
    fill_id = _ready_closed_fill(client, auth, fill_code="F11-MIRAGE-2", drum_id=2)
    assert client.post(f"/api/fills/{fill_id}/seal", headers=auth).status_code == 200

    drums = client.get("/api/dashboard", headers=auth).json()["drums"]
    assert drums["sealed_fills"] == 1
    assert drums["edge_ready_fills"] == 1
    assert drums["missing_edge_fills"] == 0
    assert drums["all_sealed_edge_ready"] is True


def test_fills_payload_carries_edge_light_per_row(client, auth):
    """封存页每行必须带独立齐套灯，禁止只在总览做单点补救。"""
    good = _ready_closed_fill(client, auth, fill_code="F11-MIRAGE-3A", drum_id=1)
    bad = _ready_closed_fill(client, auth, fill_code="F11-MIRAGE-3B", drum_id=2)
    client.post(f"/api/fills/{good}/seal", headers=auth)
    client.post(f"/api/fills/{bad}/seal", headers=auth)

    import app as app_mod

    conn = app_mod.db()
    conn.execute("DELETE FROM seal_edges WHERE fill_id=?", (bad,))
    conn.commit()

    rows = client.get("/api/fills", headers=auth).json()
    lights = {r["id"]: r["edge_ready"] for r in rows}
    assert lights[good] is True
    assert lights[bad] is False


def test_unsealed_fill_never_claims_edge_ready(client, auth):
    """未封存桶批（含影子匣）不得亮齐套灯。"""
    fill_id = _ready_closed_fill(client, auth, fill_code="F11-MIRAGE-4", drum_id=3, kg=12.0)
    rows = client.get("/api/fills", headers=auth).json()
    row = next(r for r in rows if r["id"] == fill_id)
    assert row["sealed"] == 0
    assert row["edge_ready"] is False
    dash = client.get("/api/dashboard", headers=auth).json()["drums"]
    assert dash["all_sealed_edge_ready"] is True  # 无封存桶批时，空集不报警
    assert dash["sealed_fills"] == 0
    assert dash["edge_ready_fills"] == 0
