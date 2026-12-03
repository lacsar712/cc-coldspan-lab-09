# -*- coding: utf-8 -*-
"""测试丙（logger_svc 证号锁）：同一证号被两岗同时签成两张正式。

争用失败态：草案未作废，左右两岗以同一证号并发签发，落出两张正式。
本测试先复现该失败态（红），再要求证号锁串行化签发：同一证号只落一张正式。
并发双请求脚本 scripts/race_cs_09.py 走同一把证号锁。
"""
from pathlib import Path
import sys
import threading

BACKEND = Path(__file__).resolve().parents[1] / "backend"
sys.path.insert(0, str(BACKEND))

from db import ensure_db  # noqa: E402
from seed import seed_data  # noqa: E402
from services import logger_svc, release_svc  # noqa: E402

BOX = "BOX-鹭冷柜06"


def _prepare(monkeypatch, tmp_path):
    monkeypatch.setenv("COLDSPAN_DATA", str(tmp_path))
    ensure_db()
    seed_data()


def _ensure_draft(monkeypatch, tmp_path, cert_no="RC-LU-06-C"):
    _prepare(monkeypatch, tmp_path)
    for row in release_svc.list_drafts(500):
        if row["box_code"] == BOX:
            return row
    return release_svc.create_item(
        {
            "cert_no": cert_no,
            "box_code": BOX,
            "cert_kind": "草案",
            "status": "草案",
        },
        "fixture-left",
    )


def test_failure_c_same_cert_no_does_not_double_issue(monkeypatch, tmp_path):
    """争用失败态：两岗同证号并发签发，库里不得出现两张正式。"""
    draft = _ensure_draft(monkeypatch, tmp_path)

    ok: list = []
    rejected: list = []
    start = threading.Barrier(2)

    def worker(tag: str):
        start.wait()
        try:
            with logger_svc.acquire_cert_no_lock(draft["cert_no"]):
                ok.append(release_svc.issue_formal(draft["id"], tag))
        except ValueError as exc:
            rejected.append(str(exc))

    threads = [threading.Thread(target=worker, args=(f"岗{i}",)) for i in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    # 同一证号只能成功一次：不落第二张正式。
    assert len(ok) == 1, f"同一证号只能成功一次，实际 {len(ok)}"
    assert len(rejected) == 1

    rows = [
        r for r in release_svc.list_items(500) if r["box_code"] == BOX
    ]
    assert len(rows) == 1
    assert rows[0]["cert_no"] == draft["cert_no"]
    assert rows[0]["status"] == "正式"
    assert len({r["cert_no"] for r in rows}) == 1
