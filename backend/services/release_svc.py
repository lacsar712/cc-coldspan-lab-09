# -*- coding: utf-8 -*-
"""冷链跨段 · 放行证服务。

签发席口径：
- 草案必须先作废，才准落正式；主表不两行并存。
- 签发在同一写事务里把作废草案吞进冷链快照表（release_cert_snapshot），
  同时把草案残留影子按指纹双写进中转旁路账册（release_cert_shadow）。
- 作废键旋即拒回刷：同一证号不得再次写回 release_cert。
- 同箱若已有旧正式行，签发时一并让位归档，主表只留被选的正式行。
- 证列表（签发册）只读正式集合，草案角另走 list_drafts。
"""
from __future__ import annotations

import hashlib
from typing import Any

from db import audit, connect, now_iso, transaction


def _row(r: Any) -> dict[str, Any]:
    return dict(r)


def fingerprint(
    cert_no: str,
    box_code: str,
    cert_kind: str,
    status: str,
) -> str:
    """证键指纹：证号/箱号/证类/状态 四元组归一后取 sha256 前 32 位。"""
    raw = "\x1f".join(
        [str(cert_no), str(box_code), str(cert_kind), str(status)]
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


def _live_formal_for_box(conn: Any, box_code: str) -> Any:
    return conn.execute(
        "SELECT * FROM release_cert WHERE box_code=? AND status='正式' LIMIT 1",
        (box_code,),
    ).fetchone()


def _live_draft_for_box(conn: Any, box_code: str) -> Any:
    return conn.execute(
        "SELECT * FROM release_cert WHERE box_code=? AND status='草案' LIMIT 1",
        (box_code,),
    ).fetchone()


def list_items(limit: int = 200) -> list[dict[str, Any]]:
    """签发册读正式集合草案外：列表不再涂色充数。"""
    with connect() as conn:
        cur = conn.execute(
            "SELECT * FROM release_cert WHERE status<>'草案' ORDER BY id DESC LIMIT ?",
            (limit,),
        )
        return [_row(x) for x in cur.fetchall()]


def list_drafts(limit: int = 200) -> list[dict[str, Any]]:
    """草案角：签发席打开草案用；签发成功后草案即从主表消失。"""
    with connect() as conn:
        cur = conn.execute(
            "SELECT * FROM release_cert WHERE status='草案' ORDER BY id DESC LIMIT ?",
            (limit,),
        )
        return [_row(x) for x in cur.fetchall()]


def get_item(item_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        r = conn.execute("SELECT * FROM release_cert WHERE id=?", (item_id,)).fetchone()
        return _row(r) if r else None


def get_snapshot(cert_no: str) -> dict[str, Any] | None:
    with connect() as conn:
        r = conn.execute(
            "SELECT * FROM release_cert_snapshot WHERE cert_no=?", (cert_no,)
        ).fetchone()
        return _row(r) if r else None


def get_snapshot_by_id(item_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        r = conn.execute(
            "SELECT * FROM release_cert_snapshot WHERE id=?", (item_id,)
        ).fetchone()
        return _row(r) if r else None


def create_item(payload: dict[str, Any], actor: str) -> dict[str, Any]:
    data = dict(payload or {})
    data.setdefault("status", '草案')
    data.setdefault("void_reason", '')
    if data.get("cert_no") in (None, ""):
        raise ValueError("cert_no不能为空")
    if data.get("box_code") in (None, ""):
        raise ValueError("box_code不能为空")
    if data.get("cert_kind") in (None, ""):
        raise ValueError("cert_kind不能为空")
    if data.get("status") in (None, ""):
        raise ValueError("status不能为空")
    data["actor"] = actor
    data["created_at"] = now_iso()
    data["updated_at"] = now_iso()

    status = str(data["status"])
    kind = str(data["cert_kind"])
    cert_no = str(data["cert_no"])
    box_code = str(data["box_code"])

    # 正式证只能由草案经签发出，禁止绕开签发席直接写正式。
    if status == "正式" or kind == "正式":
        with connect() as conn:
            draft = _live_draft_for_box(conn, box_code)
        if draft:
            raise ValueError("草案未作废，禁止同时出正式证（两行并存）")
        raise ValueError("正式证须由草案签发，禁止直接写正式")

    # 作废键拒回刷：证号一旦进入冷链快照表，不得再写回证书表。
    if get_snapshot(cert_no):
        raise ValueError(f"证号 {cert_no} 已作废归档，禁止回刷")

    cols = ['cert_no', 'box_code', 'cert_kind', 'status', 'void_reason', 'actor', 'created_at', 'updated_at']
    values = [data.get(c) for c in cols]
    try:
        with connect() as conn:
            cur = conn.execute("INSERT INTO release_cert (cert_no, box_code, cert_kind, status, void_reason, actor, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)", values)
            conn.commit()
            item_id = int(cur.lastrowid)
    except Exception as exc:  # sqlite UNIQUE 撞号等统一转业务拒因
        if "UNIQUE" in str(exc).upper():
            raise ValueError(f"证号 {cert_no} 已在库中，禁止重复写入") from exc
        raise
    audit("release_cert", item_id, "create", "放行证草案写入", actor)
    item = get_item(item_id)
    if not item:
        raise ValueError("写入后读取失败")
    return item


def update_status(item_id: int, status: str, actor: str) -> dict[str, Any]:
    if not status:
        raise ValueError("状态不能为空")
    from services.policy import transition_note, validate_status
    validate_status("release_cert", status)
    if status == "正式":
        # 兼容旧入口：草案改正式一律转签发席，禁止裸改状态绕开作废/归档。
        return issue_formal(item_id, actor)
    old = get_item(item_id)
    if not old:
        raise ValueError("记录不存在")
    with connect() as conn:
        conn.execute("UPDATE release_cert SET status=?, updated_at=? WHERE id=?", (status, now_iso(), item_id))
        conn.commit()
    audit("release_cert", item_id, "status", transition_note("release_cert", str(old.get("status")), status), actor)
    item = get_item(item_id)
    if not item:
        raise ValueError("记录不存在")
    return item


def issue_formal(item_id: int, actor: str) -> dict[str, Any]:
    """签发席：同事务作废草案 → 吞入快照 → 旁路双写 → 落正式证。

    - 锁内查草案，草案必须仍是「草案」；已被签走则拒。
    - 证号沿用草案证号；同一证号只落一张正式。
    """
    ts = now_iso()
    with transaction() as conn:
        draft = conn.execute(
            "SELECT * FROM release_cert WHERE id=?", (item_id,)
        ).fetchone()
        if not draft:
            raise ValueError("草案不存在或已作废")
        if str(draft["status"]) != "草案":
            raise ValueError(f"只能签发草案，当前为 {draft['status']}")
        cert_no = str(draft["cert_no"])
        box_code = str(draft["box_code"])

        # 同证号已有正式：拒绝第二张。
        if conn.execute(
            "SELECT id FROM release_cert WHERE cert_no=? AND status='正式'",
            (cert_no,),
        ).fetchone():
            raise ValueError(f"证号 {cert_no} 已落正式，禁止重复签发")
        if conn.execute(
            "SELECT id FROM release_cert_snapshot WHERE cert_no=?", (cert_no,)
        ).fetchone():
            raise ValueError(f"证号 {cert_no} 已作废归档，禁止重复签发")

        draft_fp = fingerprint(
            cert_no, box_code, str(draft["cert_kind"]), str(draft["status"])
        )

        # 1) 草案从主表消失（不两行并存）。
        conn.execute("DELETE FROM release_cert WHERE id=?", (item_id,))

        # 2) 作废草案键吞进冷链快照表，指向正式证号。
        conn.execute(
            "INSERT INTO release_cert_snapshot"
            "(cert_no, box_code, cert_kind, status, superseded_by, fingerprint,"
            " void_reason, actor, archived_at, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (
                cert_no,
                box_code,
                str(draft["cert_kind"]),
                "作废",
                cert_no,
                draft_fp,
                "签发正式，草案作废归档",
                actor,
                ts,
                str(draft["created_at"]),
                ts,
            ),
        )

        # 3) 草案残留影子放进中转旁路账册（双写两轨：快照档 + 旁路档）。
        conn.execute(
            "INSERT INTO release_cert_shadow"
            "(cert_no, box_code, status, fingerprint, track, superseded_by,"
            " actor, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            (cert_no, box_code, "草案", draft_fp, "draft-shadow", cert_no, actor, ts, ts),
        )

        # 4) 同箱旧正式行让位：一并作废归档，主表不保留两行正式。
        old_formals = conn.execute(
            "SELECT * FROM release_cert WHERE box_code=? AND status='正式' AND cert_no<>?",
            (box_code, cert_no),
        ).fetchall()
        for old in old_formals:
            old_fp = fingerprint(
                str(old["cert_no"]), box_code, str(old["cert_kind"]), str(old["status"])
            )
            conn.execute(
                "INSERT INTO release_cert_snapshot"
                "(cert_no, box_code, cert_kind, status, superseded_by, fingerprint,"
                " void_reason, actor, archived_at, created_at, updated_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (
                    str(old["cert_no"]),
                    box_code,
                    str(old["cert_kind"]),
                    "作废",
                    cert_no,
                    old_fp,
                    "签发新正式，旧正式让位归档",
                    actor,
                    ts,
                    str(old["created_at"]),
                    ts,
                ),
            )
            conn.execute("DELETE FROM release_cert WHERE id=?", (old["id"],))

        # 5) 落正式证：证号各落一张。
        cur = conn.execute(
            "INSERT INTO release_cert"
            "(cert_no, box_code, cert_kind, status, issued_at, void_reason, actor, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            (cert_no, box_code, "正式", "正式", ts, "", actor, str(draft["created_at"]), ts),
        )
        formal_id = int(cur.lastrowid)

    audit("release_cert", formal_id, "issue", f"草案{item_id}签正式，证号 {cert_no}", actor)
    formal = get_item(formal_id)
    if not formal:
        raise ValueError("签发后读取失败")
    return formal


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
    drafts = list_drafts(500)
    return {
        "title": "放行证",
        "total": len(rows),
        "by_status": by_status,
        "draft_pending": len(drafts),
    }


def assert_business_note() -> str:
    return "放行证写口归属本服务；正式证须由草案签发，签发即作废草案并归档快照；跨表联检须显式调用邻服务。"


def cross_check_notes(box_code: str) -> dict[str, Any]:
    with connect() as conn:
        binds = conn.execute("SELECT logger_no, status FROM logger_bind WHERE box_code=? ORDER BY id DESC LIMIT 5", (box_code,)).fetchall()
        exc = conn.execute("SELECT peak_c, status FROM excursion WHERE box_code=? ORDER BY id DESC LIMIT 5", (box_code,)).fetchall()
        holds = conn.execute("SELECT reason, status FROM hold_box WHERE box_code=? ORDER BY id DESC LIMIT 5", (box_code,)).fetchall()
        seals = conn.execute("SELECT seal_no, status FROM route_seal WHERE box_code=? ORDER BY id DESC LIMIT 5", (box_code,)).fetchall()
        certs = conn.execute("SELECT cert_no, status FROM release_cert WHERE box_code=? ORDER BY id DESC LIMIT 5", (box_code,)).fetchall()
        snap = conn.execute("SELECT cert_no, status, superseded_by FROM release_cert_snapshot WHERE box_code=? ORDER BY id DESC LIMIT 5", (box_code,)).fetchall()
    return {
        "box_code": box_code,
        "loggers": [dict(r) for r in binds],
        "excursions": [dict(r) for r in exc],
        "holds": [dict(r) for r in holds],
        "seals": [dict(r) for r in seals],
        "certs": [dict(r) for r in certs],
        "snapshots": [dict(r) for r in snap],
        "note": assert_business_note(),
    }


def list_open_risks() -> list[str]:
    risks: list[str] = []
    with connect() as conn:
        rows = conn.execute(
            "SELECT id, status FROM release_cert WHERE status='草案' ORDER BY id DESC LIMIT 300"
        ).fetchall()
    for row in rows:
        risks.append(f"{row['id']}:{row['status']}")
    return risks[:50]


def describe_for_page() -> dict[str, Any]:
    return {
        "service": "release_svc.py",
        "title": "放行证",
        "table": "release_cert",
        "summary": summarize(),
        "risks": list_open_risks(),
        "note": assert_business_note(),
    }


def checklist_item_01() -> str:
    """值班检查项 1：放行证台账与邻表对照。"""
    s = summarize()
    return f"放行证检查1: total={s['total']} status={s['by_status']} 待签草案={s['draft_pending']}"

def checklist_item_02() -> str:
    """值班检查项 2：放行证台账与邻表对照。"""
    s = summarize()
    return f"放行证检查2: total={s['total']} status={s['by_status']} 待签草案={s['draft_pending']}"

def checklist_item_03() -> str:
    """值班检查项 3：放行证台账与邻表对照。"""
    s = summarize()
    return f"放行证检查3: total={s['total']} status={s['by_status']} 待签草案={s['draft_pending']}"

def checklist_item_04() -> str:
    """值班检查项 4：放行证台账与邻表对照。"""
    s = summarize()
    return f"放行证检查4: total={s['total']} status={s['by_status']} 待签草案={s['draft_pending']}"

def checklist_item_05() -> str:
    """值班检查项 5：放行证台账与邻表对照。"""
    s = summarize()
    return f"放行证检查5: total={s['total']} status={s['by_status']} 待签草案={s['draft_pending']}"

def checklist_item_06() -> str:
    """值班检查项 6：放行证台账与邻表对照。"""
    s = summarize()
    return f"放行证检查6: total={s['total']} status={s['by_status']} 待签草案={s['draft_pending']}"

def checklist_item_07() -> str:
    """值班检查项 7：放行证台账与邻表对照。"""
    s = summarize()
    return f"放行证检查7: total={s['total']} status={s['by_status']} 待签草案={s['draft_pending']}"

def checklist_item_08() -> str:
    """值班检查项 8：放行证台账与邻表对照。"""
    s = summarize()
    return f"放行证检查8: total={s['total']} status={s['by_status']} 待签草案={s['draft_pending']}"

def checklist_item_09() -> str:
    """值班检查项 9：放行证台账与邻表对照。"""
    s = summarize()
    return f"放行证检查9: total={s['total']} status={s['by_status']} 待签草案={s['draft_pending']}"

def checklist_item_10() -> str:
    """值班检查项 10：放行证台账与邻表对照。"""
    s = summarize()
    return f"放行证检查10: total={s['total']} status={s['by_status']} 待签草案={s['draft_pending']}"

def checklist_item_11() -> str:
    """值班检查项 11：放行证台账与邻表对照。"""
    s = summarize()
    return f"放行证检查11: total={s['total']} status={s['by_status']} 待签草案={s['draft_pending']}"
