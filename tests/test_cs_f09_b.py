# -*- coding: utf-8 -*-
"""测试乙（survey_svc 着色对账）：页面只改颜色不改库，必须识别为假绿。

初始态（seed）：鹭冷柜06 正式证已签发，草案行还躺在库里 —— 两行并存。
失败态乙：放行页把草案行涂成正式绿，库里草案仍是草案；旧正式行也还在。
本测试先复现该失败态（红），再要求着色对账只认库内 status，并对影子快照联查。
"""
from pathlib import Path
import sys

BACKEND = Path(__file__).resolve().parents[1] / "backend"
sys.path.insert(0, str(BACKEND))

from db import connect, ensure_db  # noqa: E402
from seed import seed_data  # noqa: E402
from services import release_svc, survey_svc  # noqa: E402

BOX = "BOX-鹭冷柜06"


def _prepare(monkeypatch, tmp_path):
    monkeypatch.setenv("COLDSPAN_DATA", str(tmp_path))
    ensure_db()
    seed_data()


def _draft(monkeypatch, tmp_path):
    """seed 初始态：鹭冷柜06 的草案仍在库里。"""
    _prepare(monkeypatch, tmp_path)
    for row in release_svc.list_drafts(500):
        if row["box_code"] == BOX:
            return row
    raise AssertionError("seed 初始态应有鹭冷柜06 的草案")


def _live(status):
    with connect() as conn:
        return [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM release_cert WHERE box_code=? AND status=?", (BOX, status)
            ).fetchall()
        ]


def test_failure_b_color_only_does_not_touch_db(monkeypatch, tmp_path):
    """失败态乙：草案被涂成正式绿，但草案行仍是草案，库里两行并存。"""
    draft = _draft(monkeypatch, tmp_path)

    # 页面给草案行涂正式绿（声称正式），但没有任何写库动作。
    rec = survey_svc.reconcile_release_colors(BOX, claimed_status="正式")

    # 库里草案仍在：颜色没有落成库内正式。
    assert _live("草案")
    assert rec["draft_count"] >= 1

    # 两行并存（草案 + 旧正式）本身就是不一致；页面声称的「草案已绿」为假绿。
    assert rec["false_green"]
    assert rec["consistent"] is False
    assert rec["draining_draft"] is True or rec["reasons"]


def test_after_issue_colors_match_db_and_shadow(monkeypatch, tmp_path):
    """签发后颜色与库一致：正式绿对得上，草案角为空，影子账可对。"""
    draft = _draft(monkeypatch, tmp_path)
    formal = release_svc.issue_formal(draft["id"], "left")

    rec = survey_svc.reconcile_release_colors(BOX, claimed_status="正式")
    assert rec["consistent"] is True
    assert not rec["false_green"]
    assert rec["formal_count"] == 1
    assert rec["draft_count"] == 0
    assert rec["formal_cert_nos"] == [formal["cert_no"]]

    # 同事务双写联查影子对账：影子集合覆盖被作废的草案，且与主表互斥。
    ledger = survey_svc.reconcile_shadow_ledger(BOX)
    assert ledger["main_count"] == 1
    assert ledger["shadow_count"] == 1
    assert ledger["overlap"] == []
    assert ledger["consistent"] is True

    with connect() as conn:
        snap = conn.execute(
            "SELECT cert_no, status, superseded_by FROM release_cert_snapshot WHERE box_code=?",
            (BOX,),
        ).fetchall()
    assert snap and dict(snap[0])["status"] == "作废"
    assert dict(snap[0])["superseded_by"] == formal["cert_no"]
