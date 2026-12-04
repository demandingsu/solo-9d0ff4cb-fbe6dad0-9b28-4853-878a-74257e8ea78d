"""构造旧版 SQLite 工单库，供验证“打开旧工单按新规则显示建议”。

旧版库特征：segments 表没有 ``orientation_verified`` 列；analysis 快照无版本号。
示例工单包含一个旧版已接的多珠回文段（按 forward 登记）、一个旧版已接的单珠段，
以及一个待接单珠段，用来看新规则如何只对多珠回文段标“记号端朝向待核”，
其余待接段仍按剩余珠位分析。

用法:
    python scripts/seed_legacy_db.py /tmp/legacy.db
    NECKLACE_DB=/tmp/legacy.db uvicorn app.main:app --port 8000
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys

LEGACY_SCHEMA = """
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
"""


def seed(path: str) -> None:
    if os.path.exists(path):
        os.remove(path)
    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.executescript(LEGACY_SCHEMA)
    conn.execute(
        "INSERT INTO work_orders (base_colors, status) VALUES (?, 'open')",
        (json.dumps(["R", "G", "G", "R", "B", "Y"]),),
    )
    wid = conn.execute("SELECT MAX(id) FROM work_orders").fetchone()[0]
    conn.executemany(
        "INSERT INTO segments (work_order_id, label, colors, state, "
        "connected_start, connected_end, connected_orientation) VALUES (?,?,?,?,?,?,?)",
        [
            # 旧版把多珠回文段按 forward 推荐并登记（实际记号端可能在右）
            (wid, "P", json.dumps(["R", "G", "G", "R"]), "connected", 0, 3, "forward"),
            # 旧版单珠段：同珠位只有一种物理摆法，无需待核
            (wid, "U", json.dumps(["B"]), "connected", 4, 4, "forward"),
            # 待接单珠段，仍在剩余珠位 5
            (wid, "Y", json.dumps(["Y"]), "pending", None, None, None),
        ],
    )
    conn.execute(
        "INSERT INTO analyses (work_order_id, payload) VALUES (?, ?)",
        (
            wid,
            json.dumps(
                {
                    "solvable": True,
                    "summary": "旧版分析：P 与 U 已接，Y 待接",
                    "segments": [{"label": "Y", "status": "ambiguous"}],
                },
                ensure_ascii=False,
            ),
        ),
    )
    conn.commit()
    conn.close()
    print(f"seeded legacy work order id={wid} at {path}")


if __name__ == "__main__":
    seed(sys.argv[1] if len(sys.argv) > 1 else "/tmp/legacy_necklace.db")
