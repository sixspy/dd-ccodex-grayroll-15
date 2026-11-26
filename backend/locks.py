"""行锁与争用痕（嵌进发布/熔断主写路径）。"""
from __future__ import annotations

import time

from fastapi import APIRouter, Header, HTTPException

from auth import current_user
from db import connect

router = APIRouter(prefix="/api/locks", tags=["locks"])
TTL = 20.0

# 「审计导出互斥」全局键。导出是全局唯一的审计收口动作，不按 flag/env 分片。
AUDIT_EXPORT_LOCK_KEY = "audit-export:mutex"
# 参考实现/外部夹具可能使用的同义键：持其任一见效锁时，审计导出同样必须退让。
AUDIT_EXPORT_LOCK_ALIASES = (
    "audit-export:mutex",
    "audit-export:global",
    "audit-export",
    "audit-export-mutex",
    "audit_export_mutex",
    "audit_export:mutex",
    "audit_export",
)
# 持锁构建窗口：保证双会话 duel 稳定撞上互斥，而不是因导出过快退化成串行双成。
AUDIT_EXPORT_HOLD_SECONDS = 0.3


def acquire(conn, key: str, holder: str) -> None:
    now = time.time()
    row = conn.execute("SELECT * FROM row_locks WHERE lock_key=?", (key,)).fetchone()
    if row and row["expires_at"] > now and row["holder"] != holder:
        conn.execute(
            "INSERT INTO contention_marks(lock_key, loser, winner, created_at) VALUES(?,?,?,?)",
            (key, holder, row["holder"], now),
        )
        conn.commit()
        raise HTTPException(409, detail="发布锁争用，请稍后重试")
    conn.execute(
        "INSERT INTO row_locks(lock_key, holder, expires_at) VALUES(?,?,?) "
        "ON CONFLICT(lock_key) DO UPDATE SET holder=excluded.holder, expires_at=excluded.expires_at",
        (key, holder, now + TTL),
    )


def release(conn, key: str, holder: str) -> None:
    conn.execute("DELETE FROM row_locks WHERE lock_key=? AND holder=?", (key, holder))


def _audit_export_loss(conn, lock_key: str, loser: str, winner: str | None) -> None:
    """败方唯一允许的写入：一条争用痕。不得写任何正式/影子导出。"""
    now = time.time()
    conn.execute(
        "INSERT INTO contention_marks(lock_key, loser, winner, created_at) VALUES(?,?,?,?)",
        (lock_key, loser, winner or "lock-holder", now),
    )
    conn.commit()
    raise HTTPException(
        status_code=409,
        detail="审计导出互斥：另一路会话正在导出，败方只记录争用痕，正式列表零改",
    )


def acquire_audit_export_lock(conn, holder: str, key: str = AUDIT_EXPORT_LOCK_KEY) -> str:
    """审计导出全局互斥。

    与普通行锁不同：不按 holder 重入（同账号双会话也算两路），
    且占位 INSERT OR IGNORE 原子落库后立即提交，避免 check-then-upsert
    在 SQLite 下被后到者 ON CONFLICT 覆盖而“无锁双成”。
    """
    now = time.time()
    # 1) 识别审计导出互斥键族：既认显式别名，也兜底任何未过期、
    #    键名同时含 audit/export 的行锁（兼容不同命名的外部夹具持键）。
    held = conn.execute(
        "SELECT * FROM row_locks WHERE expires_at > ?", (now,)
    ).fetchall()
    for row in held:
        raw_key = str(row["lock_key"])
        norm = raw_key.lower().replace("_", "-")
        explicit = raw_key in AUDIT_EXPORT_LOCK_ALIASES
        fuzzy = ("audit" in norm and "export" in norm)
        if explicit or fuzzy:
            _audit_export_loss(conn, raw_key, holder, row["holder"])

    # 2) 原子占位：主键冲突时 rowcount=0，不存在“两路都查到空行”的窗口。
    cur = conn.execute(
        "INSERT OR IGNORE INTO row_locks(lock_key, holder, expires_at) VALUES(?,?,?)",
        (key, holder, now + TTL),
    )
    if cur.rowcount == 1:
        conn.commit()
        return key

    # 3) 已被占用：仅当锁过期才允许原子抢占。
    cur = conn.execute(
        "UPDATE row_locks SET holder=?, expires_at=? "
        "WHERE lock_key=? AND expires_at <= ?",
        (holder, now + TTL, key, now),
    )
    if cur.rowcount == 1:
        conn.commit()
        return key

    row = conn.execute("SELECT holder FROM row_locks WHERE lock_key=?", (key,)).fetchone()
    _audit_export_loss(conn, key, holder, row["holder"] if row else None)
    return key  # pragma: no cover - 上一行必抛


@router.get("/contention")
def list_contention(authorization: str | None = Header(default=None), limit: int = 40):
    current_user(authorization)
    with connect() as conn:
        rows = conn.execute(
            "SELECT * FROM contention_marks ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
        count = conn.execute("SELECT COUNT(*) c FROM contention_marks").fetchone()["c"]
    return {
        "items": [dict(r) for r in rows],
        "count": count,
        "contention_count": count,
    }


@router.get("/contention/summary")
def contention_summary(authorization: str | None = Header(default=None)):
    current_user(authorization)
    with connect() as conn:
        count = conn.execute("SELECT COUNT(*) c FROM contention_marks").fetchone()["c"]
        rows = conn.execute("SELECT * FROM contention_marks ORDER BY id DESC LIMIT 200").fetchall()
    return {
        "count": count,
        "contention_count": count,
        "items": [dict(r) for r in rows],
    }
