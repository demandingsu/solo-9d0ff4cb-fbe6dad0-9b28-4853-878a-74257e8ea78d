"""API 端到端测试：创建、多解、登记接回、更正/回退、移除与校验。"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def client(tmp_path, monkeypatch):
    db_path = tmp_path / "test.db"
    monkeypatch.setenv("NECKLACE_DB", str(db_path))

    from app import db as db_module
    from app.main import app

    monkeypatch.setattr(db_module, "DB_PATH", str(db_path))
    db_module.init_db(str(db_path))
    with TestClient(app) as c:
        yield c


def _create(client, base, segments):
    resp = client.post(
        "/api/work-orders",
        json={"base_colors": base, "segments": segments},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


# --------------------------------------------------------------------------- #
# 主流程：唯一推荐登记 -> 已接保留 -> 更正剩余珠段 -> 工单完成
# --------------------------------------------------------------------------- #
def test_register_then_correct_and_complete(client):
    data = _create(
        client,
        ["R", "G", "B", "R", "G", "Y"],
        [
            {"label": "S1", "colors": ["G", "B"]},  # 唯一位置 1-2
            {"label": "S2", "colors": ["R"]},       # 位置 0 或 3，多解
        ],
    )
    analysis = data["analysis"]
    assert analysis["solvable"]
    s1 = next(s for s in analysis["segments"] if s["label"] == "S1")
    s2 = next(s for s in analysis["segments"] if s["label"] == "S2")
    assert s1["status"] == "recommended"
    assert s1["recommended"]["start"] == 1
    assert s1["recommended"]["orientation"] == "forward"
    assert s2["status"] == "ambiguous"

    # 只登记推荐珠段
    resp = client.post(
        f"/api/work-orders/{data['work_order']['id']}/register", json={}
    )
    assert resp.status_code == 200, resp.text
    after = resp.json()
    connected = {c["label"]: c for c in after["connected"]}
    assert "S1" in connected
    assert connected["S1"]["start"] == 1
    assert connected["S1"]["orientation"] == "forward"

    # 已接珠段不能更正/移除
    wid = data["work_order"]["id"]
    resp = client.post(
        f"/api/work-orders/{wid}/segments/S1/correct",
        json={"colors": ["Y"]},
    )
    assert resp.status_code == 409
    resp = client.delete(f"/api/work-orders/{wid}/segments/S1")
    assert resp.status_code == 409

    # 更正未接的 S2：改为 Y 后位置 5 唯一 => 推荐
    resp = client.post(
        f"/api/work-orders/{wid}/segments/S2/correct",
        json={"colors": ["Y"]},
    )
    assert resp.status_code == 200, resp.text
    fixed = resp.json()
    s2b = next(s for s in fixed["segments"] if s["label"] == "S2")
    assert s2b["status"] == "recommended"
    assert s2b["recommended"]["start"] == 5
    # 已接的 S1 仍是原位置原朝向
    assert fixed["connected"][0]["label"] == "S1"
    assert fixed["connected"][0]["start"] == 1

    # 登记后工单完成
    resp = client.post(f"/api/work-orders/{wid}/register", json={})
    assert resp.status_code == 200
    done = resp.json()
    assert done["work_order_status"] == "completed"
    assert len(done["connected"]) == 2


def test_multi_solution_register_rejected(client):
    data = _create(
        client,
        ["R", "R", "G", "G"],
        [
            {"label": "S1", "colors": ["R"]},
            {"label": "S2", "colors": ["R"]},
        ],
    )
    assert data["analysis"]["solvable"]
    assert data["analysis"]["arrangement_count"] >= 2
    assert all(
        s["status"] == "ambiguous" for s in data["analysis"]["segments"]
    )
    resp = client.post(
        f"/api/work-orders/{data['work_order']['id']}/register", json={}
    )
    assert resp.status_code == 409


# --------------------------------------------------------------------------- #
# 更正无解 -> 自动退回，保留原工单与建议
# --------------------------------------------------------------------------- #
def test_correction_no_solution_rolls_back(client):
    data = _create(
        client,
        ["R", "G", "B", "R"],
        [
            {"label": "S1", "colors": ["G", "B"]},
            {"label": "S2", "colors": ["R"]},
        ],
    )
    wid = data["work_order"]["id"]

    # 把 S2 改成原串不存在的颜色 => 无解，必须退回
    resp = client.post(
        f"/api/work-orders/{wid}/segments/S2/correct",
        json={"colors": ["Y", "Y"]},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert "rollback" in body
    assert body["rollback"]["kept_colors"] == ["R"]
    assert body["rollback"]["rejected_colors"] == ["Y", "Y"]
    # 退回后工单仍可解，珠色保持原样
    assert body["solvable"]
    s2 = next(s for s in body["segments"] if s["label"] == "S2")
    assert s2["label"] == "S2"

    detail = client.get(f"/api/work-orders/{wid}").json()
    seg = next(s for s in detail["segments"] if s["label"] == "S2")
    assert seg["colors"] == ["R"] and seg["state"] == "pending"

    # 审计记录含 rollback
    audits = client.get(f"/api/work-orders/{wid}/corrections").json()[
        "corrections"
    ]
    actions = [a["action"] for a in audits]
    assert "rollback" in actions


def test_remove_pending_segment(client):
    data = _create(
        client,
        ["R", "G", "B"],
        [
            {"label": "S1", "colors": ["G", "B"]},
            {"label": "S2", "colors": ["R"]},
        ],
    )
    wid = data["work_order"]["id"]
    resp = client.delete(f"/api/work-orders/{wid}/segments/S2")
    assert resp.status_code == 200
    body = resp.json()
    assert len(body["segments"]) == 1
    detail = client.get(f"/api/work-orders/{wid}").json()
    s2 = next(s for s in detail["segments"] if s["label"] == "S2")
    assert s2["state"] == "removed"


def test_unplaceable_reason_returned(client):
    data = _create(
        client,
        ["R", "G", "B"],
        [{"label": "S1", "colors": ["Y", "Y"]}],
    )
    analysis = data["analysis"]
    assert not analysis["solvable"]
    assert analysis["reason_codes"][0]["code"] == "no_match"
    assert "摆不下" in analysis["summary"]
    # 无推荐时登记被拒
    resp = client.post(
        f"/api/work-orders/{data['work_order']['id']}/register", json={}
    )
    assert resp.status_code == 409


# --------------------------------------------------------------------------- #
# 入参校验
# --------------------------------------------------------------------------- #
def test_validation_limits(client):
    resp = client.post(
        "/api/work-orders",
        json={"base_colors": ["R"] * 81, "segments": []},
    )
    assert resp.status_code == 422

    resp = client.post(
        "/api/work-orders",
        json={
            "base_colors": ["R"],
            "segments": [
                {"label": f"S{i}", "colors": ["R"]} for i in range(9)
            ],
        },
    )
    assert resp.status_code == 422

    resp = client.post(
        "/api/work-orders",
        json={
            "base_colors": ["R", "G"],
            "segments": [
                {"label": "S1", "colors": ["R"]},
                {"label": "S1", "colors": ["G"]},
            ],
        },
    )
    assert resp.status_code == 422

    resp = client.post(
        "/api/work-orders",
        json={"base_colors": [], "segments": []},
    )
    assert resp.status_code == 422


def test_404_paths(client):
    assert client.get("/api/work-orders/9999").status_code == 404
    assert (
        client.post(
            "/api/work-orders/9999/segments/X/correct",
            json={"colors": ["R"]},
        ).status_code
        == 404
    )


def test_reversed_segment_end_to_end(client):
    # 段从记号端录 [B, G]，须调头才能与原串 [G, B] 吻合
    data = _create(
        client,
        ["R", "G", "B", "Y"],
        [{"label": "S1", "colors": ["B", "G"]}],
    )
    s1 = data["analysis"]["segments"][0]
    assert s1["status"] == "recommended"
    assert s1["recommended"]["orientation"] == "reversed"
    assert s1["recommended"]["start"] == 1


def test_multi_bead_palindrome_not_recommended_or_registrable(client):
    # 多珠回文段两种记号端朝向都吻合同一组珠位 => 不推荐，登记也被拒绝
    data = _create(
        client,
        ["R", "G", "G", "R", "B"],
        [{"label": "P", "colors": ["R", "G", "G", "R"]}],
    )
    ana = data["analysis"]
    assert ana["solvable"] and ana["arrangement_count"] == 2
    p = ana["segments"][0]
    assert p["status"] == "ambiguous" and p["recommended"] is None
    assert {(c["start"], c["orientation"]) for c in p["candidates"]} == {
        (0, "forward"),
        (0, "reversed"),
    }
    resp = client.post(
        f"/api/work-orders/{data['work_order']['id']}/register", json={}
    )
    assert resp.status_code == 409


def test_single_bead_still_recommended(client):
    # 单珠段同一珠位仍只算一种物理摆法，可正常推荐登记
    data = _create(client, ["R", "G", "B"], [{"label": "S1", "colors": ["G"]}])
    s1 = data["analysis"]["segments"][0]
    assert s1["status"] == "recommended" and s1["recommended"]["start"] == 1
    resp = client.post(
        f"/api/work-orders/{data['work_order']['id']}/register", json={}
    )
    assert resp.status_code == 200
    assert resp.json()["work_order_status"] == "completed"


def test_legacy_db_current_analysis_reflects_new_rules(client, monkeypatch):
    # 旧库中可能存在旧版按 forward 登记的已接多珠回文段与旧版分析快照：
    # 打开工单时须按新规则重算未接段建议，并把旧已接段的记号端朝向标为待核。
    import json

    from app import db as db_module

    data = _create(
        client,
        ["R", "G", "G", "R", "B", "Y"],
        [
            {"label": "P", "colors": ["R", "G", "G", "R"]},
            {"label": "Y", "colors": ["Y"]},
        ],
    )
    wid = data["work_order"]["id"]
    with db_module.connect() as conn:
        conn.execute(
            "UPDATE segments SET state = 'connected', connected_start = 0, "
            "connected_end = 3, connected_orientation = 'forward', "
            "orientation_verified = 0 "
            "WHERE work_order_id = ? AND label = 'P'",
            (wid,),
        )
        # 模拟旧库：分析快照无版本号，且缺少待核标记
        conn.execute(
            "INSERT INTO analyses (work_order_id, payload) VALUES (?, ?)",
            (wid, json.dumps({"solvable": True, "summary": "旧版分析"})),
        )
        conn.commit()

    detail = client.get(f"/api/work-orders/{wid}").json()
    ana = detail["latest_analysis"]
    assert ana["analysis_version"] == 2
    # 旧已接段占位保留，朝向待核
    p = next(c for c in ana["connected"] if c["label"] == "P")
    assert p["start"] == 0 and p["end"] == 3
    assert p["orientation"] == "forward"
    assert p["orientation_status"] == "pending_review"
    assert ana["orientation_pending_review"][0]["label"] == "P"
    # 详情中的珠段行也标出待核（仅已接段有朝向状态）
    seg_p = next(s for s in detail["segments"] if s["label"] == "P")
    assert seg_p["orientation_status"] == "pending_review"
    assert next(
        s for s in detail["segments"] if s["label"] == "Y"
    )["orientation_status"] is None
    # 其余待接段仍按剩余珠位（位置 4-5）分析，不受待核朝向影响
    y = next(s for s in ana["segments"] if s["label"] == "Y")
    assert y["status"] == "recommended" and y["recommended"]["start"] == 5


def test_legacy_migration_marks_only_multi_bead_palindromes(tmp_path):
    # 旧库缺 orientation_verified 列时原地迁移：多珠回文已接段标 0，
    # 单珠与非回文已接段保持 1，且原登记位置/朝向不变。
    import sqlite3

    from app.db import init_db

    path = tmp_path / "legacy.db"
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE work_orders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            base_colors TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'open',
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            updated_at TEXT NOT NULL DEFAULT (datetime('now'))
        );
        CREATE TABLE segments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            work_order_id INTEGER NOT NULL,
            label TEXT NOT NULL,
            colors TEXT NOT NULL,
            state TEXT NOT NULL DEFAULT 'pending',
            connected_start INTEGER,
            connected_end INTEGER,
            connected_orientation TEXT,
            updated_at TEXT NOT NULL DEFAULT (datetime('now')),
            UNIQUE(work_order_id, label)
        );
        CREATE TABLE analyses (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            work_order_id INTEGER NOT NULL,
            payload TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT (datetime('now'))
        );
        CREATE TABLE corrections (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            work_order_id INTEGER NOT NULL,
            segment_label TEXT NOT NULL,
            action TEXT NOT NULL,
            old_colors TEXT,
            new_colors TEXT,
            note TEXT,
            created_at TEXT NOT NULL DEFAULT (datetime('now'))
        );
        INSERT INTO work_orders (base_colors) VALUES ('["R","G","G","R"]');
        INSERT INTO segments
            (work_order_id, label, colors, state, connected_start, connected_end, connected_orientation)
        VALUES
            (1, 'P', '["R","G","G","R"]', 'connected', 0, 3, 'forward'),
            (1, 'Q', '["G"]', 'pending', NULL, NULL, NULL),
            (1, 'T', '["R","G"]', 'connected', 0, 1, 'forward');
        """
    )
    conn.commit()
    conn.close()

    init_db(str(path))

    conn = sqlite3.connect(path)
    rows = conn.execute(
        "SELECT label, connected_start, connected_end, "
        "connected_orientation, orientation_verified FROM segments"
    ).fetchall()
    conn.close()
    by_label = {
        r[0]: {
            "start": r[1],
            "end": r[2],
            "ori": r[3],
            "verified": r[4],
        }
        for r in rows
    }
    assert by_label["P"]["verified"] == 0
    assert (
        by_label["P"]["start"],
        by_label["P"]["end"],
        by_label["P"]["ori"],
    ) == (0, 3, "forward")
    assert by_label["Q"]["verified"] == 1
    assert by_label["T"]["verified"] == 1
