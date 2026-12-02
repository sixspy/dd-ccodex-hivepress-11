"""摇蜜场次。"""
from __future__ import annotations

from datetime import datetime, timezone

from backend import humid_stub, store
from backend.policy import PolicyError, assert_colony_locked


def list_sessions(conn) -> list[dict]:
    return store.fetchall(
        conn,
        """
        SELECT s.*, c.hive_code
        FROM extract_sessions s
        JOIN colonies c ON c.id=s.colony_id
        ORDER BY s.id DESC
        """,
    )


def get_session(conn, session_id: int) -> dict | None:
    return store.fetchone(
        conn,
        """
        SELECT s.*, c.hive_code, c.locked AS colony_locked
        FROM extract_sessions s
        JOIN colonies c ON c.id=s.colony_id
        WHERE s.id=?
        """,
        (session_id,),
    )


def open_session(
    conn,
    *,
    session_code: str,
    colony_id: int,
    super_ids: list[int],
    note: str,
    actor: str,
) -> dict:
    colony = store.fetchone(conn, "SELECT * FROM colonies WHERE id=?", (colony_id,))
    if not colony:
        raise LookupError("蜂群不存在")
    assert_colony_locked(colony)
    if not humid_stub.is_linked(conn):
        raise PolicyError("蜂箱湿度计空桩未接通，禁止开摇蜜场次")
    now = datetime.now(timezone.utc).isoformat()
    cur = conn.execute(
        """INSERT INTO extract_sessions(session_code, colony_id, status, closed, operator, note, created_at)
           VALUES (?, ?, '进行中', 0, ?, ?, ?)""",
        (session_code, colony_id, actor, note, now),
    )
    sid = cur.lastrowid
    for super_id in super_ids:
        sp = store.fetchone(conn, "SELECT * FROM supers WHERE id=?", (super_id,))
        if not sp or sp["colony_id"] != colony_id:
            raise PolicyError(f"继箱 {super_id} 不属于该蜂群")
        conn.execute(
            """INSERT INTO session_super_links(session_id, super_id, frames_taken)
               VALUES (?,?,?)""",
            (sid, super_id, sp["frame_count"]),
        )
        conn.execute(
            "UPDATE supers SET status='摇取中', updated_at=? WHERE id=?",
            (now, super_id),
        )
    store.write_journal(
        conn,
        actor,
        "extract.open",
        f"session:{sid}",
        {"session_code": session_code, "supers": super_ids},
    )
    conn.commit()
    return get_session(conn, sid)


def close_session(conn, session_id: int, actor: str) -> dict:
    row = get_session(conn, session_id)
    if not row:
        raise LookupError("场次不存在")
    if row["closed"]:
        raise PolicyError("场次已结场")
    now = datetime.now(timezone.utc).isoformat()
    conn.execute(
        "UPDATE extract_sessions SET closed=1, closed_at=?, status='已结场' WHERE id=?",
        (now, session_id),
    )
    links = store.fetchall(
        conn, "SELECT * FROM session_super_links WHERE session_id=?", (session_id,)
    )
    for lk in links:
        conn.execute(
            "UPDATE supers SET status='待归箱', updated_at=? WHERE id=?",
            (now, lk["super_id"]),
        )
    store.write_journal(conn, actor, "extract.close", f"session:{session_id}", {})
    conn.commit()
    return get_session(conn, session_id)


def session_links(conn, session_id: int) -> list[dict]:
    return store.fetchall(
        conn,
        """
        SELECT l.*, s.super_code, s.nectar_est_kg
        FROM session_super_links l
        JOIN supers s ON s.id=l.super_id
        WHERE l.session_id=?
        """,
        (session_id,),
    )


def session_board(conn) -> dict:
    rows = list_sessions(conn)
    open_n = sum(1 for r in rows if not r["closed"])
    closed_n = sum(1 for r in rows if r["closed"])
    return {"open_sessions": open_n, "closed_sessions": closed_n, "total": len(rows)}
