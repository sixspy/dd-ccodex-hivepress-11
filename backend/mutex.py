"""写口互斥。"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi import HTTPException

from backend import store


def acquire(conn, lock_name: str, actor: str, ttl_seconds: int = 120) -> dict:
    now = datetime.now(timezone.utc)
    held = store.fetchone(conn, "SELECT * FROM mutex_holders WHERE lock_name=?", (lock_name,))
    if held and held["holder"] != actor:
        exp = held.get("expires_at")
        if exp and datetime.fromisoformat(exp) > now:
            conn.execute(
                "INSERT INTO mutex_traces(lock_name, actor, outcome, created_at) VALUES (?,?,?,?)",
                (lock_name, actor, "lost", now.isoformat()),
            )
            conn.commit()
            raise HTTPException(status_code=409, detail="互斥锁被占用")
    gen = (int(held["generation"]) + 1) if held else 1
    expires = (now + timedelta(seconds=ttl_seconds)).isoformat()
    conn.execute(
        """
        INSERT INTO mutex_holders(lock_name, holder, generation, expires_at)
        VALUES (?,?,?,?)
        ON CONFLICT(lock_name) DO UPDATE SET
          holder=excluded.holder,
          generation=excluded.generation,
          expires_at=excluded.expires_at
        """,
        (lock_name, actor, gen, expires),
    )
    conn.execute(
        "INSERT INTO mutex_traces(lock_name, actor, outcome, created_at) VALUES (?,?,?,?)",
        (lock_name, actor, "won", now.isoformat()),
    )
    conn.commit()
    return {"lock_name": lock_name, "holder": actor, "generation": gen, "expires_at": expires}


def release(conn, lock_name: str, actor: str) -> dict:
    held = store.fetchone(conn, "SELECT * FROM mutex_holders WHERE lock_name=?", (lock_name,))
    if not held:
        return {"ok": True}
    if held["holder"] != actor:
        raise HTTPException(status_code=403, detail="非持锁人")
    conn.execute("DELETE FROM mutex_holders WHERE lock_name=?", (lock_name,))
    conn.commit()
    return {"ok": True}


def require_holder(conn, lock_name: str, actor: str) -> dict:
    held = store.fetchone(conn, "SELECT * FROM mutex_holders WHERE lock_name=?", (lock_name,))
    if not held or held["holder"] != actor:
        raise HTTPException(status_code=409, detail="未持锁不得写正式行")
    return held


def list_state(conn) -> dict:
    return {
        "holders": store.fetchall(conn, "SELECT * FROM mutex_holders"),
        "traces": store.fetchall(
            conn, "SELECT * FROM mutex_traces ORDER BY id DESC LIMIT 80"
        ),
    }
