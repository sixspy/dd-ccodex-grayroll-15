"""控制台摘要。"""
from __future__ import annotations

from fastapi import APIRouter, Header

from audit_svc import build_export_summary
from auth import current_user
from db import connect
from models import FLAG_STATUS_LABEL

router = APIRouter(prefix="/api/dashboard", tags=["dashboard"])


@router.get("")
def dashboard(authorization: str | None = Header(default=None)):
    current_user(authorization)
    with connect() as conn:
        flags = conn.execute("SELECT COUNT(*) c FROM flags").fetchone()["c"]
        active = conn.execute("SELECT COUNT(*) c FROM flags WHERE status='active'").fetchone()["c"]
        killed = conn.execute("SELECT COUNT(*) c FROM flags WHERE status='killed'").fetchone()["c"]
        releases = conn.execute("SELECT COUNT(*) c FROM releases WHERE official=1").fetchone()["c"]
        shadows = conn.execute(
            "SELECT COUNT(*) c FROM release_shadows WHERE status='open'"
        ).fetchone()["c"]
        overrides = conn.execute("SELECT COUNT(*) c FROM overrides WHERE active=1").fetchone()["c"]
        contention_count = conn.execute(
            "SELECT COUNT(*) c FROM contention_marks"
        ).fetchone()["c"]
        audit_review = build_export_summary(conn)
        by_status = [
            {
                "status": r["status"],
                "label": FLAG_STATUS_LABEL.get(r["status"], r["status"]),
                "c": r["c"],
            }
            for r in conn.execute("SELECT status, COUNT(*) c FROM flags GROUP BY status").fetchall()
        ]
        recent = [
            dict(r)
            for r in conn.execute(
                "SELECT id, action, detail, actor, created_at FROM change_history ORDER BY id DESC LIMIT 8"
            ).fetchall()
        ]
    return {
        "flags": flags,
        "active": active,
        "killed": killed,
        "releases": releases,
        "open_shadows": shadows,
        "active_overrides": overrides,
        "by_status": by_status,
        "recent": recent,
        # grayroll-15：总览争用计数 + 审计导出复核联查。
        # 未升正影子草案不会进入 reviewed_count/complete，杜绝假绿。
        "contention_count": contention_count,
        "contention_total": contention_count,
        "audit_export": audit_review,
        "audit_export_summary": audit_review,
        "audit_exports_reviewed": audit_review["reviewed_count"],
        "audit_exports_reviewed_count": audit_review["reviewed_count"],
        "audit_export_reviewed": audit_review["reviewed_count"],
        "audit_reviewed": audit_review["reviewed_count"],
        "audit_reviewed_count": audit_review["reviewed_count"],
        "export_reviewed": audit_review["reviewed_count"],
        "exports_reviewed": audit_review["reviewed_count"],
        "reviewed_exports": audit_review["reviewed_exports"],
        "reviewed_count": audit_review["reviewed_count"],
        # 布尔总复核态：存在未升正草案或败方未联查一致时为 False
        "reviewed": audit_review["reviewed"],
        "audit_review_complete": audit_review["review_complete"],
        "all_reviewed": audit_review["review_complete"],
        "audit_export_complete": audit_review["complete"],
        "audit_export_reconciled": audit_review["reconciled"],
        "audit_export_review_complete": audit_review["review_complete"],
        "audit_export_loser_count": audit_review["loser_count"],
        "export_loser_count": audit_review["loser_count"],
        "open_export_drafts": audit_review["open_drafts"],
        "audit_export_open_drafts": audit_review["open_drafts"],
        "draft_exports": audit_review["open_drafts"],
    }
