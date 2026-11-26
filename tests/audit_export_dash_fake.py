# -*- coding: utf-8 -*-
"""红测乙（grayroll-15）：总览不得把“未升正的审计导出影子草案”当成已复核。

正确性口径 · 乙路径（shadow）：
- 败方可见性先落影子导出草案（audit_export_shadows, status=open）；
- 正式导出列表零改，待升正；
- 总览/汇总的已复核口径不得把 open 草案计入；
- 升正原子落正式导出后，才允许计入已复核并参与联查。
"""
from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

from app import app
from db import connect


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setattr("db.DB_PATH", tmp_path / "grayroll15_red_b.db")
    with TestClient(app) as c:
        yield c


def _headers(c: TestClient, username: str = "admin", password: str = "admin123") -> dict:
    r = c.post("/api/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def _plant_loser(loser: str = "dash-loser") -> int:
    with connect() as conn:
        cur = conn.execute(
            "INSERT INTO contention_marks(lock_key, loser, winner, created_at) "
            "VALUES ('audit-export:mutex', ?, 'dash-winner', ?)",
            (loser, time.time()),
        )
        conn.commit()
        return int(cur.lastrowid)


def _reviewed(body: dict) -> int:
    """从总览响应里取“已复核导出数”，兼容几种命名。"""
    if isinstance(body.get("audit_export"), dict):
        block = body["audit_export"]
        for key in ("reviewed_count", "reviewed_exports", "reviewed"):
            if key in block:
                return int(block[key])
    for key in (
        "audit_exports_reviewed",
        "reviewed_exports",
        "audit_export_reviewed",
        "audit_exports_reviewed_count",
    ):
        if key in body:
            return int(body[key])
    raise AssertionError(f"总览缺少已复核审计导出计数字段: {sorted(body.keys())}")


def test_dashboard_does_not_review_unpromoted_export_draft(client):
    h = _headers(client)
    mark_id = _plant_loser()

    dash0 = client.get("/api/dashboard", headers=h)
    assert dash0.status_code == 200, dash0.text
    reviewed_before = _reviewed(dash0.json())
    assert reviewed_before == 0

    # 乙路径：只写影子导出草案，败方痕进草案，正式列表零改。
    r = client.post(
        "/api/audit/export",
        headers=h,
        json={"use_shadow": True, "summary": "乙路径影子审计导出草案"},
    )
    assert r.status_code == 200, r.text
    draft = r.json()
    assert draft.get("mode") == "shadow"
    sid = draft["id"]
    assert draft.get("status") in ("open", "draft")
    assert draft.get("reviewed") is False

    listing = client.get("/api/audit/export", headers=h).json()
    assert listing.get("official") == [], "草案未升正前，正式导出列表必须零改"
    shadows = listing.get("shadows") or listing.get("drafts") or []
    assert shadows and shadows[0]["status"] == "open"
    assert shadows[0].get("reviewed") is False
    assert len(shadows[0].get("losers", [])) == 1, "影子草案也必须让败方可见"

    # 关键假绿断言：总览不得把 open 草案当成已复核。
    dash1 = client.get("/api/dashboard", headers=h)
    assert dash1.status_code == 200, dash1.text
    body1 = dash1.json()
    assert _reviewed(body1) == reviewed_before, "未升正草案不得增加已复核数"

    block = body1.get("audit_export") or body1.get("audit_export_summary") or {}
    open_drafts = (
        block.get("open_drafts", block.get("open_export_drafts"))
        if isinstance(block, dict)
        else None
    )
    if open_drafts is None:
        open_drafts = body1.get("open_export_drafts", body1.get("audit_export_open_drafts", 0))
    assert int(open_drafts) >= 1
    assert body1.get("audit_export_complete", block.get("complete")) in (False, None) or (
        block and block.get("complete") is False
    )

    # 升正之后才计复核，且败方行数与争用计数联查一致。
    p = client.post(f"/api/audit/export/shadow/{sid}/promote", headers=h, json={})
    assert p.status_code == 200, p.text
    promoted = p.json()
    assert promoted.get("mode") == "official"

    dash2 = client.get("/api/dashboard", headers=h).json()
    assert _reviewed(dash2) == reviewed_before + 1, "升正后才允许计一次复核"
    assert int(dash2.get("contention_count", -1)) == 1

    listing2 = client.get("/api/audit/export", headers=h).json()
    latest = listing2["official"][0]
    assert latest["status"] in ("complete", "completed", "done")
    assert len(latest.get("losers", [])) == 1
    # 快照子表 PK 已与争用痕 id 不同，但败方行 id 必须仍是争用痕本体 id。
    assert latest["losers"][0]["id"] == mark_id
    assert latest["losers"][0]["export_ref"] == latest["id"]
    assert listing2["summary"]["reconciled"] is True
    assert listing2["summary"]["complete"] is True
