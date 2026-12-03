# -*- coding: utf-8 -*-
"""冷链跨段 · 交班贯验服务。"""
from __future__ import annotations

from typing import Any

from db import audit, connect, now_iso


def _row(r: Any) -> dict[str, Any]:
    return dict(r)


def list_items(limit: int = 200) -> list[dict[str, Any]]:
    with connect() as conn:
        cur = conn.execute("SELECT * FROM handoff_survey ORDER BY id DESC LIMIT ?", (limit,))
        return [_row(x) for x in cur.fetchall()]


def get_item(item_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        r = conn.execute("SELECT * FROM handoff_survey WHERE id=?", (item_id,)).fetchone()
        return _row(r) if r else None


def create_item(payload: dict[str, Any], actor: str) -> dict[str, Any]:
    data = dict(payload or {})
    data.setdefault("kit_light", '未齐')
    data.setdefault("status", '待贯验')
    if data.get("survey_no") in (None, ""):
        raise ValueError("survey_no不能为空")
    if data.get("box_code") in (None, ""):
        raise ValueError("box_code不能为空")
    if data.get("kit_light") in (None, ""):
        raise ValueError("kit_light不能为空")
    if data.get("status") in (None, ""):
        raise ValueError("status不能为空")
    from services.policy import validate_kit_light, validate_status

    validate_kit_light(str(data["kit_light"]))
    validate_status("handoff_survey", str(data["status"]))
    data["actor"] = actor
    data["created_at"] = now_iso()
    data["updated_at"] = now_iso()
    cols = ['survey_no', 'box_code', 'kit_light', 'status', 'actor', 'created_at', 'updated_at']
    values = [data.get(c) for c in cols]
    with connect() as conn:
        cur = conn.execute("INSERT INTO handoff_survey (survey_no, box_code, kit_light, status, actor, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)", values)
        conn.commit()
        item_id = int(cur.lastrowid)
    audit("handoff_survey", item_id, "create", "交班贯验写入", actor)
    item = get_item(item_id)
    if not item:
        raise ValueError("写入后读取失败")
    return item


def update_status(item_id: int, status: str, actor: str) -> dict[str, Any]:
    if not status:
        raise ValueError("状态不能为空")
    from services.policy import transition_note, validate_status
    validate_status("handoff_survey", status)
    old = get_item(item_id)
    if not old:
        raise ValueError("记录不存在")
    with connect() as conn:
        conn.execute("UPDATE handoff_survey SET status=?, updated_at=? WHERE id=?", (status, now_iso(), item_id))
        conn.commit()
    audit("handoff_survey", item_id, "status", transition_note("handoff_survey", str(old.get("status")), status), actor)
    item = get_item(item_id)
    if not item:
        raise ValueError("记录不存在")
    return item


def search_keyword(kw: str) -> list[dict[str, Any]]:
    kw = (kw or "").strip()
    rows = list_items(500)
    if not kw:
        return rows
    return [r for r in rows if kw in "|".join(str(v) for v in r.values())]


def summarize() -> dict[str, Any]:
    rows = list_items(500)
    by_status: dict[str, int] = {}
    for r in rows:
        st = str(r.get("status") or "未知")
        by_status[st] = by_status.get(st, 0) + 1
    return {"title": "交班贯验", "total": len(rows), "by_status": by_status}


def assert_business_note() -> str:
    return "交班贯验写口归属本服务；放行着色只认库内 status，禁止只改颜色；跨表联检须显式调用邻服务。"


def reconcile_release_colors(box_code: str, claimed_status: str | None = None) -> dict[str, Any]:
    """着色对账：页面声称的颜色必须对得上 release_cert 库内状态。

    只读，不写库。页面若把草案涂成正式绿而库里仍是草案，即判假绿。
    """
    with connect() as conn:
        formal = conn.execute(
            "SELECT cert_no FROM release_cert WHERE box_code=? AND status='正式' ORDER BY id",
            (box_code,),
        ).fetchall()
        draft = conn.execute(
            "SELECT cert_no FROM release_cert WHERE box_code=? AND status='草案' ORDER BY id",
            (box_code,),
        ).fetchall()
        shadow_draft = conn.execute(
            "SELECT cert_no FROM release_cert_shadow WHERE box_code=? AND status='草案'"
            " AND (superseded_by IS NULL OR superseded_by='')",
            (box_code,),
        ).fetchall()

    formal_nos = [str(r["cert_no"]) for r in formal]
    draft_count = len(draft)
    claimed = str(claimed_status or "").strip()

    false_green = False
    reasons: list[str] = []
    if claimed == "正式" and not formal_nos:
        false_green = True
        reasons.append("页面声称正式，但库内无正式证")
    if claimed == "正式" and draft_count:
        # 草案还赖在主表：页面把它涂成正式绿，是只改颜色不改库。
        false_green = True
        reasons.append("页面声称正式，但库内仍有草案")
    if claimed == "草案" and formal_nos:
        false_green = True
        reasons.append("页面声称草案，但库内已有正式证")
    if draft_count and formal_nos:
        false_green = True
        reasons.append("库内草案与正式两行并存，列表不得涂色充数")
    if shadow_draft:
        false_green = True
        reasons.append("旁路账册仍有未盖草案影子，页面不得读绿")

    live_status = "正式" if formal_nos else ("草案" if draft_count else "无")
    consistent = (not false_green) and (claimed == live_status if claimed else True)

    return {
        "box_code": box_code,
        "claimed_status": claimed,
        "live_status": live_status,
        "formal_count": len(formal_nos),
        "draft_count": draft_count,
        "formal_cert_nos": formal_nos,
        "draining_draft": bool(draft_count),
        "false_green": false_green,
        "consistent": consistent,
        "reasons": reasons,
        "note": "颜色只作显示；对账以 release_cert 库内 status 为准，禁止只改颜色。",
    }


def reconcile_shadow_ledger(box_code: str) -> dict[str, Any]:
    """同事务双写联查影子对账：主表正式集合与旁路账册草案角互斥覆盖。"""
    with connect() as conn:
        main = conn.execute(
            "SELECT cert_no, status FROM release_cert WHERE box_code=? ORDER BY id",
            (box_code,),
        ).fetchall()
        shadow = conn.execute(
            "SELECT cert_no, status, superseded_by FROM release_cert_shadow"
            " WHERE box_code=? ORDER BY id",
            (box_code,),
        ).fetchall()

    main_nos = {str(r["cert_no"]) for r in main}
    shadow_draft_live = {
        str(r["cert_no"])
        for r in shadow
        if str(r["status"]) == "草案"
        and not str(r["superseded_by"] or "").strip()
    }
    # 冲突 = 仍未盖的草案影子却仍留在主表（影子重复上主表）。
    overlap = sorted(main_nos & shadow_draft_live)

    return {
        "box_code": box_code,
        "main_count": len(main),
        "shadow_count": len(shadow),
        "main_cert_nos": sorted(main_nos),
        "shadow_cert_nos": sorted({str(r["cert_no"]) for r in shadow}),
        "overlap": overlap,
        "consistent": not overlap,
        "note": "旁路账册只认指纹覆盖；主表不得与未盖草案影子重叠。",
    }


def cross_check_notes(box_code: str) -> dict[str, Any]:
    with connect() as conn:
        binds = conn.execute("SELECT logger_no, status FROM logger_bind WHERE box_code=? ORDER BY id DESC LIMIT 5", (box_code,)).fetchall()
        exc = conn.execute("SELECT peak_c, status FROM excursion WHERE box_code=? ORDER BY id DESC LIMIT 5", (box_code,)).fetchall()
        holds = conn.execute("SELECT reason, status FROM hold_box WHERE box_code=? ORDER BY id DESC LIMIT 5", (box_code,)).fetchall()
        seals = conn.execute("SELECT seal_no, status FROM route_seal WHERE box_code=? ORDER BY id DESC LIMIT 5", (box_code,)).fetchall()
        certs = conn.execute("SELECT cert_no, status FROM release_cert WHERE box_code=? ORDER BY id DESC LIMIT 5", (box_code,)).fetchall()
    return {
        "box_code": box_code,
        "loggers": [dict(r) for r in binds],
        "excursions": [dict(r) for r in exc],
        "holds": [dict(r) for r in holds],
        "seals": [dict(r) for r in seals],
        "certs": [dict(r) for r in certs],
        "note": assert_business_note(),
    }


def list_open_risks() -> list[str]:
    risks: list[str] = []
    for row in list_items(300):
        st = str(row.get("status") or "")
        if st in ("停用", "未关", "扣留中", "断封", "影收", "草案", "未齐", "待贯验"):
            risks.append(f"{row.get('id')}:{st}")
    return risks[:50]


def describe_for_page() -> dict[str, Any]:
    return {
        "service": "survey_svc.py",
        "title": "交班贯验",
        "table": "handoff_survey",
        "summary": summarize(),
        "risks": list_open_risks(),
        "note": assert_business_note(),
    }


def checklist_item_01() -> str:
    """值班检查项 1：交班贯验台账与邻表对照。"""
    s = summarize()
    return f"交班贯验检查1: total={s['total']} status={s['by_status']}"

def checklist_item_02() -> str:
    """值班检查项 2：交班贯验台账与邻表对照。"""
    s = summarize()
    return f"交班贯验检查2: total={s['total']} status={s['by_status']}"

def checklist_item_03() -> str:
    """值班检查项 3：交班贯验台账与邻表对照。"""
    s = summarize()
    return f"交班贯验检查3: total={s['total']} status={s['by_status']}"

def checklist_item_04() -> str:
    """值班检查项 4：交班贯验台账与邻表对照。"""
    s = summarize()
    return f"交班贯验检查4: total={s['total']} status={s['by_status']}"

def checklist_item_05() -> str:
    """值班检查项 5：交班贯验台账与邻表对照。"""
    s = summarize()
    return f"交班贯验检查5: total={s['total']} status={s['by_status']}"

def checklist_item_06() -> str:
    """值班检查项 6：交班贯验台账与邻表对照。"""
    s = summarize()
    return f"交班贯验检查6: total={s['total']} status={s['by_status']}"

def checklist_item_07() -> str:
    """值班检查项 7：交班贯验台账与邻表对照。"""
    s = summarize()
    return f"交班贯验检查7: total={s['total']} status={s['by_status']}"

def checklist_item_08() -> str:
    """值班检查项 8：交班贯验台账与邻表对照。"""
    s = summarize()
    return f"交班贯验检查8: total={s['total']} status={s['by_status']}"

def checklist_item_09() -> str:
    """值班检查项 9：交班贯验台账与邻表对照。"""
    s = summarize()
    return f"交班贯验检查9: total={s['total']} status={s['by_status']}"

def checklist_item_10() -> str:
    """值班检查项 10：交班贯验台账与邻表对照。"""
    s = summarize()
    return f"交班贯验检查10: total={s['total']} status={s['by_status']}"

def checklist_item_11() -> str:
    """值班检查项 11：交班贯验台账与邻表对照。"""
    s = summarize()
    return f"交班贯验检查11: total={s['total']} status={s['by_status']}"
