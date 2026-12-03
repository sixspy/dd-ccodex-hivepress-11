#!/usr/bin/env python3
"""hivepress-11 · 封桶双写令牌并发施压脚本（race_hp_f11_edge）。

对独立 uvicorn 进程发起真实并发 HTTP 请求，压迫封桶双写令牌：
- 每轮对同一桶批并发 N 个封存请求，断言恰一胜（200），其余落败（409）；
- 胜方主档与边表同行，败方齐套灯不误亮、正式封桶戳不增；
- 总调用次数 > 110。

用法：
  python scripts/race_hp_f11_edge.py                 # 自动起临时服务 + 临时库
  BASE_URL=http://127.0.0.1:13040 python scripts/race_hp_f11_edge.py  # 打已运行服务
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

CALLS = 0
ROUNDS = 20
PER_ROUND = 6  # 20 轮 × 6 并发 = 120 次封存调用，> 110


def _req(method: str, url: str, token: str | None = None, body: dict | None = None):
    global CALLS
    CALLS += 1
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, json.loads(resp.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        try:
            payload = json.loads(e.read().decode() or "{}")
        except Exception:
            payload = {}
        return e.code, payload


def _wait_ready(base: str, proc: subprocess.Popen, timeout: float = 30.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if proc.poll() is not None:
            raise RuntimeError("uvicorn 提前退出")
        try:
            urllib.request.urlopen(base + "/api/meta", timeout=2)
            return
        except Exception:
            time.sleep(0.3)
    raise RuntimeError("服务未在超时内就绪")


def _login(base: str, name: str) -> str:
    code, body = _req("POST", f"{base}/api/login", body={"login_name": name, "password": "hive-demo"})
    assert code == 200, body
    return body["token"]


def _prepare_round(base: str, token: str, idx: int) -> int:
    """锁群/湿度计已在首轮备好；每轮新建场次→结场→起草桶批，返回 fill_id。"""
    # 湿度计接通（幂等）
    _req("PATCH", f"{base}/api/stubs/humid", token, {"linked": True, "last_rh": 52})
    supers = _req("GET", f"{base}/api/supers?colony_id=2", token)[1]
    sess_code, fill_code = f"EX-RACE-{idx}", f"F-RACE-{idx}"
    code, sess = _req(
        "POST", f"{base}/api/sessions", token,
        {"session_code": sess_code, "colony_id": 2, "super_ids": [supers[0]["id"]], "note": "race"},
    )
    assert code == 200, sess
    sid = sess["id"]
    assert _req("POST", f"{base}/api/sessions/{sid}/close", token)[0] == 200
    code, fill = _req(
        "POST", f"{base}/api/fills", token,
        {"fill_code": fill_code, "session_id": sid, "drum_id": 1, "kg_filled": 5.0, "as_shadow": False},
    )
    assert code == 200, fill
    return fill["id"]


def main() -> int:
    base = os.environ.get("BASE_URL", "").rstrip("/")
    proc = None
    tmp_db = None
    if not base:
        tmp_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        tmp_db.close()
        env = dict(os.environ, HIVEPRESS_DB=tmp_db.name, PYTHONPATH=ROOT)
        proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "app:app", "--host", "127.0.0.1", "--port", "13099"],
            cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        base = "http://127.0.0.1:13099"
        _wait_ready(base, proc)

    failures: list[str] = []
    try:
        tokens = [_login(base, "keeper") for _ in range(PER_ROUND)]
        prev_sealed = 0
        for r in range(ROUNDS):
            fill_id = _prepare_round(base, tokens[0], r)

            def hit(tok: str):
                return _req("POST", f"{base}/api/fills/{fill_id}/seal", tok)

            with ThreadPoolExecutor(max_workers=PER_ROUND) as pool:
                results = list(pool.map(hit, tokens))
            codes = sorted(c for c, _ in results)
            winners = [b for c, b in results if c == 200]
            losers = [c for c, _ in results if c != 200]

            # 恰一胜，余者皆 409
            if codes != [200] + [409] * (PER_ROUND - 1):
                failures.append(f"轮{r}: 状态码不符 {codes}")
                continue
            if len(winners) != 1 or not winners[0].get("edge_ready"):
                failures.append(f"轮{r}: 胜方齐套灯异常 {winners}")

            # 主档封存数每轮恰好 +1，边表同行
            dash = _req("GET", f"{base}/api/dashboard", tokens[0])[1]["drums"]
            if dash["sealed_fills"] != prev_sealed + 1:
                failures.append(f"轮{r}: 封桶戳误增 sealed={dash['sealed_fills']} 期望 {prev_sealed + 1}")
            if dash["edge_ready_fills"] != dash["sealed_fills"]:
                failures.append(f"轮{r}: 主档/边表错位 {dash}")
            if dash["missing_edge_fills"] != 0 or not dash["all_sealed_edge_ready"]:
                failures.append(f"轮{r}: 缺边假绿 {dash}")
            edges = _req("GET", f"{base}/api/seal-edges?fill_id={fill_id}", tokens[0])[1]
            if len(edges) != 1:
                failures.append(f"轮{r}: 边表行数={len(edges)} 应为1")
            prev_sealed = dash["sealed_fills"]
    finally:
        if proc is not None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
            if tmp_db:
                os.unlink(tmp_db.name)

    print(f"总调用次数: {CALLS}（要求 >110）")
    print(f"轮次: {ROUNDS}，每轮并发: {PER_ROUND}")
    if failures:
        print("失败:")
        for f in failures:
            print(" -", f)
        return 1
    print("全部轮次：恰一胜双写、败方409、主档边表同行、无缺边假绿。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
