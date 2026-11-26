# -*- coding: utf-8 -*-
"""争用红测（grayroll-15）：两路并发双请求抢「审计导出互斥」。

当前实现没有审计导出互斥，两路会无锁双成（红）。
收口要求：
- 恰好一路 200，另一路 409；
- 败方只在 contention_marks 记一条争用痕，不产生任何正式导出（零正式改）；
- 胜方导出必须带上该败方行，导出败方行数 == 总览争用计数；
- 争用段（contention）与取舍段（decision/audit items）分开返回。

并发双请求场景函数固定命名：duel_audit_export_loser。
"""
from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from app import app
from db import connect


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setattr("db.DB_PATH", tmp_path / "grayroll15_red_race.db")
    with TestClient(app) as c:
        yield c


def _token(c: TestClient, username: str, password: str) -> str:
    r = c.post("/api/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return r.json()["token"]


def duel_audit_export_loser(
    c: TestClient,
    user_a: tuple[str, str] = ("admin", "admin123"),
    user_b: tuple[str, str] = ("writer", "writer123"),
    payload: dict | None = None,
) -> list:
    """双会话同时抢「审计导出互斥」，返回两路响应（按提交顺序）。"""
    token_a = _token(c, *user_a)
    token_b = _token(c, *user_b)
    headers_a = {"Authorization": f"Bearer {token_a}"}
    headers_b = {"Authorization": f"Bearer {token_b}"}
    body = payload if payload is not None else {"use_shadow": False, "summary": "并发 duel 审计导出"}
    barrier = threading.Barrier(2)

    def shoot(headers):
        barrier.wait(timeout=5)
        return c.post("/api/audit/export", headers=headers, json=body)

    with ThreadPoolExecutor(max_workers=2) as pool:
        return list(pool.map(shoot, [headers_a, headers_b]))


def _marks() -> list[dict]:
    with connect() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM contention_marks ORDER BY id").fetchall()]


def _official_exports() -> list[dict]:
    with connect() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM audit_exports").fetchall()]


def test_duel_audit_export_loser(client):
    responses = duel_audit_export_loser(client)
    codes = sorted(r.status_code for r in responses)

    # 见红点：修复前这里是 [404, 404]（或无锁时的 [200, 200]），都不是 [200, 409]。
    assert codes == [200, 409], [
        (r.status_code, r.text[:200]) for r in responses
    ]

    # 败方只记争用痕：恰好新增一条 contention_marks。
    marks = _marks()
    assert len(marks) == 1, marks
    mark = marks[0]
    assert mark["loser"] in ("admin", "writer")
    assert mark["winner"] in ("admin", "writer")
    assert mark["loser"] != mark["winner"]

    # 败方零正式改：只有胜方写了一条正式导出。
    exports = _official_exports()
    assert len(exports) == 1, "互斥下只允许胜方产生一条正式导出"

    # 导出内容与争用计数联查：导出败方行数 == 争用计数 == 1。
    h = {"Authorization": f"Bearer {_token(client, 'admin', 'admin123')}"}
    listing = client.get("/api/audit/export", headers=h).json()
    assert listing["contention_count"] == 1
    latest = listing["official"][0]
    assert latest["loser_count"] == 1
    assert len(latest["losers"]) == 1
    assert latest["losers"][0]["id"] == mark["id"]

    # 争用段与取舍段拆开。
    winner_resp = next(r for r in responses if r.status_code == 200)
    out = winner_resp.json()
    assert "contention_segment" in out or "losers" in out
    assert "decision_segment" in out or "items" in out


def test_duel_same_account_still_mutex_single_winner(client):
    """同账号双会话也必须互斥：锁是审计导出全局互斥，不按持有人重入放行。"""
    responses = duel_audit_export_loser(
        client,
        user_a=("admin", "admin123"),
        user_b=("admin", "admin123"),
    )
    codes = sorted(r.status_code for r in responses)
    assert codes == [200, 409], [(r.status_code, r.text[:200]) for r in responses]
    assert len(_official_exports()) == 1
    assert len(_marks()) == 1
