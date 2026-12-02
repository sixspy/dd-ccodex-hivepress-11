"""登录与角色。"""
from __future__ import annotations

import hashlib
import secrets
from typing import Any

from backend import store

# 内存令牌表（单进程足够；容器重启需重登）
_TOKENS: dict[str, dict[str, Any]] = {}


def hash_pass(raw: str) -> str:
    return hashlib.sha256(("hivepress|" + raw).encode("utf-8")).hexdigest()


def ensure_demo_staff(conn) -> None:
    if store.fetchone(conn, "SELECT id FROM staff_accounts WHERE login_name=?", ("keeper",)):
        return
    conn.execute(
        "INSERT INTO staff_accounts(login_name, pass_hash, display, role_code) VALUES (?,?,?,?)",
        ("keeper", hash_pass("hive-demo"), "场长", "keeper"),
    )
    conn.execute(
        "INSERT INTO staff_accounts(login_name, pass_hash, display, role_code) VALUES (?,?,?,?)",
        ("viewer", hash_pass("hive-demo"), "巡查", "viewer"),
    )
    conn.commit()


def login(conn, login_name: str, password: str) -> dict[str, Any]:
    ensure_demo_staff(conn)
    row = store.fetchone(
        conn,
        "SELECT * FROM staff_accounts WHERE login_name=?",
        (login_name,),
    )
    if not row or row["pass_hash"] != hash_pass(password):
        raise PermissionError("账号或口令错误")
    token = secrets.token_urlsafe(24)
    _TOKENS[token] = {
        "login_name": row["login_name"],
        "display": row["display"],
        "role_code": row["role_code"],
    }
    return {"token": token, "user": _TOKENS[token]}


def require(token: str | None, *, write: bool = False) -> dict[str, Any]:
    if not token or token not in _TOKENS:
        raise PermissionError("未登录")
    user = _TOKENS[token]
    if write and user["role_code"] == "viewer":
        raise PermissionError("只读账号禁止写操作")
    return user
