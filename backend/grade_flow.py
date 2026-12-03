"""采样与定级出证。"""
from __future__ import annotations

from datetime import datetime, timezone

from backend import optics_stub, store
from backend.mutex import acquire, release, require_holder
from backend.policy import PolicyError, assert_fill_sealed, grade_from_metrics


def list_samples(conn, fill_id: int | None = None) -> list[dict]:
    if fill_id is None:
        return store.fetchall(conn, "SELECT * FROM nectar_samples ORDER BY id DESC")
    return store.fetchall(
        conn,
        "SELECT * FROM nectar_samples WHERE fill_id=? ORDER BY seq",
        (fill_id,),
    )


def capture_sample(
    conn,
    *,
    fill_id: int,
    moisture_pct: float | None,
    brix: float | None,
    actor: str,
) -> dict:
    fill = store.fetchone(conn, "SELECT * FROM drum_fills WHERE id=?", (fill_id,))
    if not fill:
        raise LookupError("桶批不存在")
    if not fill["sealed"]:
        raise PolicyError("未封存桶批禁止采样定级")

    source = "人工"
    if moisture_pct is None or brix is None:
        if not optics_stub.is_linked(conn):
            raise PolicyError("折光仪空桩未接通，禁止用本地缓存顶替实测")
        state = optics_stub.get_state(conn)
        if state.get("last_brix") is None:
            raise PolicyError("折光仪空桩无有效读数")
        # 空桩只给糖度；湿度由人工补，或用 brix 反推示意水分上限
        brix = float(state["last_brix"]) if brix is None else float(brix)
        if moisture_pct is None:
            moisture_pct = max(16.0, 95.0 - brix)
        source = "折光仪"

    prev = store.fetchone(
        conn,
        "SELECT COALESCE(MAX(seq),0) AS m FROM nectar_samples WHERE fill_id=?",
        (fill_id,),
    )
    seq = int(prev["m"]) + 1 if prev else 1
    now = datetime.now(timezone.utc).isoformat()
    cur = conn.execute(
        """INSERT INTO nectar_samples(fill_id, seq, moisture_pct, brix, source, captured_at)
           VALUES (?,?,?,?,?,?)""",
        (fill_id, seq, moisture_pct, brix, source, now),
    )
    sid = cur.lastrowid
    store.write_journal(
        conn,
        actor,
        "sample.capture",
        f"sample:{sid}",
        {"moisture": moisture_pct, "brix": brix, "source": source},
    )
    conn.commit()
    return store.fetchone(conn, "SELECT * FROM nectar_samples WHERE id=?", (sid,))


def list_tickets(conn) -> list[dict]:
    return store.fetchall(
        conn,
        """
        SELECT g.*, f.fill_code, f.sealed, d.drum_code
        FROM grade_tickets g
        JOIN drum_fills f ON f.id=g.fill_id
        JOIN drum_units d ON d.id=f.drum_id
        ORDER BY g.id DESC
        """,
    )


def get_ticket(conn, ticket_id: int) -> dict | None:
    return store.fetchone(
        conn,
        """
        SELECT g.*, f.fill_code, f.sealed AS fill_sealed, d.drum_code
        FROM grade_tickets g
        JOIN drum_fills f ON f.id=g.fill_id
        JOIN drum_units d ON d.id=f.drum_id
        WHERE g.id=?
        """,
        (ticket_id,),
    )


def issue_ticket(
    conn,
    *,
    ticket_code: str,
    fill_id: int,
    as_shadow: bool,
    actor: str,
) -> dict:
    fill = store.fetchone(conn, "SELECT * FROM drum_fills WHERE id=?", (fill_id,))
    if not fill:
        raise LookupError("桶批不存在")
    if not as_shadow:
        assert_fill_sealed(fill)

    samples = list_samples(conn, fill_id)
    if samples:
        latest = samples[-1]
        moisture = float(latest["moisture_pct"])
        brix = float(latest["brix"])
    elif as_shadow:
        # 影子证允许在封存前凭折光仪空桩读数开票，封存后升正
        if not optics_stub.is_linked(conn):
            raise PolicyError("折光仪空桩未接通，禁止开影子定级证")
        state = optics_stub.get_state(conn)
        if state.get("last_brix") is None:
            raise PolicyError("折光仪空桩无有效读数")
        brix = float(state["last_brix"])
        moisture = max(16.0, 95.0 - brix)
    else:
        raise PolicyError("无采样记录，禁止出正式定级证")
    grade = grade_from_metrics(moisture, brix)

    lock_name = f"grade:fill:{fill_id}"
    with store.WRITE_LOCK:
        acquire(conn, lock_name, actor)
        try:
            require_holder(conn, lock_name, actor)
            now = datetime.now(timezone.utc).isoformat()
            status = "影子" if as_shadow else "正式"
            cur = conn.execute(
                """INSERT INTO grade_tickets(
                     ticket_code, fill_id, grade, moisture_pct, brix, is_shadow, status, operator, created_at
                   ) VALUES (?,?,?,?,?,?,?,?,?)""",
                (
                    ticket_code,
                    fill_id,
                    grade,
                    moisture,
                    brix,
                    1 if as_shadow else 0,
                    status,
                    actor,
                    now,
                ),
            )
            tid = cur.lastrowid
            store.write_journal(
                conn,
                actor,
                "grade.issue",
                f"ticket:{tid}",
                {"grade": grade, "shadow": as_shadow},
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
    return get_ticket(conn, tid)


def promote_shadow(conn, ticket_id: int, actor: str) -> dict:
    """影子定级证在桶批封存后升正。"""
    ticket = get_ticket(conn, ticket_id)
    if not ticket:
        raise LookupError("定级证不存在")
    if not ticket["is_shadow"]:
        raise PolicyError("非影子证无需升正")
    if not ticket["fill_sealed"]:
        raise PolicyError("桶批尚未封存，影子证不得升正")
    lock_name = f"grade:fill:{ticket['fill_id']}"
    with store.WRITE_LOCK:
        acquire(conn, lock_name, actor)
        try:
            require_holder(conn, lock_name, actor)
            conn.execute(
                "UPDATE grade_tickets SET is_shadow=0, status='正式' WHERE id=?",
                (ticket_id,),
            )
            store.write_journal(conn, actor, "grade.promote", f"ticket:{ticket_id}", {})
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
    return get_ticket(conn, ticket_id)


def grade_board(conn) -> dict:
    rows = list_tickets(conn)
    formal = sum(1 for r in rows if not r["is_shadow"] and r["status"] == "正式")
    shadow = sum(1 for r in rows if r["is_shadow"])
    return {
        "ticket_count": len(rows),
        "formal_count": formal,
        "shadow_count": shadow,
        "sample_count": len(list_samples(conn)),
    }
