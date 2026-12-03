# -*- coding: utf-8 -*-
"""JSON API routes for 冷链跨段."""
from __future__ import annotations

from typing import Any, Callable

from litestar import Request, Response, get, post
from litestar.exceptions import HTTPException

from auth import can_write
from services import (
    excursion_svc,
    hold_svc,
    intake_svc,
    lane_svc,
    logger_svc,
    release_svc,
    seal_svc,
    survey_svc,
)
from services import linkage
from services.policy import policy_bundle
from session_util import clear_session_cookie, read_session, set_session_cookie


def _user(request: Request) -> dict[str, Any]:
    u = read_session(request).get("user")
    if not u:
        raise HTTPException(status_code=401, detail="未登录")
    return u


def _require_write(request: Request) -> dict[str, Any]:
    u = _user(request)
    if not can_write(u.get("role", "")):
        raise HTTPException(status_code=403, detail="观察员只读")
    return u


@get("/api/session")
async def api_session(request: Request) -> dict[str, Any]:
    u = read_session(request).get("user")
    if not u:
        return {"ok": False}
    return {"ok": True, "user": u, "can_write": can_write(u.get("role", ""))}


@post("/api/login")
async def api_login(data: dict[str, Any]) -> Response:
    from auth import verify

    u = verify(str(data.get("username") or ""), str(data.get("password") or ""))
    if not u:
        raise HTTPException(status_code=400, detail="账号或密码错误")
    body = {"ok": True, "user": u, "can_write": can_write(u["role"])}
    resp = Response(content=body, media_type="application/json")
    set_session_cookie(resp, {"user": u})
    return resp


@post("/api/logout")
async def api_logout() -> Response:
    resp = Response(content={"ok": True}, media_type="application/json")
    clear_session_cookie(resp)
    return resp


@get("/api/box/{box_code:str}/cross")
async def api_box_cross(request: Request, box_code: str) -> dict[str, Any]:
    _user(request)
    return {
        "notes": intake_svc.cross_check_notes(box_code),
        "snapshot": linkage.snapshot_box(box_code),
        "handoff": linkage.handoff_readiness(box_code),
    }


@get("/api/linkage/overview")
async def api_linkage_overview(request: Request) -> dict[str, Any]:
    _user(request)
    return linkage.lab_overview()


@get("/api/policy")
async def api_policy(request: Request) -> dict[str, Any]:
    _user(request)
    return policy_bundle()


@get("/api/health")
async def api_health(request: Request) -> dict[str, Any]:
    from db import health_snapshot, recent_audit

    _user(request)
    snap = health_snapshot()
    snap["recent_audit"] = recent_audit(12)
    return snap


@post("/api/linkage/evaluate")
async def api_linkage_evaluate(request: Request, data: dict[str, Any]) -> dict[str, Any]:
    _user(request)
    box = str(data.get("box_code") or "").strip()
    lane = str(data.get("lane_code") or "").strip() or None
    if not box:
        raise HTTPException(status_code=400, detail="箱号不能为空")
    return {
        "box_code": box,
        "lane_code": lane,
        "blockers": linkage.explain_blockers(box, lane),
        "snapshot": linkage.snapshot_box(box),
        "handoff": linkage.handoff_readiness(box),
        "formal_ok": linkage.can_issue_formal(box),
        "policy": policy_bundle(),
    }


@get("/api/releases/drafts")
async def api_release_drafts(request: Request) -> dict[str, Any]:
    """草案角：签发席打开草案用；签发成功后主表即不再返回该草案。"""
    _user(request)
    return {"items": release_svc.list_drafts()}


@post("/api/releases/{item_id:int}/issue")
async def api_release_issue(request: Request, item_id: int) -> dict[str, Any]:
    """签发席：草案作废并落正式。证号锁按证号串行化，两岗同号只成一张。"""
    u = _require_write(request)
    draft = release_svc.get_item(item_id)
    if not draft:
        raise HTTPException(status_code=404, detail="草案不存在")
    try:
        with logger_svc.acquire_cert_no_lock(str(draft["cert_no"])):
            item = release_svc.issue_formal(item_id, u["username"])
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    return {"item": item}


@get("/api/releases/{item_id:int}/reconcile")
async def api_release_reconcile(request: Request, item_id: int) -> dict[str, Any]:
    """着色对账：声称颜色 vs 库内状态，附影子旁路账册联查。"""
    _user(request)
    item = release_svc.get_item(item_id) or release_svc.get_snapshot_by_id(item_id)
    if not item:
        raise HTTPException(status_code=404, detail="记录不存在")
    box = str(item["box_code"])
    return {
        "colors": survey_svc.reconcile_release_colors(box, claimed_status=str(item["status"])),
        "ledger": survey_svc.reconcile_shadow_ledger(box),
        "snapshot": release_svc.get_snapshot(str(item["cert_no"])),
    }


@get("/api/releases/snapshot/{cert_no:str}")
async def api_release_snapshot(request: Request, cert_no: str) -> dict[str, Any]:
    """冷链快照表：按证号查作废归档；正式证按同证号对号。"""
    _user(request)
    snap = release_svc.get_snapshot(cert_no)
    if not snap:
        raise HTTPException(status_code=404, detail="快照不存在")
    return {"snapshot": snap}


@get("/api/releases/reconcile/{box_code:str}")
async def api_release_reconcile_box(request: Request, box_code: str) -> dict[str, Any]:
    """按箱着色对账：页面声称正式/草案 vs 库内 status，附影子旁路账册联查。"""
    _user(request)
    claimed = str(request.query_params.get("claimed") or "")
    return {
        "colors": survey_svc.reconcile_release_colors(box_code, claimed_status=claimed),
        "ledger": survey_svc.reconcile_shadow_ledger(box_code),
    }


def _bind_crud(svc: Any, prefix: str, tag: str) -> list[Callable[..., Any]]:
    @get(prefix, name=f"list_{tag}")
    async def list_items(request: Request) -> dict[str, Any]:
        _user(request)
        return {"items": svc.list_items(), "page": svc.describe_for_page()}
    @get(prefix + "/summary", name=f"summary_{tag}")
    async def summary(request: Request) -> dict[str, Any]:
        _user(request)
        return svc.summarize()

    @get(prefix + "/risks", name=f"risks_{tag}")
    async def risks(request: Request) -> dict[str, Any]:
        _user(request)
        return {
            "risks": svc.list_open_risks(),
            "checklists": [getattr(svc, f"checklist_item_{i:02d}")() for i in range(1, 12)],
        }

    @get(prefix + "/{item_id:int}", name=f"get_{tag}")
    async def get_one(request: Request, item_id: int) -> dict[str, Any]:
        _user(request)
        item = svc.get_item(item_id)
        if not item:
            raise HTTPException(status_code=404, detail="记录不存在")
        return {"item": item}

    @post(prefix, name=f"create_{tag}")
    async def create(request: Request, data: dict[str, Any]) -> dict[str, Any]:
        u = _require_write(request)
        try:
            item = svc.create_item(data, u["username"])
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e
        return {"item": item}

    @post(prefix + "/{item_id:int}/status", name=f"status_{tag}")
    async def set_status(request: Request, item_id: int, data: dict[str, Any]) -> dict[str, Any]:
        u = _require_write(request)
        try:
            item = svc.update_status(item_id, str(data.get("status") or ""), u["username"])
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e
        return {"item": item}

    @get(prefix + "/search", name=f"search_{tag}")
    async def search(request: Request) -> dict[str, Any]:
        _user(request)
        kw = str(request.query_params.get("q") or "")
        return {"items": svc.search_keyword(kw), "q": kw}

    return [list_items, summary, risks, get_one, create, set_status, search]


API_HANDLERS: list[Any] = [
    api_session,
    api_login,
    api_logout,
    api_box_cross,
    api_linkage_overview,
    api_policy,
    api_health,
    api_linkage_evaluate,
    api_release_drafts,
    api_release_issue,
    api_release_reconcile,
    api_release_snapshot,
    api_release_reconcile_box,
    *_bind_crud(lane_svc, "/api/lanes", "lanes"),
    *_bind_crud(intake_svc, "/api/intake", "intake"),
    *_bind_crud(logger_svc, "/api/loggers", "loggers"),
    *_bind_crud(excursion_svc, "/api/excursions", "excursions"),
    *_bind_crud(hold_svc, "/api/holds", "holds"),
    *_bind_crud(release_svc, "/api/releases", "releases"),
    *_bind_crud(seal_svc, "/api/seals", "seals"),
    *_bind_crud(survey_svc, "/api/surveys", "surveys"),
]
