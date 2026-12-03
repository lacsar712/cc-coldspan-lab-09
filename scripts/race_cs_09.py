# -*- coding: utf-8 -*-
"""race_cs_09 · 同一证号并发双签回归。

左岗/右岗同时对鹭冷柜06 的同一草案发起签发（同一证号），要求：
- 恰好一个请求成功，另一个被拒（不落第二张正式）；
- 库内该箱只剩一行正式，证号唯一；
- 草案已进冷链快照表（作废归档），旁路账册留下指纹影子。

用法（默认自起临时库与服务）：
    python scripts/race_cs_09.py
或对已启动实例：
    python scripts/race_cs_09.py --base-url http://127.0.0.1:13111
"""
from __future__ import annotations

import argparse
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
BOX = "BOX-鹭冷柜06"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _login(base: str, user: str, password: str = "coldspan") -> str:
    import json

    req = urllib.request.Request(
        base + "/api/login",
        data=json.dumps({"username": user, "password": password}).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        cookie = resp.headers.get("Set-Cookie", "").split(";", 1)[0]
        return cookie


def _post(base: str, path: str, cookie: str) -> tuple[int, str]:
    import json

    req = urllib.request.Request(
        base + path,
        data=json.dumps({}).encode(),
        headers={"Content-Type": "application/json", "Cookie": cookie},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace")


def _get(base: str, path: str, cookie: str) -> tuple[int, str]:
    req = urllib.request.Request(base + path, headers={"Cookie": cookie})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace")


def _draft_id(base: str, cookie: str) -> int | None:
    import json

    status, body = _get(base, "/api/releases/drafts", cookie)
    if status != 200:
        return None
    items = json.loads(body).get("items", [])
    for item in items:
        if item.get("box_code") == BOX and item.get("status") == "草案":
            return int(item["id"])
    return None


def _db_check(db_path: Path, cert_no: str) -> list[str]:
    problems: list[str] = []
    with sqlite3.connect(db_path) as conn:
        formal = conn.execute(
            "SELECT cert_no FROM release_cert WHERE box_code=? AND status='正式'",
            (BOX,),
        ).fetchall()
        draft = conn.execute(
            "SELECT cert_no FROM release_cert WHERE box_code=? AND status='草案'",
            (BOX,),
        ).fetchall()
        snap = conn.execute(
            "SELECT cert_no, status, superseded_by FROM release_cert_snapshot WHERE cert_no=?",
            (cert_no,),
        ).fetchall()
        shadow = conn.execute(
            "SELECT cert_no, fingerprint FROM release_cert_shadow WHERE cert_no=?",
            (cert_no,),
        ).fetchall()
    if len(draft):
        problems.append(f"草案仍在主表：{[r[0] for r in draft]}")
    if len(formal) != 1:
        problems.append(f"正式行数应为 1，实际 {len(formal)}：{[r[0] for r in formal]}")
    if formal and formal[0][0] != cert_no:
        problems.append(f"正式证号不符：{formal[0][0]} != {cert_no}")
    if not snap:
        problems.append("冷链快照表无作废归档")
    elif snap[0][1] != "作废" or snap[0][2] != cert_no:
        problems.append(f"快照状态/指向异常：{snap}")
    if not shadow:
        problems.append("旁路账册无指纹影子")
    return problems


def run(base_url: str | None) -> int:
    tmpdir = None
    proc = None
    if base_url is None:
        tmpdir = Path(tempfile.mkdtemp(prefix="race_cs_09_"))
        port = _free_port()
        env = dict(os.environ)
        env["COLDSPAN_DATA"] = str(tmpdir)
        proc = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "main:app",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
                "--app-dir",
                str(BACKEND),
            ],
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        base_url = f"http://127.0.0.1:{port}"
        for _ in range(120):
            try:
                urllib.request.urlopen(base_url + "/login", timeout=1)
                break
            except Exception:
                time.sleep(0.25)
        else:
            print("服务未就绪", file=sys.stderr)
            return 2
        db_path = tmpdir / "coldspan.sqlite3"
    else:
        db_path = Path(os.environ.get("COLDSPAN_DATA", "/data")) / "coldspan.sqlite3"

    try:
        cookie = _login(base_url, "dispatcher")
        did = _draft_id(base_url, cookie)
        if did is None:
            print(f"未找到 {BOX} 的草案，无法并发双签", file=sys.stderr)
            return 3
        cert_no = None
        import json

        status, body = _get(base_url, f"/api/releases/drafts", cookie)
        for item in json.loads(body).get("items", []):
            if item.get("id") == did:
                cert_no = item["cert_no"]

        results: list[tuple[str, int, str]] = []
        barrier = threading.Barrier(2)

        def worker(tag: str):
            barrier.wait()
            code, payload = _post(base_url, f"/api/releases/{did}/issue", cookie)
            results.append((tag, code, payload))

        threads = [threading.Thread(target=worker, args=(f"岗{i}",)) for i in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        ok = [r for r in results if 200 <= r[1] < 300]
        rejected = [r for r in results if not (200 <= r[1] < 300)]
        print("双请求结果：")
        for tag, code, payload in results:
            print(f"  {tag}: HTTP {code} {payload[:160]}")
        if len(ok) != 1 or len(rejected) != 1:
            print(f"FAIL：应一成一拒，实际 成={len(ok)} 拒={len(rejected)}", file=sys.stderr)
            return 1

        problems = _db_check(db_path, cert_no)
        if problems:
            print("FAIL 库检：", file=sys.stderr)
            for p in problems:
                print("  - " + p, file=sys.stderr)
            return 1

        print(f"PASS：证号 {cert_no} 只落一张正式；草案已作废归档，无双行并存。")
        return 0
    finally:
        if proc is not None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except Exception:
                proc.kill()
        if tmpdir is not None:
            shutil.rmtree(tmpdir, ignore_errors=True)


def main() -> int:
    ap = argparse.ArgumentParser(description="race_cs_09 并发双签回归")
    ap.add_argument("--base-url", default=None, help="对已启动实例执行（需 COLDSPAN_DATA 指向其库）")
    args = ap.parse_args()
    return run(args.base_url)


if __name__ == "__main__":
    raise SystemExit(main())
