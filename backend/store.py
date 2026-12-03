"""SQLite 存储：建表、连接、种子。原创表结构，不复用邻仓 schema。"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DB = ROOT / "data" / "hivepress.db"
SEED = ROOT / "fixtures" / "seed.json"

# 单进程单连接部署：SQLite 连接不可跨线程并发使用。
# 进程内可重入写锁把所有写口串行化；DB 内 mutex_holders 仍承载语义争用与痕迹。
WRITE_LOCK = threading.RLock()


def resolve_db() -> Path:
    env = os.environ.get("HIVEPRESS_DB")
    return Path(env) if env else DEFAULT_DB


def open_db(path: Path | None = None) -> sqlite3.Connection:
    p = path or resolve_db()
    p.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(str(p), check_same_thread=False)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys = ON")
    return c


DDL = """
CREATE TABLE IF NOT EXISTS staff_accounts (
  id INTEGER PRIMARY KEY,
  login_name TEXT NOT NULL UNIQUE,
  pass_hash TEXT NOT NULL,
  display TEXT NOT NULL,
  role_code TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS colonies (
  id INTEGER PRIMARY KEY,
  hive_code TEXT NOT NULL UNIQUE,
  queen_year INTEGER NOT NULL,
  strength_score REAL NOT NULL,
  locked INTEGER NOT NULL DEFAULT 0,
  yard_zone TEXT NOT NULL DEFAULT '',
  note TEXT DEFAULT '',
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS supers (
  id INTEGER PRIMARY KEY,
  colony_id INTEGER NOT NULL REFERENCES colonies(id),
  super_code TEXT NOT NULL UNIQUE,
  frame_count INTEGER NOT NULL,
  nectar_est_kg REAL NOT NULL,
  status TEXT NOT NULL DEFAULT '在箱',
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS extract_sessions (
  id INTEGER PRIMARY KEY,
  session_code TEXT NOT NULL UNIQUE,
  colony_id INTEGER NOT NULL REFERENCES colonies(id),
  status TEXT NOT NULL DEFAULT '进行中',
  closed INTEGER NOT NULL DEFAULT 0,
  closed_at TEXT DEFAULT '',
  operator TEXT DEFAULT '',
  note TEXT DEFAULT '',
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS session_super_links (
  id INTEGER PRIMARY KEY,
  session_id INTEGER NOT NULL REFERENCES extract_sessions(id),
  super_id INTEGER NOT NULL REFERENCES supers(id),
  frames_taken INTEGER NOT NULL DEFAULT 0,
  UNIQUE(session_id, super_id)
);

CREATE TABLE IF NOT EXISTS drum_units (
  id INTEGER PRIMARY KEY,
  drum_code TEXT NOT NULL UNIQUE,
  capacity_kg REAL NOT NULL,
  residual_kg REAL NOT NULL,
  cold_slot TEXT DEFAULT '',
  status TEXT NOT NULL DEFAULT '空桶',
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS drum_fills (
  id INTEGER PRIMARY KEY,
  fill_code TEXT NOT NULL UNIQUE,
  session_id INTEGER NOT NULL REFERENCES extract_sessions(id),
  drum_id INTEGER NOT NULL REFERENCES drum_units(id),
  kg_filled REAL NOT NULL,
  sealed INTEGER NOT NULL DEFAULT 0,
  seal_token TEXT DEFAULT '',
  sealed_at TEXT DEFAULT '',
  is_shadow INTEGER NOT NULL DEFAULT 0,
  status TEXT NOT NULL DEFAULT '草稿',
  operator TEXT DEFAULT '',
  created_at TEXT NOT NULL
);

-- 封桶边表（封桶正式边匣）：与 drum_fills 主档同事务双写，一行对一个已封存主档。
-- 缺边即不齐套；齐套灯只由本表同行驱动。
CREATE TABLE IF NOT EXISTS seal_edges (
  id INTEGER PRIMARY KEY,
  fill_id INTEGER NOT NULL UNIQUE REFERENCES drum_fills(id),
  drum_id INTEGER NOT NULL REFERENCES drum_units(id),
  seal_token TEXT NOT NULL,
  sealed_at TEXT NOT NULL,
  operator TEXT DEFAULT '',
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS nectar_samples (
  id INTEGER PRIMARY KEY,
  fill_id INTEGER NOT NULL REFERENCES drum_fills(id),
  seq INTEGER NOT NULL,
  moisture_pct REAL NOT NULL,
  brix REAL NOT NULL,
  source TEXT NOT NULL DEFAULT '人工',
  captured_at TEXT NOT NULL,
  UNIQUE(fill_id, seq)
);

CREATE TABLE IF NOT EXISTS grade_tickets (
  id INTEGER PRIMARY KEY,
  ticket_code TEXT NOT NULL UNIQUE,
  fill_id INTEGER NOT NULL REFERENCES drum_fills(id),
  grade TEXT NOT NULL,
  moisture_pct REAL NOT NULL,
  brix REAL NOT NULL,
  is_shadow INTEGER NOT NULL DEFAULT 0,
  status TEXT NOT NULL DEFAULT '正式',
  operator TEXT DEFAULT '',
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS cold_placements (
  id INTEGER PRIMARY KEY,
  drum_id INTEGER NOT NULL REFERENCES drum_units(id),
  slot_code TEXT NOT NULL,
  fill_id INTEGER,
  placed_at TEXT NOT NULL,
  operator TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS outbound_cuts (
  id INTEGER PRIMARY KEY,
  cut_code TEXT NOT NULL UNIQUE,
  drum_id INTEGER NOT NULL REFERENCES drum_units(id),
  ticket_id INTEGER NOT NULL REFERENCES grade_tickets(id),
  kg_out REAL NOT NULL,
  created_at TEXT NOT NULL,
  operator TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS mutex_holders (
  lock_name TEXT PRIMARY KEY,
  holder TEXT NOT NULL,
  generation INTEGER NOT NULL,
  expires_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS mutex_traces (
  id INTEGER PRIMARY KEY,
  lock_name TEXT NOT NULL,
  actor TEXT NOT NULL,
  outcome TEXT NOT NULL,
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS event_journal (
  id INTEGER PRIMARY KEY,
  actor TEXT NOT NULL,
  verb TEXT NOT NULL,
  subject TEXT NOT NULL,
  payload TEXT NOT NULL,
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS stub_refractometer (
  id INTEGER PRIMARY KEY CHECK (id = 1),
  linked INTEGER NOT NULL DEFAULT 0,
  last_brix REAL,
  updated_at TEXT
);

CREATE TABLE IF NOT EXISTS stub_hygrometer (
  id INTEGER PRIMARY KEY CHECK (id = 1),
  linked INTEGER NOT NULL DEFAULT 0,
  last_rh REAL,
  updated_at TEXT
);
"""


def as_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    return dict(row) if row else None


def fetchall(conn: sqlite3.Connection, sql: str, args: tuple = ()) -> list[dict[str, Any]]:
    return [dict(r) for r in conn.execute(sql, args).fetchall()]


def fetchone(conn: sqlite3.Connection, sql: str, args: tuple = ()) -> dict[str, Any] | None:
    return as_dict(conn.execute(sql, args).fetchone())


def write_journal(
    conn: sqlite3.Connection,
    actor: str,
    verb: str,
    subject: str,
    payload: dict[str, Any] | None = None,
) -> None:
    from datetime import datetime, timezone

    conn.execute(
        "INSERT INTO event_journal(actor, verb, subject, payload, created_at) VALUES (?,?,?,?,?)",
        (
            actor,
            verb,
            subject,
            json.dumps(payload or {}, ensure_ascii=False),
            datetime.now(timezone.utc).isoformat(),
        ),
    )


def init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(DDL)
    conn.commit()


def load_seed(conn: sqlite3.Connection) -> None:
    if fetchone(conn, "SELECT id FROM staff_accounts LIMIT 1"):
        return
    if not SEED.is_file():
        return
    data = json.loads(SEED.read_text(encoding="utf-8"))
    for u in data.get("staff", []):
        conn.execute(
            "INSERT INTO staff_accounts(login_name, pass_hash, display, role_code) VALUES (?,?,?,?)",
            (u["login_name"], u["pass_hash"], u["display"], u["role_code"]),
        )
    for c in data.get("colonies", []):
        conn.execute(
            """INSERT INTO colonies(hive_code, queen_year, strength_score, locked, yard_zone, note, created_at)
               VALUES (?,?,?,?,?,?,?)""",
            (
                c["hive_code"],
                c["queen_year"],
                c["strength_score"],
                c.get("locked", 0),
                c.get("yard_zone", ""),
                c.get("note", ""),
                c["created_at"],
            ),
        )
    for s in data.get("supers", []):
        conn.execute(
            """INSERT INTO supers(colony_id, super_code, frame_count, nectar_est_kg, status, updated_at)
               VALUES (?,?,?,?,?,?)""",
            (
                s["colony_id"],
                s["super_code"],
                s["frame_count"],
                s["nectar_est_kg"],
                s.get("status", "在箱"),
                s["updated_at"],
            ),
        )
    for d in data.get("drums", []):
        conn.execute(
            """INSERT INTO drum_units(drum_code, capacity_kg, residual_kg, cold_slot, status, updated_at)
               VALUES (?,?,?,?,?,?)""",
            (
                d["drum_code"],
                d["capacity_kg"],
                d["residual_kg"],
                d.get("cold_slot", ""),
                d.get("status", "空桶"),
                d["updated_at"],
            ),
        )
    conn.execute(
        "INSERT OR IGNORE INTO stub_refractometer(id, linked, last_brix, updated_at) VALUES (1,0,NULL,NULL)"
    )
    conn.execute(
        "INSERT OR IGNORE INTO stub_hygrometer(id, linked, last_rh, updated_at) VALUES (1,0,NULL,NULL)"
    )
    for sess in data.get("sessions", []):
        conn.execute(
            """INSERT INTO extract_sessions(session_code, colony_id, status, closed, closed_at, operator, note, created_at)
               VALUES (?,?,?,?,?,?,?,?)""",
            (
                sess["session_code"],
                sess["colony_id"],
                sess.get("status", "进行中"),
                sess.get("closed", 0),
                sess.get("closed_at", ""),
                sess.get("operator", ""),
                sess.get("note", ""),
                sess["created_at"],
            ),
        )
    conn.commit()


def bootstrap(path: Path | None = None) -> sqlite3.Connection:
    conn = open_db(path)
    init_schema(conn)
    load_seed(conn)
    return conn
