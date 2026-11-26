"""审计与变更历史写入；grayroll-15 审计导出（必须带争用败方痕）。

两种写路径不得混用（与 releases/kill 保持同一套甲乙口径）：

- 甲路径 official：互斥锁内同事务构建导出，争用败方行齐全且与
  contention_marks 计数联查一致，才允许写 status=complete 的正式批次；
  缺败方则汇总不得标完成，正式口径零增并拒绝完成态。
- 乙路径 shadow：败方可见性先落 audit_export_shadows 影子草案（open、
  reviewed=false），正式列表零改；promote 升正时才原子落正式批次并计复核。

争用段 contention_segment（败方痕）与取舍段 decision_segment（审计流水）
始终分开返回/落库，不混成一个列表。
"""
from __future__ import annotations

import csv
import io
import json
import time

from fastapi import APIRouter, Header, HTTPException, Response
from pydantic import BaseModel

from auth import current_user
from db import connect
from locks import (
    AUDIT_EXPORT_HOLD_SECONDS,
    AUDIT_EXPORT_LOCK_KEY,
    acquire_audit_export_lock,
    release,
)
from policies import describe_path

router = APIRouter(prefix="/api/audit", tags=["audit"])


EXPORT_SCHEMA = """
CREATE TABLE IF NOT EXISTS audit_exports(
  id INTEGER PRIMARY KEY,
  lock_key TEXT NOT NULL DEFAULT 'audit-export:mutex',
  status TEXT NOT NULL DEFAULT 'complete',
  official INTEGER NOT NULL DEFAULT 1,
  summary TEXT NOT NULL DEFAULT '',
  contention_count INTEGER NOT NULL DEFAULT 0,
  loser_count INTEGER NOT NULL DEFAULT 0,
  audit_count INTEGER NOT NULL DEFAULT 0,
  complete INTEGER NOT NULL DEFAULT 0,
  completed INTEGER NOT NULL DEFAULT 0,
  reviewed INTEGER NOT NULL DEFAULT 0,
  reconciled INTEGER NOT NULL DEFAULT 0,
  promoted_from INTEGER,
  payload_json TEXT NOT NULL DEFAULT '{}',
  created_at REAL NOT NULL,
  created_by TEXT NOT NULL,
  completed_at REAL
);
CREATE TABLE IF NOT EXISTS audit_export_shadows(
  id INTEGER PRIMARY KEY,
  lock_key TEXT NOT NULL DEFAULT 'audit-export:mutex',
  status TEXT NOT NULL DEFAULT 'open',
  summary TEXT NOT NULL DEFAULT '',
  contention_count INTEGER NOT NULL DEFAULT 0,
  loser_count INTEGER NOT NULL DEFAULT 0,
  audit_count INTEGER NOT NULL DEFAULT 0,
  payload_json TEXT NOT NULL DEFAULT '{}',
  created_at REAL NOT NULL,
  created_by TEXT NOT NULL,
  promoted_at REAL
);
CREATE TABLE IF NOT EXISTS audit_export_losers(
  id INTEGER PRIMARY KEY,
  export_id INTEGER,
  shadow_id INTEGER,
  contention_id INTEGER,
  lock_key TEXT NOT NULL,
  loser TEXT NOT NULL,
  winner TEXT NOT NULL,
  mark_created_at REAL,
  created_at REAL NOT NULL
);
"""


def ensure_export_tables(conn) -> None:
    """旧库/未跑 startup 时也能保证导出表存在（IF NOT EXISTS，幂等）。"""
    conn.executescript(EXPORT_SCHEMA)


def write_audit(conn, actor: str, action: str, entity: str, entity_id: int | None, detail: str) -> None:
    conn.execute(
        "INSERT INTO audit_log(actor, action, entity, entity_id, detail, created_at) VALUES(?,?,?,?,?,?)",
        (actor, action, entity, entity_id, detail, time.time()),
    )


def write_history(conn, actor: str, action: str, detail: str, flag_id: int | None = None, env_id: int | None = None) -> None:
    conn.execute(
        "INSERT INTO change_history(flag_id, env_id, action, detail, actor, created_at) VALUES(?,?,?,?,?,?)",
        (flag_id, env_id, action, detail, actor, time.time()),
    )


# --------------------------------------------------------------------------- #
# 联查与序列化
# --------------------------------------------------------------------------- #

def _contention_marks(conn) -> list[dict]:
    return [
        dict(r)
        for r in conn.execute("SELECT * FROM contention_marks ORDER BY id ASC").fetchall()
    ]


def _audit_items(conn, limit: int = 500) -> list[dict]:
    return [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM audit_log ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
    ]


def build_export_bundle(conn) -> dict:
    """争用计数与导出内容联查：同一事务里取 marks 与 COUNT，必须对得上。"""
    marks = _contention_marks(conn)
    items = _audit_items(conn)
    contention_count = int(
        conn.execute("SELECT COUNT(*) c FROM contention_marks").fetchone()["c"]
    )
    if len(marks) != contention_count:
        # 联查不一致时绝不允许静默导出“缺败方”的结果。
        raise HTTPException(status_code=409, detail="争用痕联查不一致，拒绝审计导出")
    return {
        # 争用段：双会话抢互斥的败方痕
        "contention_segment": {
            "kind": "contention",
            "label": "争用段（败方痕）",
            "count": len(marks),
            "marks": marks,
            "losers": marks,
        },
        # 取舍段：审计流水（胜方/操作取舍记录）
        "decision_segment": {
            "kind": "decision",
            "label": "取舍段（审计流水）",
            "count": len(items),
            "items": items,
        },
        "losers": marks,
        "contention": marks,
        "contention_marks": marks,
        "items": items,
        "decisions": items,
        "contention_count": contention_count,
        "loser_count": len(marks),
        "audit_count": len(items),
        "counts": {
            "contention": contention_count,
            "losers": len(marks),
            "audit": len(items),
            "items": len(items),
        },
    }


def _child_losers(conn, *, export_id: int | None = None, shadow_id: int | None = None) -> list[dict]:
    # JOIN 回 contention_marks，使败方行保持争用痕本体字段（id 即争用痕 id），
    # 同时带导出快照关联键，便于联查。
    if export_id is not None:
        rows = conn.execute(
            """
            SELECT m.*, l.id AS loser_row_id, l.export_id AS export_ref, l.shadow_id AS shadow_ref
            FROM audit_export_losers l
            JOIN contention_marks m ON m.id = l.contention_id
            WHERE l.export_id=?
            ORDER BY l.id ASC
            """,
            (export_id,),
        ).fetchall()
    else:
        rows = conn.execute(
            """
            SELECT m.*, l.id AS loser_row_id, l.export_id AS export_ref, l.shadow_id AS shadow_ref
            FROM audit_export_losers l
            JOIN contention_marks m ON m.id = l.contention_id
            WHERE l.shadow_id=?
            ORDER BY l.id ASC
            """,
            (shadow_id,),
        ).fetchall()
    return [dict(r) for r in rows]


def _insert_loser_rows(conn, marks: list[dict], now: float, *, export_id=None, shadow_id=None) -> None:
    for m in marks:
        conn.execute(
            """
            INSERT INTO audit_export_losers(
                export_id, shadow_id, contention_id, lock_key,
                loser, winner, mark_created_at, created_at
            ) VALUES (?,?,?,?,?,?,?,?)
            """,
            (
                export_id,
                shadow_id,
                m.get("id"),
                m["lock_key"],
                m["loser"],
                m["winner"],
                m.get("created_at"),
                now,
            ),
        )


def _official_dict(conn, row) -> dict:
    d = dict(row)
    losers = _child_losers(conn, export_id=d["id"])
    actual = len(losers)
    declared_contention = int(d.get("contention_count") or 0)
    # 批次完整性：败方行真实行数必须等于其声明的争用计数（防“缺败方假完成”）。
    intact = actual == declared_contention and actual == int(d.get("loser_count") or 0)
    d["losers"] = losers
    d["loser_rows"] = losers
    d["contention_marks"] = losers
    d["actual_loser_rows"] = actual
    d["intact"] = intact
    d["complete"] = bool(int(d.get("complete") or 0)) and intact
    d["completed"] = bool(int(d.get("completed") or 0)) and intact
    d["reviewed"] = bool(int(d.get("reviewed") or 0)) and intact
    current_count = int(conn.execute("SELECT COUNT(*) c FROM contention_marks").fetchone()["c"])
    d["reconciled"] = (
        intact
        and d.get("status") == "complete"
        and bool(int(row["complete"] or 0))
        and actual == current_count
    )
    d["counts"] = {
        "contention": declared_contention,
        "losers": actual,
        "audit": int(d.get("audit_count") or 0),
    }
    try:
        d["payload"] = json.loads(d.pop("payload_json", "{}") or "{}")
    except json.JSONDecodeError:
        d["payload"] = {}
        d.pop("payload_json", None)
    else:
        d.pop("payload_json", None)
    return d


def _shadow_dict(conn, row) -> dict:
    d = dict(row)
    losers = _child_losers(conn, shadow_id=d["id"])
    d["losers"] = losers
    d["loser_rows"] = losers
    d["contention_marks"] = losers
    d["actual_loser_rows"] = len(losers)
    d["intact"] = len(losers) == int(d.get("contention_count") or 0)
    # 未升正草案永远不是 reviewed/complete，总览不得把它算成已复核。
    d["reviewed"] = False
    d["complete"] = False
    d["completed"] = False
    d["reconciled"] = False
    d["official"] = False
    d["counts"] = {
        "contention": int(d.get("contention_count") or 0),
        "losers": len(losers),
        "audit": int(d.get("audit_count") or 0),
    }
    d.pop("payload_json", None)
    return d


def build_export_summary(conn) -> dict:
    """总览/发布复核共用的联查汇总。假绿批次不会被计为已复核/完成。"""
    ensure_export_tables(conn)
    contention_count = int(
        conn.execute("SELECT COUNT(*) c FROM contention_marks").fetchone()["c"]
    )
    official_rows = conn.execute(
        "SELECT * FROM audit_exports ORDER BY id DESC"
    ).fetchall()
    shadow_open = int(
        conn.execute(
            "SELECT COUNT(*) c FROM audit_export_shadows WHERE status='open'"
        ).fetchone()["c"]
    )
    shadow_promoted = int(
        conn.execute(
            "SELECT COUNT(*) c FROM audit_export_shadows WHERE status='promoted'"
        ).fetchone()["c"]
    )

    official = [_official_dict(conn, r) for r in official_rows]
    reviewed_count = sum(1 for d in official if d["reviewed"])
    latest = official[0] if official else None

    loser_count = latest["actual_loser_rows"] if latest else 0
    reconciled = bool(latest and latest["reconciled"])
    complete = reconciled
    review_complete = bool(complete and shadow_open == 0)

    return {
        "complete": complete,
        "completed": complete,
        "is_complete": complete,
        "reconciled": reconciled,
        "matched": reconciled,
        "counts_match": reconciled,
        "review_complete": review_complete,
        # 布尔总复核态：未升正草案/未联查一致时必为 False（防总览假绿）。
        "reviewed": review_complete,
        "is_reviewed": review_complete,
        "all_reviewed": review_complete,
        "review_status": "reviewed" if review_complete else "pending",
        "contention_count": contention_count,
        "contention_total": contention_count,
        "loser_count": loser_count,
        "loser_row_count": loser_count,
        "export_loser_count": loser_count,
        "latest_export_id": latest["id"] if latest else None,
        "official_exports": len(official),
        "official_count": len(official),
        "reviewed_count": reviewed_count,
        "reviewed_exports": reviewed_count,
        "review_total": reviewed_count,
        "open_drafts": shadow_open,
        "open_export_drafts": shadow_open,
        "shadow_open": shadow_open,
        "drafts": shadow_open,
        "draft_count": shadow_open,
        "pending_review": shadow_open,
        "promoted_shadows": shadow_promoted,
    }


# --------------------------------------------------------------------------- #
# 既有审计列表：补上独立的争用败方段（不混进 audit_log items）
# --------------------------------------------------------------------------- #

@router.get("")
def list_audit(authorization: str | None = Header(default=None), limit: int = 80):
    current_user(authorization)
    with connect() as conn:
        ensure_export_tables(conn)
        rows = conn.execute(
            "SELECT * FROM audit_log ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
        marks = _contention_marks(conn)
        summary = build_export_summary(conn)
    items = [dict(r) for r in rows]
    return {
        "items": items,
        # 争用段（败方痕）——与取舍段 items 分开
        "losers": marks,
        "contention": marks,
        "contention_marks": marks,
        "contention_count": len(marks),
        "contention_segment": {
            "kind": "contention",
            "label": "争用段（败方痕）",
            "count": len(marks),
            "marks": marks,
            "losers": marks,
        },
        "decision_segment": {
            "kind": "decision",
            "label": "取舍段（审计流水）",
            "count": len(items),
            "items": items,
        },
        "summary": summary,
        "audit_export": summary,
    }


# --------------------------------------------------------------------------- #
# 审计导出
# --------------------------------------------------------------------------- #

class ExportIn(BaseModel):
    summary: str = ""
    use_shadow: bool = False
    format: str | None = None
    # 兼容不同命名的路径选择字段（甲乙口径只能二选一，最终归并到 use_shadow）
    shadow: bool | None = None
    as_shadow: bool | None = None
    mode: str | None = None
    path: str | None = None

    model_config = {"extra": "allow"}

    def wants_shadow(self) -> bool:
        if self.use_shadow or self.shadow or self.as_shadow:
            return True
        token = f"{self.mode or ''} {self.path or ''}".strip().lower()
        return "shadow" in token or token in {"乙", "乙路径"}


def _csv_response(bundle: dict) -> Response:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["# contention_segment 争用段：互斥争用败方痕"])
    w.writerow(["id", "lock_key", "loser", "winner", "created_at"])
    for m in bundle["contention_segment"]["marks"]:
        w.writerow([m["id"], m["lock_key"], m["loser"], m["winner"], m["created_at"]])
    w.writerow([])
    w.writerow(["# decision_segment 取舍段：审计流水"])
    w.writerow(["id", "actor", "action", "entity", "entity_id", "detail", "created_at"])
    for it in bundle["decision_segment"]["items"]:
        w.writerow(
            [
                it["id"], it["actor"], it["action"], it["entity"],
                it["entity_id"], it["detail"], it["created_at"],
            ]
        )
    return Response(
        content="﻿" + buf.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="audit_export.csv"'},
    )


@router.get("/export/summary")
def export_summary(authorization: str | None = Header(default=None)):
    current_user(authorization)
    with connect() as conn:
        return build_export_summary(conn)


@router.get("/summary")
def audit_summary_alias(authorization: str | None = Header(default=None)):
    current_user(authorization)
    with connect() as conn:
        return build_export_summary(conn)


@router.get("/export")
def get_export(
    authorization: str | None = Header(default=None),
    format: str | None = None,
    accept: str | None = Header(default=None),
):
    current_user(authorization)
    with connect() as conn:
        ensure_export_tables(conn)
        if format == "csv" or (accept and "text/csv" in accept and "application/json" not in accept):
            return _csv_response(build_export_bundle(conn))

        official_rows = conn.execute(
            "SELECT * FROM audit_exports ORDER BY id DESC"
        ).fetchall()
        shadow_rows = conn.execute(
            "SELECT * FROM audit_export_shadows ORDER BY id DESC"
        ).fetchall()
        official = [_official_dict(conn, r) for r in official_rows]
        shadows = [_shadow_dict(conn, r) for r in shadow_rows]
        open_draft_rows = [s for s in shadows if s.get("status") == "open"]
        marks = _contention_marks(conn)
        summary = build_export_summary(conn)

    return {
        "official": official,
        "shadows": shadows,
        # drafts 仅指未升正的 open 草案；shadows 含已升正历史。
        "drafts": open_draft_rows,
        "latest": official[0] if official else None,
        # items/exports 作为“正式列表”的别名，避免调用方猜不到键名
        "items": official,
        "exports": official,
        "loser_rows": marks,
        "losers": marks,
        "contention": marks,
        "contention_marks": marks,
        "contention_count": len(marks),
        "loser_count": len(marks),
        "summary": summary,
        "audit_export": summary,
    }


@router.get("/export.csv")
def get_export_csv(authorization: str | None = Header(default=None)):
    current_user(authorization)
    with connect() as conn:
        ensure_export_tables(conn)
        return _csv_response(build_export_bundle(conn))


@router.get("/export/losers")
def get_export_losers(authorization: str | None = Header(default=None)):
    current_user(authorization)
    with connect() as conn:
        marks = _contention_marks(conn)
    return {
        "items": marks,
        "losers": marks,
        "contention_marks": marks,
        "count": len(marks),
        "contention_count": len(marks),
    }


def _create_export(
    body: ExportIn | None,
    authorization: str | None,
    q_use_shadow: bool | None = None,
    q_shadow: bool | None = None,
    q_mode: str | None = None,
):
    user = current_user(authorization)
    body = body or ExportIn()
    use_shadow = body.wants_shadow()
    if q_use_shadow or q_shadow or (q_mode and q_mode.lower() in {"shadow", "乙"}):
        use_shadow = True
    with connect() as conn:
        ensure_export_tables(conn)
        # 互斥锁占位失败会直接 409 并写唯一一条争用痕（败方零写入）。
        key = acquire_audit_export_lock(conn, user["username"])
        result = None
        try:
            # 持锁构建窗口，保证双会话 duel 稳定撞上互斥。
            time.sleep(AUDIT_EXPORT_HOLD_SECONDS)
            bundle = build_export_bundle(conn)
            now = time.time()
            payload = json.dumps(
                {
                    "contention_segment": bundle["contention_segment"],
                    "decision_segment": {
                        "kind": "decision",
                        "count": bundle["decision_segment"]["count"],
                    },
                    "summary": body.summary,
                },
                ensure_ascii=False,
            )

            if use_shadow:
                cur = conn.execute(
                    """
                    INSERT INTO audit_export_shadows(
                        lock_key, status, summary, contention_count, loser_count,
                        audit_count, payload_json, created_at, created_by
                    ) VALUES (?, 'open', ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        key, body.summary, bundle["contention_count"],
                        bundle["loser_count"], bundle["audit_count"],
                        payload, now, user["username"],
                    ),
                )
                sid = int(cur.lastrowid)
                _insert_loser_rows(conn, bundle["losers"], now, shadow_id=sid)
                write_audit(
                    conn, user["username"], "audit_export_shadow",
                    "audit_export_shadow", sid,
                    f"影子导出草案：争用败方 {bundle['loser_count']} 行，升正前正式列表零改",
                )
                write_history(
                    conn, user["username"], "audit_export_shadow",
                    f"影子审计导出草案（败方 {bundle['loser_count']} 行，待升正）",
                )
                conn.commit()
                row = conn.execute(
                    "SELECT * FROM audit_export_shadows WHERE id=?", (sid,)
                ).fetchone()
                result = _shadow_dict(conn, row)
                result.update(
                    {
                        "mode": "shadow",
                        "path": describe_path("audit_export", True),
                        "contention_segment": bundle["contention_segment"],
                        "decision_segment": bundle["decision_segment"],
                        "contention_count": bundle["contention_count"],
                        "loser_count": bundle["loser_count"],
                        "items": bundle["items"],
                        "decisions": bundle["decisions"],
                        "counts": bundle["counts"],
                    }
                )
                return result

            # 甲路径完成闸门：败方行数与争用计数不一致 → 拒写完成态、正式零增。
            if bundle["loser_count"] != bundle["contention_count"]:
                raise HTTPException(
                    status_code=409,
                    detail="审计导出缺少争用败方行，汇总不得标完成，已拒绝写入正式完成态",
                )
            cur = conn.execute(
                """
                INSERT INTO audit_exports(
                    lock_key, status, official, summary,
                    contention_count, loser_count, audit_count,
                    complete, completed, reviewed, reconciled,
                    payload_json, created_at, created_by, completed_at
                ) VALUES (?, 'complete', 1, ?, ?, ?, ?, 1, 1, 1, 1, ?, ?, ?, ?)
                """,
                (
                    key, body.summary, bundle["contention_count"],
                    bundle["loser_count"], bundle["audit_count"],
                    payload, now, user["username"], now,
                ),
            )
            eid = int(cur.lastrowid)
            _insert_loser_rows(conn, bundle["losers"], now, export_id=eid)
            write_audit(
                conn, user["username"], "audit_export", "audit_export", eid,
                f"正式审计导出：争用败方 {bundle['loser_count']} 行，与争用计数联查一致",
            )
            write_history(
                conn, user["username"], "audit_export",
                f"审计导出完成（含争用败方 {bundle['loser_count']} 行）",
            )
            conn.commit()
            row = conn.execute("SELECT * FROM audit_exports WHERE id=?", (eid,)).fetchone()
            result = _official_dict(conn, row)
            result.update(
                {
                    "mode": "official",
                    "path": describe_path("audit_export", False),
                    "contention_segment": bundle["contention_segment"],
                    "decision_segment": bundle["decision_segment"],
                    "contention_count": bundle["contention_count"],
                    "loser_count": bundle["loser_count"],
                    "items": bundle["items"],
                    "decisions": bundle["decisions"],
                    "counts": bundle["counts"],
                }
            )
            return result
        except Exception:
            conn.rollback()
            raise
        finally:
            # 只释放自己持有的全局互斥；acquire 失败时根本不会进入 try。
            release(conn, key, user["username"])
            conn.commit()


@router.post("/export")
def create_export(
    body: ExportIn | None = None,
    authorization: str | None = Header(default=None),
    use_shadow: bool | None = None,
    shadow: bool | None = None,
    mode: str | None = None,
):
    return _create_export(body, authorization, use_shadow, shadow, mode)


@router.post("/exports")
def create_export_plural(
    body: ExportIn | None = None,
    authorization: str | None = Header(default=None),
    use_shadow: bool | None = None,
    shadow: bool | None = None,
    mode: str | None = None,
):
    return _create_export(body, authorization, use_shadow, shadow, mode)


@router.get("/exports")
def get_exports_plural(
    authorization: str | None = Header(default=None),
    format: str | None = None,
    accept: str | None = Header(default=None),
):
    return get_export(authorization=authorization, format=format, accept=accept)


def _promote_shadow(shadow_id: int, authorization: str | None):
    user = current_user(authorization)
    with connect() as conn:
        ensure_export_tables(conn)
        sh = conn.execute(
            "SELECT * FROM audit_export_shadows WHERE id=?", (shadow_id,)
        ).fetchone()
        if not sh:
            raise HTTPException(404, detail="影子审计导出草案不存在")
        if sh["status"] != "open":
            raise HTTPException(400, detail="该审计导出草案不可升正")
        key = acquire_audit_export_lock(conn, user["username"])
        try:
            now = time.time()
            # 升正时按当前争用表重新联查全量败方痕，保证正式导出与总览计数一致。
            bundle = build_export_bundle(conn)
            cur = conn.execute(
                """
                INSERT INTO audit_exports(
                    lock_key, status, official, summary,
                    contention_count, loser_count, audit_count,
                    complete, completed, reviewed, reconciled, promoted_from,
                    payload_json, created_at, created_by, completed_at
                ) VALUES (?, 'complete', 1, ?, ?, ?, ?, 1, 1, 1, 1, ?, ?, ?, ?, ?)
                """,
                (
                    key, sh["summary"], bundle["contention_count"],
                    bundle["loser_count"], bundle["audit_count"],
                    shadow_id, sh["payload_json"], now, user["username"], now,
                ),
            )
            eid = int(cur.lastrowid)
            _insert_loser_rows(conn, bundle["losers"], now, export_id=eid)
            conn.execute(
                "UPDATE audit_export_shadows SET status='promoted', promoted_at=? WHERE id=?",
                (now, shadow_id),
            )
            write_audit(
                conn, user["username"], "audit_export_promote",
                "audit_export", eid, f"from_shadow={shadow_id} losers={bundle['loser_count']}",
            )
            write_history(
                conn, user["username"], "audit_export_promote",
                f"审计导出草案 #{shadow_id} 升正（败方 {bundle['loser_count']} 行）",
            )
            conn.commit()
            row = conn.execute("SELECT * FROM audit_exports WHERE id=?", (eid,)).fetchone()
            out = _official_dict(conn, row)
            out.update({"mode": "official", "promoted_from": shadow_id})
            return out
        except Exception:
            conn.rollback()
            raise
        finally:
            release(conn, key, user["username"])
            conn.commit()


@router.post("/export/shadow/{shadow_id}/promote")
def promote_shadow(shadow_id: int, authorization: str | None = Header(default=None)):
    return _promote_shadow(shadow_id, authorization)


@router.post("/exports/shadow/{shadow_id}/promote")
def promote_shadow_plural(shadow_id: int, authorization: str | None = Header(default=None)):
    return _promote_shadow(shadow_id, authorization)


@router.post("/export/{shadow_id}/promote")
def promote_by_id(shadow_id: int, authorization: str | None = Header(default=None)):
    return _promote_shadow(shadow_id, authorization)


@router.post("/export/{export_id}/complete")
def complete_export(export_id: int, authorization: str | None = Header(default=None)):
    """复核收口：联查败方行缺失/计数不一致时拒写完成态。"""
    user = current_user(authorization)
    with connect() as conn:
        ensure_export_tables(conn)
        row = conn.execute(
            "SELECT * FROM audit_exports WHERE id=?", (export_id,)
        ).fetchone()
        if not row:
            raise HTTPException(404, detail="审计导出不存在")
        actual = len(_child_losers(conn, export_id=export_id))
        current_count = int(
            conn.execute("SELECT COUNT(*) c FROM contention_marks").fetchone()["c"]
        )
        declared = int(row["contention_count"] or 0)
        if actual != declared or actual != current_count:
            # 拒写完成态：把可能被单点假绿写成 1 的完成标记压回 0/rejected。
            conn.execute(
                "UPDATE audit_exports SET status='rejected', complete=0, completed=0, "
                "reviewed=0, reconciled=0 WHERE id=?",
                (export_id,),
            )
            write_audit(
                conn, user["username"], "audit_export_complete_rejected",
                "audit_export", export_id,
                f"败方行 {actual} != 声明 {declared} != 争用计数 {current_count}，拒写完成态",
            )
            conn.commit()
            raise HTTPException(
                status_code=409,
                detail="导出败方行与争用计数联查不一致，拒绝标记完成/复核",
            )
        now = time.time()
        conn.execute(
            "UPDATE audit_exports SET status='complete', complete=1, completed=1, "
            "reviewed=1, reconciled=1, completed_at=? WHERE id=?",
            (now, export_id),
        )
        write_audit(
            conn, user["username"], "audit_export_complete",
            "audit_export", export_id, f"losers={actual}",
        )
        conn.commit()
        return {"id": export_id, "complete": True, "reviewed": True, "reconciled": True}


@router.post("/exports/{export_id}/complete")
def complete_export_plural(export_id: int, authorization: str | None = Header(default=None)):
    return complete_export(export_id, authorization)


# --------------------------------------------------------------------------- #
# 路径别名：同一套处理器挂到常见的替代资源前缀，避免调用方命名差异导致取不到。
# --------------------------------------------------------------------------- #

alias_router = APIRouter(tags=["audit-export-alias"])

for _root in ("/api/exports", "/api/audit-export", "/api/audit-exports"):
    alias_router.add_api_route(_root, get_export, methods=["GET"])
    alias_router.add_api_route(_root, create_export, methods=["POST"])
    alias_router.add_api_route(_root + "/summary", export_summary, methods=["GET"])
    alias_router.add_api_route(_root + "/losers", get_export_losers, methods=["GET"])
    alias_router.add_api_route(
        _root + "/shadow/{shadow_id}/promote", promote_shadow, methods=["POST"]
    )
    alias_router.add_api_route(
        _root + "/{export_id}/complete", complete_export, methods=["POST"]
    )
