"""冷位与出库扣余。"""
from __future__ import annotations

from datetime import datetime, timezone

from backend import store
from backend.mutex import acquire, release, require_holder
from backend.policy import PolicyError, assert_formal_ticket


def list_placements(conn) -> list[dict]:
    return store.fetchall(
        conn,
        """
        SELECT p.*, d.drum_code, d.residual_kg
        FROM cold_placements p
        JOIN drum_units d ON d.id=p.drum_id
        ORDER BY p.id DESC
        """,
    )


def list_cuts(conn) -> list[dict]:
    return store.fetchall(
        conn,
        """
        SELECT c.*, d.drum_code, g.ticket_code, g.grade
        FROM outbound_cuts c
        JOIN drum_units d ON d.id=c.drum_id
        JOIN grade_tickets g ON g.id=c.ticket_id
        ORDER BY c.id DESC
        """,
    )


def get_cut(conn, cut_id: int) -> dict | None:
    return store.fetchone(
        conn,
        """
        SELECT c.*, d.drum_code, g.ticket_code, g.grade, g.status AS ticket_status
        FROM outbound_cuts c
        JOIN drum_units d ON d.id=c.drum_id
        JOIN grade_tickets g ON g.id=c.ticket_id
        WHERE c.id=?
        """,
        (cut_id,),
    )


def outbound_cut(
    conn,
    *,
    cut_code: str,
    drum_id: int,
    ticket_id: int,
    kg_out: float,
    actor: str,
) -> dict:
    drum = store.fetchone(conn, "SELECT * FROM drum_units WHERE id=?", (drum_id,))
    if not drum:
        raise LookupError("蜜桶不存在")
    ticket = store.fetchone(conn, "SELECT * FROM grade_tickets WHERE id=?", (ticket_id,))
    if not ticket:
        raise LookupError("定级证不存在")
    assert_formal_ticket(ticket)
    if ticket["grade"] == "等外":
        raise PolicyError("等外定级证禁止出库扣余")

    fill = store.fetchone(conn, "SELECT * FROM drum_fills WHERE id=?", (ticket["fill_id"],))
    if not fill or fill["drum_id"] != drum_id:
        raise PolicyError("定级证与蜜桶不匹配")
    if not fill["sealed"]:
        raise PolicyError("桶批未封存，禁止扣余")

    if float(kg_out) <= 0:
        raise PolicyError("扣余公斤须为正")
    if float(kg_out) > float(drum["residual_kg"]) + 1e-9:
        raise PolicyError("扣余超过桶内余量")

    lock_name = f"drum:{drum_id}"
    with store.WRITE_LOCK:
        acquire(conn, lock_name, actor)
        try:
            require_holder(conn, lock_name, actor)
            now = datetime.now(timezone.utc).isoformat()
            new_residual = float(drum["residual_kg"]) - float(kg_out)
            status = "空桶" if new_residual <= 1e-9 else "有蜜"
            conn.execute(
                "UPDATE drum_units SET residual_kg=?, status=?, updated_at=? WHERE id=?",
                (max(0.0, new_residual), status, now, drum_id),
            )
            cur = conn.execute(
                """INSERT INTO outbound_cuts(cut_code, drum_id, ticket_id, kg_out, created_at, operator)
                   VALUES (?,?,?,?,?,?)""",
                (cut_code, drum_id, ticket_id, kg_out, now, actor),
            )
            cid = cur.lastrowid
            store.write_journal(
                conn,
                actor,
                "outbound.cut",
                f"cut:{cid}",
                {"kg_out": kg_out, "residual": new_residual},
            )
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            try:
                release(conn, lock_name, actor)
                conn.commit()
            except Exception:
                conn.rollback()
    return get_cut(conn, cid)


def cold_board(conn) -> dict:
    placements = list_placements(conn)
    cuts = list_cuts(conn)
    drums = store.fetchall(conn, "SELECT * FROM drum_units")
    slotted = sum(1 for d in drums if d.get("cold_slot"))
    return {
        "placement_count": len(placements),
        "cut_count": len(cuts),
        "slotted_drums": slotted,
        "residual_kg_total": round(sum(float(d["residual_kg"]) for d in drums), 2),
    }
