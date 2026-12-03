# -*- coding: utf-8 -*-
"""测试甲（release_svc 签发写口）：草案未作废，禁止并出正式证。

初始态（seed）：鹭冷柜06 正式证已签发，草案行还躺在库里 —— 两行并存。
失败态甲：草案未作废仍并出正式证，且两行都在（旧正式 + 新正式 + 草案）。
本测试先复现该失败态（红），再要求签发写口同事务归档草案与旧正式，只留被选的正式行。
"""
from pathlib import Path
import sys

import pytest

BACKEND = Path(__file__).resolve().parents[1] / "backend"
sys.path.insert(0, str(BACKEND))

from db import connect, ensure_db, snapshot_payload  # noqa: E402
from seed import seed_data  # noqa: E402
from services import release_svc  # noqa: E402

BOX = "BOX-鹭冷柜06"


def _prepare(monkeypatch, tmp_path):
    monkeypatch.setenv("COLDSPAN_DATA", str(tmp_path))
    ensure_db()
    seed_data()


def _ensure_draft(monkeypatch, tmp_path, cert_no="RC-LU-06-A"):
    """夹具：鹭冷柜06 的草案赖在库里（seed 初始态即有）。"""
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


def _count(status):
    with connect() as conn:
        return int(
            conn.execute(
                "SELECT COUNT(*) AS c FROM release_cert WHERE box_code=? AND status=?",
                (BOX, status),
            ).fetchone()["c"]
        )


def test_failure_a_draft_not_voided_cannot_issue_formal(monkeypatch, tmp_path):
    """失败态甲：草案未作废仍并出正式证且两行都在 → 必须被拒。"""
    draft = _ensure_draft(monkeypatch, tmp_path)
    assert draft["status"] == "草案"
    before_drafts = _count("草案")
    before_formals = _count("正式")
    assert before_drafts == 1
    # seed 初始两行并存：旧正式仍在主表。
    assert before_formals == 1

    # 草案赖着不动，直接另开一张正式证：必须拒绝，且库不新增行。
    with pytest.raises(ValueError):
        release_svc.create_item(
            {
                "cert_no": "RC-LU-06-F",
                "box_code": BOX,
                "cert_kind": "正式",
                "status": "正式",
            },
            "fixture-right",
        )

    assert _count("草案") == before_drafts
    assert _count("正式") == before_formals


def test_issue_formal_voids_draft_and_leaves_one_live_row(monkeypatch, tmp_path):
    """签正式：同事务把草案吞进冷链快照表，旧正式让位，主表只留一张正式。"""
    draft = _ensure_draft(monkeypatch, tmp_path)
    old_formals = [
        r for r in release_svc.list_items(500)
        if r["box_code"] == BOX and r["status"] == "正式"
    ]
    assert old_formals, "seed 初始态应有旧正式行"

    formal = release_svc.issue_formal(draft["id"], "left")

    assert formal["status"] == "正式"
    # 证号沿用草案证号：证号各落一张，详情可对号。
    assert formal["cert_no"] == draft["cert_no"]

    with connect() as conn:
        live = conn.execute(
            "SELECT * FROM release_cert WHERE box_code=?", (BOX,)
        ).fetchall()
        live_drafts = conn.execute(
            "SELECT * FROM release_cert WHERE box_code=? AND status='草案'", (BOX,)
        ).fetchall()
        snap = conn.execute(
            "SELECT * FROM release_cert_snapshot WHERE box_code=?", (BOX,)
        ).fetchall()

    # 库里不两行并存：主表恰好一行正式（被选证号），草案与旧正式都已消失。
    assert len(live) == 1
    assert live[0]["status"] == "正式"
    assert live[0]["cert_no"] == draft["cert_no"]
    assert not live_drafts

    # 草案键与旧正式键都吞进冷链快照表，标记作废并指向被选的正式证号。
    snap_map = {str(r["cert_no"]): r for r in snap}
    assert draft["cert_no"] in snap_map
    assert snap_map[draft["cert_no"]]["status"] == "作废"
    assert snap_map[draft["cert_no"]]["superseded_by"] == formal["cert_no"]
    for old in old_formals:
        assert old["cert_no"] in snap_map
        assert snap_map[old["cert_no"]]["status"] == "作废"
        assert snap_map[old["cert_no"]]["superseded_by"] == formal["cert_no"]

    # 证列表读正式集合草案外：鹭冷柜06 只列被选正式行。
    listed = [r for r in release_svc.list_items(500) if r["box_code"] == BOX]
    assert all(r["status"] != "草案" for r in listed)
    assert [r["cert_no"] for r in listed if r["status"] == "正式"] == [formal["cert_no"]]


def test_issue_formal_leaves_neighbor_pages_untouched(monkeypatch, tmp_path):
    """签正式只动放行证：收货批、廊道启用、铅封、超温都不许随之改写。"""
    draft = _ensure_draft(monkeypatch, tmp_path)

    before = {
        table: snapshot_payload(table)
        for table in ("lane_zone", "intake_lot", "route_seal", "excursion")
    }

    release_svc.issue_formal(draft["id"], "left")

    after = {
        table: snapshot_payload(table)
        for table in ("lane_zone", "intake_lot", "route_seal", "excursion")
    }
    assert before == after, "签发只允许动 release_cert，邻页写表不得改写"


def test_voided_cert_no_cannot_be_reflushed(monkeypatch, tmp_path):
    """作废草案旋即拒回刷：同一证号不得再写回证书表。"""
    draft = _ensure_draft(monkeypatch, tmp_path)
    release_svc.issue_formal(draft["id"], "left")

    with pytest.raises(ValueError):
        release_svc.create_item(
            {
                "cert_no": draft["cert_no"],
                "box_code": BOX,
                "cert_kind": "草案",
                "status": "草案",
            },
            "reflush",
        )
