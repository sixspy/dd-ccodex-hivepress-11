"""蜜桶与桶批封存。"""
from __future__ import annotations

import secrets
from datetime import datetime, timezone

from backend import store
from backend.mutex import acquire, release, require_holder
from backend.policy import PolicyError, assert_session_closed


def list_drums(conn) -> list[dict]:
    return store.fetchall(conn, "SELECT * FROM drum_units ORDER BY drum_code")


def get_drum(conn, drum_id: int) -> dict | None:
    return store.fetchone(conn, "SELECT * FROM drum_units WHERE id=?", (drum_id,))


def create_drum(
    conn,
    *,
    drum_code: str,
    capacity_kg: float,
    actor: str,
) -> dict:
    now = datetime.now(timezone.utc).isoformat()
    cur = conn.execute(
        """INSERT INTO drum_units(drum_code, capacity_kg, residual_kg, cold_slot, status, updated_at)
           VALUES (?,?,0,'','空桶',?)""",
        (drum_code, capacity_kg, now),
    )
    did = cur.lastrowid
    store.write_journal(conn, actor, "drum.create", f"drum:{did}", {"drum_code": drum_code})
    conn.commit()
    return get_drum(conn, did)


def list_fills(conn, drum_id: int | None = None) -> list[dict]:
    if drum_id is None:
        return store.fetchall(
            conn,
            """
            SELECT f.*, d.drum_code, s.session_code
            FROM drum_fills f
            JOIN drum_units d ON d.id=f.drum_id
            JOIN extract_sessions s ON s.id=f.session_id
            ORDER BY f.id DESC
            """,
        )
    return store.fetchall(
        conn,
        """
        SELECT f.*, d.drum_code, s.session_code
        FROM drum_fills f
        JOIN drum_units d ON d.id=f.drum_id
        JOIN extract_sessions s ON s.id=f.session_id
        WHERE f.drum_id=?
        ORDER BY f.id DESC
        """,
        (drum_id,),
    )


def get_fill(conn, fill_id: int) -> dict | None:
    return store.fetchone(
        conn,
        """
        SELECT f.*, d.drum_code, d.capacity_kg, d.residual_kg, s.session_code, s.closed AS session_closed
        FROM drum_fills f
        JOIN drum_units d ON d.id=f.drum_id
        JOIN extract_sessions s ON s.id=f.session_id
        WHERE f.id=?
        """,
        (fill_id,),
    )


def draft_fill(
    conn,
    *,
    fill_code: str,
    session_id: int,
    drum_id: int,
    kg_filled: float,
    as_shadow: bool,
    actor: str,
) -> dict:
    drum = get_drum(conn, drum_id)
    if not drum:
        raise LookupError("蜜桶不存在")
    session = store.fetchone(conn, "SELECT * FROM extract_sessions WHERE id=?", (session_id,))
    if not session:
        raise LookupError("场次不存在")
    if float(kg_filled) <= 0:
        raise PolicyError("入桶公斤须为正")
    if float(drum["residual_kg"]) + float(kg_filled) > float(drum["capacity_kg"]) + 1e-9:
        raise PolicyError("超过蜜桶容量")

    lock_name = f"drum:{drum_id}"
    acquire(conn, lock_name, actor)
    try:
        require_holder(conn, lock_name, actor)
        now = datetime.now(timezone.utc).isoformat()
        status = "影子" if as_shadow else "草稿"
        cur = conn.execute(
            """INSERT INTO drum_fills(
                 fill_code, session_id, drum_id, kg_filled, sealed, seal_token, sealed_at,
                 is_shadow, status, operator, created_at
               ) VALUES (?,?,?,?,0,'','',?,?,?,?)""",
            (
                fill_code,
                session_id,
                drum_id,
                kg_filled,
                1 if as_shadow else 0,
                status,
                actor,
                now,
            ),
        )
        fid = cur.lastrowid
        store.write_journal(
            conn,
            actor,
            "fill.draft",
            f"fill:{fid}",
            {"kg": kg_filled, "shadow": as_shadow},
        )
        conn.commit()
    finally:
        release(conn, lock_name, actor)
    return get_fill(conn, fid)


def seal_fill(conn, fill_id: int, actor: str) -> dict:
    """正式封桶：要求场次已结场；影子升正或草稿直接封存。"""
    fill = get_fill(conn, fill_id)
    if not fill:
        raise LookupError("桶批不存在")
    if fill["sealed"]:
        raise PolicyError("桶批已封存")
    session = store.fetchone(
        conn, "SELECT * FROM extract_sessions WHERE id=?", (fill["session_id"],)
    )
    assert_session_closed(session)

    lock_name = f"drum:{fill['drum_id']}"
    acquire(conn, lock_name, actor)
    try:
        require_holder(conn, lock_name, actor)
        now = datetime.now(timezone.utc).isoformat()
        token = secrets.token_hex(8)
        conn.execute(
            """UPDATE drum_fills
               SET sealed=1, seal_token=?, sealed_at=?, is_shadow=0, status='已封存'
               WHERE id=?""",
            (token, now, fill_id),
        )
        new_residual = float(fill["residual_kg"]) + float(fill["kg_filled"])
        conn.execute(
            """UPDATE drum_units
               SET residual_kg=?, status=?, updated_at=?
               WHERE id=?""",
            (new_residual, "有蜜", now, fill["drum_id"]),
        )
        store.write_journal(
            conn, actor, "fill.seal", f"fill:{fill_id}", {"seal_token": token}
        )
        conn.commit()
    finally:
        release(conn, lock_name, actor)
    return get_fill(conn, fill_id)


def place_cold(conn, drum_id: int, slot_code: str, fill_id: int | None, actor: str) -> dict:
    drum = get_drum(conn, drum_id)
    if not drum:
        raise LookupError("蜜桶不存在")
    if fill_id is not None:
        fill = get_fill(conn, fill_id)
        if not fill or fill["drum_id"] != drum_id:
            raise PolicyError("桶批与蜜桶不匹配")
        if not fill["sealed"]:
            raise PolicyError("未封存桶批禁止入冷位")
    now = datetime.now(timezone.utc).isoformat()
    conn.execute(
        "UPDATE drum_units SET cold_slot=?, updated_at=? WHERE id=?",
        (slot_code, now, drum_id),
    )
    cur = conn.execute(
        """INSERT INTO cold_placements(drum_id, slot_code, fill_id, placed_at, operator)
           VALUES (?,?,?,?,?)""",
        (drum_id, slot_code, fill_id, now, actor),
    )
    pid = cur.lastrowid
    store.write_journal(
        conn, actor, "cold.place", f"placement:{pid}", {"slot": slot_code}
    )
    conn.commit()
    return store.fetchone(conn, "SELECT * FROM cold_placements WHERE id=?", (pid,))


def drum_board(conn) -> dict:
    drums = list_drums(conn)
    fills = list_fills(conn)
    sealed = sum(1 for f in fills if f["sealed"])
    return {
        "drum_count": len(drums),
        "fill_count": len(fills),
        "sealed_fills": sealed,
        "residual_kg_total": round(sum(float(d["residual_kg"]) for d in drums), 2),
    }
