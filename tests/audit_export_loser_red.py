# -*- coding: utf-8 -*-
"""红测甲（grayroll-15）：审计导出必须带上争用败方痕。

点名夹具：「争用败方已存在但导出结果为空」。

正确性口径 · 甲路径（official）：
- 导出正式列表里必须能查到争用败方行；
- 导出败方行数必须与争用计数联查一致；
- 导出缺败方时，汇总正式口径零增，并拒写完成态（complete 不得为真）。

本文件在实现落地前必须见红：/api/audit 现网响应没有败方段，
/api/audit/export* 尚不存在，audit_exports* 表也不存在。
"""
from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

from app import app
from db import connect

FIXTURE_LOSER_EXPORT_EMPTY = "争用败方已存在但导出结果为空"


@pytest.fixture()
def client(tmp_path, monkeypatch):
    """每个用例独立临时库，避免共享 data/app.db 污染计数。"""
    monkeypatch.setattr("db.DB_PATH", tmp_path / "grayroll15_red_a.db")
    with TestClient(app) as c:
        yield c


def _headers(c: TestClient, username: str = "admin", password: str = "admin123") -> dict:
    r = c.post("/api/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def plant_loser_mark(
    lock_key: str = "duel.audit-export.fixture",
    loser: str = "fixture-loser-session",
    winner: str = "fixture-winner-session",
) -> int:
    """构造夹具状态：争用败方痕已落 contention_marks。"""
    with connect() as conn:
        cur = conn.execute(
            "INSERT INTO contention_marks(lock_key, loser, winner, created_at) "
            "VALUES (?, ?, ?, ?)",
            (lock_key, loser, winner, time.time()),
        )
        conn.commit()
        return int(cur.lastrowid)


def contention_total() -> int:
    with connect() as conn:
        return int(conn.execute("SELECT COUNT(*) c FROM contention_marks").fetchone()["c"])


@pytest.fixture()
def loser_export_empty(client):
    """夹具「争用败方已存在但导出结果为空」：先种一条败方争用痕。"""
    mark_id = plant_loser_mark()
    return {"mark_id": mark_id, "fixture": FIXTURE_LOSER_EXPORT_EMPTY}


@pytest.fixture(name=FIXTURE_LOSER_EXPORT_EMPTY)
def _zh_named_fixture(loser_export_empty):
    """题面中文夹具名的显式别名，供点名复现。"""
    return loser_export_empty


def test_named_fixture_is_called_out(争用败方已存在但导出结果为空):
    assert 争用败方已存在但导出结果为空["fixture"] == FIXTURE_LOSER_EXPORT_EMPTY
    assert 争用败方已存在但导出结果为空["mark_id"] > 0


def test_reproduce_loser_present_but_audit_result_empty(client, loser_export_empty):
    """复现：争用表里败方已存在，审计/导出结果的败方段却为空。"""
    mark_id = loser_export_empty["mark_id"]
    assert contention_total() == 1

    r = client.get("/api/audit", headers=_headers(client))
    assert r.status_code == 200, r.text
    body = r.json()
    loser_segment = (
        body.get("losers")
        or body.get("contention")
        or body.get("contention_marks")
        or []
    )
    hit = [row for row in loser_segment if row.get("id") == mark_id]
    assert hit, (
        "夹具「争用败方已存在但导出结果为空」复现成功："
        "审计结果的争用败方段里找不到已存在的败方行（败方仍为空）"
    )


def test_jia_official_export_list_keeps_loser_rows(client, loser_export_empty):
    """甲路径：正式导出必须带齐争用败方行，且与争用计数一致。"""
    h = _headers(client)
    extra = plant_loser_mark(
        lock_key="flag-release:9:9", loser="writer-duel", winner="admin-duel"
    )
    total = contention_total()
    assert total == 2

    r = client.post(
        "/api/audit/export",
        headers=h,
        json={"use_shadow": False, "summary": "甲路径正式审计导出"},
    )
    assert r.status_code == 200, r.text
    out = r.json()
    assert out.get("mode") == "official"

    body_losers = out.get("losers") or out.get("contention_marks") or []
    assert len(body_losers) == total, "导出体争用段败方行数必须等于争用计数"

    listing = client.get("/api/audit/export", headers=h)
    assert listing.status_code == 200, listing.text
    data = listing.json()
    official = data.get("official") or data.get("items") or []
    assert official, "导出正式列表不能为空"
    latest = official[0]
    assert latest.get("status") in ("complete", "completed", "done")

    row_ids = {row["id"] for row in latest.get("losers", [])}
    assert loser_export_empty["mark_id"] in row_ids
    assert extra in row_ids
    assert latest.get("loser_count") == total
    assert data.get("contention_count") == total

    summary = data["summary"]
    assert summary.get("complete") is True, "败方行齐全且联查一致，汇总才允许标完成"
    assert summary.get("reconciled") is True


def test_jia_gate_refuses_complete_when_export_misses_losers(client):
    """甲路径收口：导出缺败方 → 汇总不得为完成态，补完成请求被拒，正式口径零增。"""
    h = _headers(client)
    plant_loser_mark()  # 当前争用计数 = 1

    # 直接构造一条“丢了败方行却自称完成”的旧假绿导出。
    with connect() as conn:
        cur = conn.execute(
            """
            INSERT INTO audit_exports(
                status, official, summary, lock_key,
                contention_count, loser_count, audit_count,
                complete, completed, reviewed, reconciled,
                payload_json, created_at, created_by, completed_at
            ) VALUES ('complete', 1, ?, 'audit-export:mutex',
                      1, 0, 0, 1, 1, 1, 1, '{}', ?, 'fake-green', ?)
            """,
            ("缺败方行的假完成汇总", time.time(), time.time()),
        )
        bad_id = int(cur.lastrowid)
        conn.commit()

    with connect() as conn:
        before_rows = conn.execute("SELECT COUNT(*) c FROM audit_exports").fetchone()["c"]

    summary = client.get("/api/audit/export/summary", headers=h)
    assert summary.status_code == 200, summary.text
    s = summary.json()
    assert s.get("complete") is False, "缺败方行的导出不得让汇总标完成"
    assert s.get("reconciled") is False

    done = client.post(f"/api/audit/export/{bad_id}/complete", headers=h, json={})
    assert done.status_code in (409, 422), done.text

    with connect() as conn:
        after_rows = conn.execute("SELECT COUNT(*) c FROM audit_exports").fetchone()["c"]
        still = conn.execute(
            "SELECT complete, status FROM audit_exports WHERE id=?", (bad_id,)
        ).fetchone()
    assert after_rows == before_rows, "拒写完成态时正式导出/**汇总正式口径必须零增"
    assert still["status"] != "complete" or int(still["complete"]) == 0
