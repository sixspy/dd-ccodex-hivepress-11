"""蜂箱湿度计空桩。"""
from __future__ import annotations

from datetime import datetime, timezone

from backend import store


def ensure(conn) -> None:
    if not store.fetchone(conn, "SELECT id FROM stub_hygrometer WHERE id=1"):
        conn.execute(
            "INSERT INTO stub_hygrometer(id, linked, last_rh, updated_at) VALUES (1,0,NULL,NULL)"
        )


def get_state(conn) -> dict:
    ensure(conn)
    conn.commit()
    return store.fetchone(conn, "SELECT * FROM stub_hygrometer WHERE id=1") or {}


def patch_state(conn, linked: bool, last_rh: float | None, actor: str) -> dict:
    ensure(conn)
    now = datetime.now(timezone.utc).isoformat()
    conn.execute(
        "UPDATE stub_hygrometer SET linked=?, last_rh=?, updated_at=? WHERE id=1",
        (1 if linked else 0, last_rh, now),
    )
    store.write_journal(conn, actor, "stub.hygrometer", "humid", {"linked": linked, "rh": last_rh})
    conn.commit()
    return get_state(conn)


def is_linked(conn) -> bool:
    row = get_state(conn)
    return bool(row and row.get("linked"))
