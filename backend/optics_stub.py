"""外置折光仪空桩。"""
from __future__ import annotations

from datetime import datetime, timezone

from backend import store


def ensure(conn) -> None:
    if not store.fetchone(conn, "SELECT id FROM stub_refractometer WHERE id=1"):
        conn.execute(
            "INSERT INTO stub_refractometer(id, linked, last_brix, updated_at) VALUES (1,0,NULL,NULL)"
        )


def get_state(conn) -> dict:
    ensure(conn)
    conn.commit()
    return store.fetchone(conn, "SELECT * FROM stub_refractometer WHERE id=1") or {}


def patch_state(conn, linked: bool, last_brix: float | None, actor: str) -> dict:
    ensure(conn)
    now = datetime.now(timezone.utc).isoformat()
    conn.execute(
        "UPDATE stub_refractometer SET linked=?, last_brix=?, updated_at=? WHERE id=1",
        (1 if linked else 0, last_brix, now),
    )
    store.write_journal(conn, actor, "stub.refractometer", "optics", {"linked": linked, "brix": last_brix})
    conn.commit()
    return get_state(conn)


def is_linked(conn) -> bool:
    row = get_state(conn)
    return bool(row and row.get("linked"))
