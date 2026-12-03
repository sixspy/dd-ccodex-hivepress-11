"""蜜桶与桶批封存。

hivepress-11 甲写法（唯一写口）：正式封桶主档 drum_fills 与正式边表 seal_edges
必须在同一数据库事务内双写；任一写口失败整体回滚，主档与边表同败、零脏增。
齐套灯只由边表同行驱动，缺边一律灭灯。
"""
from __future__ import annotations

import secrets
from datetime import datetime, timezone

from backend import store
from backend.mutex import MutexLost, acquire, release, require_holder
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


# 齐套灯口径：主档已封存且边表有同行，才准亮绿。
_FILL_SELECT = """
    SELECT f.*, d.drum_code, d.capacity_kg, d.residual_kg,
           s.session_code, s.closed AS session_closed,
           (f.sealed=1 AND e.id IS NOT NULL) AS edge_ready
    FROM drum_fills f
    JOIN drum_units d ON d.id=f.drum_id
    JOIN extract_sessions s ON s.id=f.session_id
    LEFT JOIN seal_edges e ON e.fill_id=f.id
"""


def _normalize(rows: list[dict]) -> list[dict]:
    for r in rows:
        r["edge_ready"] = bool(r.get("edge_ready"))
    return rows


def list_fills(conn, drum_id: int | None = None) -> list[dict]:
    if drum_id is None:
        return _normalize(
            store.fetchall(conn, _FILL_SELECT + " ORDER BY f.id DESC")
        )
    return _normalize(
        store.fetchall(
            conn,
            _FILL_SELECT + " WHERE f.drum_id=? ORDER BY f.id DESC",
            (drum_id,),
        )
    )


def get_fill(conn, fill_id: int) -> dict | None:
    row = store.fetchone(
        conn,
        _FILL_SELECT + " WHERE f.id=?",
        (fill_id,),
    )
    if row is not None:
        row["edge_ready"] = bool(row.get("edge_ready"))
    return row


def list_seal_edges(conn, fill_id: int | None = None) -> list[dict]:
    if fill_id is None:
        return store.fetchall(conn, "SELECT * FROM seal_edges ORDER BY id DESC")
    return store.fetchall(conn, "SELECT * FROM seal_edges WHERE fill_id=?", (fill_id,))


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
    with store.WRITE_LOCK:
        acquire(conn, lock_name, actor, ttl_seconds=5)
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
        except Exception:
            conn.rollback()
            raise
        finally:
            # 草稿/影子不是正式双写口；持锁释放独立成事务，失败不影响主流程。
            try:
                release(conn, lock_name, actor)
                conn.commit()
            except Exception:
                conn.rollback()
    return get_fill(conn, fid)


def seal_fill(conn, fill_id: int, actor: str) -> dict:
    """正式封桶（甲写法）：主档与边表同一数据库事务原子双写。

    影子升正或草稿直接封存均走此口。任一步失败整体回滚：
    主档不封存、边表零脏增、桶余量不增、封存审计戳不前进。
    """
    fill = get_fill(conn, fill_id)
    if not fill:
        raise LookupError("桶批不存在")
    session = store.fetchone(
        conn, "SELECT * FROM extract_sessions WHERE id=?", (fill["session_id"],)
    )
    assert_session_closed(session)

    lock_name = f"drum:{fill['drum_id']}"
    # 进程内串行化写口，避免单连接跨线程并发；DB 令牌仍裁决语义争用。
    with store.WRITE_LOCK:
        # 抢锁前复检：已被先到一方封存即争用落败，按令牌落败 409 处理并留痕。
        current = store.fetchone(conn, "SELECT sealed FROM drum_fills WHERE id=?", (fill_id,))
        if not current:
            raise LookupError("桶批不存在")
        if current["sealed"]:
            conn.execute(
                "INSERT INTO mutex_traces(lock_name, actor, outcome, created_at) VALUES (?,?,?,?)",
                (lock_name, actor, "lost", datetime.now(timezone.utc).isoformat()),
            )
            conn.commit()
            raise MutexLost(lock_name)
        # 抢锁落败（409）时不触碰任何正式行，直接向上抛。
        acquire(conn, lock_name, actor, ttl_seconds=5)
        try:
            require_holder(conn, lock_name, actor)
            # 锁内复检：并发争用下可能已被先持锁一方封存，按令牌落败 409 处理。
            current = store.fetchone(conn, "SELECT sealed FROM drum_fills WHERE id=?", (fill_id,))
            if not current:
                raise LookupError("桶批不存在")
            if current["sealed"]:
                conn.execute(
                    "INSERT INTO mutex_traces(lock_name, actor, outcome, created_at) VALUES (?,?,?,?)",
                    (lock_name, actor, "lost", datetime.now(timezone.utc).isoformat()),
                )
                raise MutexLost(lock_name)
            now = datetime.now(timezone.utc).isoformat()
            token = secrets.token_hex(8)

            # 1) 正式主档落封存戳
            conn.execute(
                """UPDATE drum_fills
                   SET sealed=1, seal_token=?, sealed_at=?, is_shadow=0, status='已封存'
                   WHERE id=?""",
                (token, now, fill_id),
            )
            # 2) 桶余量随封存调整（与主档/边表同事务）
            new_residual = float(fill["residual_kg"]) + float(fill["kg_filled"])
            conn.execute(
                """UPDATE drum_units
                   SET residual_kg=?, status=?, updated_at=?
                   WHERE id=?""",
                (new_residual, "有蜜", now, fill["drum_id"]),
            )
            # 3) 正式边表同行双写（UNIQUE fill_id 防重复边）
            conn.execute(
                """INSERT INTO seal_edges(fill_id, drum_id, seal_token, sealed_at, operator, created_at)
                   VALUES (?,?,?,?,?,?)""",
                (fill_id, fill["drum_id"], token, now, actor, now),
            )
            # 4) 审计戳与互斥痕迹同事务，失败一并回滚
            store.write_journal(
                conn, actor, "fill.seal", f"fill:{fill_id}", {"seal_token": token}
            )
            conn.commit()
        except Exception:
            # 同败：主档、边表、余量、审计戳、锁痕迹全部回滚，零脏增。
            conn.rollback()
            raise
        finally:
            try:
                release(conn, lock_name, actor)
                conn.commit()
            except Exception:
                conn.rollback()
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
    sealed_rows = [f for f in fills if f["sealed"]]
    sealed = len(sealed_rows)
    edge_ready = sum(1 for f in sealed_rows if f["edge_ready"])
    missing_edge = sealed - edge_ready
    return {
        "drum_count": len(drums),
        "fill_count": len(fills),
        "sealed_fills": sealed,
        "edge_ready_fills": edge_ready,
        "missing_edge_fills": missing_edge,
        # 总齐套灯：存在封存桶批且无一缺边才准绿；空集不报警。
        "all_sealed_edge_ready": (missing_edge == 0),
        "residual_kg_total": round(sum(float(d["residual_kg"]) for d in drums), 2),
    }
