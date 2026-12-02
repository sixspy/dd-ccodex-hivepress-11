"""蜂群与继箱。"""
from __future__ import annotations

from datetime import datetime, timezone

from backend import store
from backend.policy import PolicyError


def list_colonies(conn) -> list[dict]:
    return store.fetchall(conn, "SELECT * FROM colonies ORDER BY hive_code")


def get_colony(conn, colony_id: int) -> dict | None:
    return store.fetchone(conn, "SELECT * FROM colonies WHERE id=?", (colony_id,))


def create_colony(
    conn,
    *,
    hive_code: str,
    queen_year: int,
    strength_score: float,
    yard_zone: str,
    note: str,
    actor: str,
) -> dict:
    now = datetime.now(timezone.utc).isoformat()
    cur = conn.execute(
        """INSERT INTO colonies(hive_code, queen_year, strength_score, locked, yard_zone, note, created_at)
           VALUES (?,?,?,0,?,?,?)""",
        (hive_code, queen_year, strength_score, yard_zone, note, now),
    )
    cid = cur.lastrowid
    store.write_journal(conn, actor, "colony.create", f"colony:{cid}", {"hive_code": hive_code})
    conn.commit()
    return get_colony(conn, cid)


def lock_colony(conn, colony_id: int, actor: str) -> dict:
    row = get_colony(conn, colony_id)
    if not row:
        raise LookupError("蜂群不存在")
    if row["locked"]:
        raise PolicyError("群势已锁定")
    conn.execute("UPDATE colonies SET locked=1 WHERE id=?", (colony_id,))
    store.write_journal(conn, actor, "colony.lock", f"colony:{colony_id}", {})
    conn.commit()
    return get_colony(conn, colony_id)


def patch_strength(conn, colony_id: int, strength_score: float, actor: str) -> dict:
    row = get_colony(conn, colony_id)
    if not row:
        raise LookupError("蜂群不存在")
    if row["locked"]:
        raise PolicyError("群势已锁定，禁止改分")
    conn.execute("UPDATE colonies SET strength_score=? WHERE id=?", (strength_score, colony_id))
    store.write_journal(
        conn, actor, "colony.strength", f"colony:{colony_id}", {"strength_score": strength_score}
    )
    conn.commit()
    return get_colony(conn, colony_id)


def list_supers(conn, colony_id: int | None = None) -> list[dict]:
    if colony_id is None:
        return store.fetchall(conn, "SELECT * FROM supers ORDER BY super_code")
    return store.fetchall(
        conn, "SELECT * FROM supers WHERE colony_id=? ORDER BY super_code", (colony_id,)
    )


def add_super(
    conn,
    *,
    colony_id: int,
    super_code: str,
    frame_count: int,
    nectar_est_kg: float,
    actor: str,
) -> dict:
    colony = get_colony(conn, colony_id)
    if not colony:
        raise LookupError("蜂群不存在")
    if colony["locked"]:
        raise PolicyError("群势已锁定，禁止增改继箱")
    now = datetime.now(timezone.utc).isoformat()
    cur = conn.execute(
        """INSERT INTO supers(colony_id, super_code, frame_count, nectar_est_kg, status, updated_at)
           VALUES (?,?,?,?, '在箱', ?)""",
        (colony_id, super_code, frame_count, nectar_est_kg, now),
    )
    sid = cur.lastrowid
    store.write_journal(conn, actor, "super.add", f"super:{sid}", {"super_code": super_code})
    conn.commit()
    return store.fetchone(conn, "SELECT * FROM supers WHERE id=?", (sid,))


def yard_board(conn) -> dict:
    colonies = list_colonies(conn)
    locked = sum(1 for c in colonies if c["locked"])
    supers = list_supers(conn)
    nectar = sum(float(s["nectar_est_kg"]) for s in supers)
    return {
        "colony_count": len(colonies),
        "locked_count": locked,
        "super_count": len(supers),
        "nectar_est_kg": round(nectar, 2),
    }
