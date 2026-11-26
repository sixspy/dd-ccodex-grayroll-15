"""变更历史。"""
from __future__ import annotations

from fastapi import APIRouter, Header

from auth import current_user
from db import connect

router = APIRouter(prefix="/api/history", tags=["history"])


@router.get("")
def list_history(
    authorization: str | None = Header(default=None),
    limit: int = 100,
    action: str | None = None,
):
    current_user(authorization)
    sql = (
        """
        SELECT h.*, f.key AS flag_key, e.code AS env_code
        FROM change_history h
        LEFT JOIN flags f ON f.id=h.flag_id
        LEFT JOIN environments e ON e.id=h.env_id
        {where}
        ORDER BY h.id DESC
        LIMIT ?
        """
    )
    with connect() as conn:
        if action:
            rows = [
                dict(r)
                for r in conn.execute(
                    sql.format(where="WHERE h.action LIKE ?"),
                    (f"%{action}%", limit),
                ).fetchall()
            ]
        else:
            rows = [
                dict(r)
                for r in conn.execute(sql.format(where=""), (limit,)).fetchall()
            ]
    return {"items": rows}
