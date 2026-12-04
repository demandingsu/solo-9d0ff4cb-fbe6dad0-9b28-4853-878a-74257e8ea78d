"""SQLite 持久化层。

每个工单（work_order）保存原串珠色；珠段（segment）分两种生命周期：

* ``pending`` 未接：可更正珠色、可移除；
* ``connected`` 已接：按登记时的位置与朝向固定保留，成为后续分析的障碍位。
"""

from __future__ import annotations

import json
import os
import sqlite3
from contextlib import contextmanager
from typing import Any, Iterator, Optional

DB_PATH = os.environ.get("NECKLACE_DB", "/data/necklace.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS work_orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    base_colors TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open',          -- open | completed
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS segments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    work_order_id INTEGER NOT NULL REFERENCES work_orders(id),
    label TEXT NOT NULL,
    colors TEXT NOT NULL,                         -- JSON 数组，记号端起
    state TEXT NOT NULL DEFAULT 'pending',        -- pending | connected | removed
    connected_start INTEGER,
    connected_end INTEGER,
    connected_orientation TEXT,                   -- 登记时的原始朝向，保留不改写
    orientation_verified INTEGER NOT NULL DEFAULT 1,  -- 0=记号端朝向待核（旧版多珠回文段）
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE(work_order_id, label)
);

CREATE TABLE IF NOT EXISTS analyses (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    work_order_id INTEGER NOT NULL REFERENCES work_orders(id),
    payload TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS corrections (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    work_order_id INTEGER NOT NULL REFERENCES work_orders(id),
    segment_label TEXT NOT NULL,
    action TEXT NOT NULL,                        -- correct | remove | rollback
    old_colors TEXT,
    new_colors TEXT,
    note TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
"""


def connect(db_path: Optional[str] = None) -> sqlite3.Connection:
    path = db_path or DB_PATH
    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db(db_path: Optional[str] = None) -> None:
    with connect(db_path) as conn:
        conn.executescript(SCHEMA)
        _migrate(conn)


def _migrate(conn: sqlite3.Connection) -> None:
    """升级已有 SQLite 工单库（旧库缺列时原地补列，不重建表）。

    旧版把多珠回文段的正向/调头视为同一物理摆法，可能按 ``forward`` 推荐并登记。
    补列时把**旧版已接**的这类多珠段标为“记号端朝向待核”（``orientation_verified=0``），
    保留其原登记位置与占位；单珠段在旧版只有一种物理摆法，不在此列。
    """
    columns = {
        row["name"] for row in conn.execute("PRAGMA table_info(segments)")
    }
    if "orientation_verified" in columns:
        return

    conn.execute(
        "ALTER TABLE segments ADD COLUMN orientation_verified "
        "INTEGER NOT NULL DEFAULT 1"
    )
    rows = conn.execute(
        "SELECT id, colors FROM segments WHERE state = 'connected'"
    ).fetchall()
    for row in rows:
        colors = load_colors(row["colors"])
        # 多珠回文段：正序与逆序珠色相同，旧版未区分记号端在左/在右
        if len(colors) > 1 and colors == list(reversed(colors)):
            conn.execute(
                "UPDATE segments SET orientation_verified = 0 WHERE id = ?",
                (row["id"],),
            )


@contextmanager
def get_conn() -> Iterator[sqlite3.Connection]:
    conn = connect()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


# --------------------------------------------------------------------------- #
# 序列化辅助
# --------------------------------------------------------------------------- #
def dump_colors(colors: list[str]) -> str:
    return json.dumps(colors, ensure_ascii=False)


def load_colors(raw: str) -> list[str]:
    return json.loads(raw)


def row_to_work_order(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "base_colors": load_colors(row["base_colors"]),
        "status": row["status"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def row_to_segment(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "work_order_id": row["work_order_id"],
        "label": row["label"],
        "colors": load_colors(row["colors"]),
        "state": row["state"],
        "connected_start": row["connected_start"],
        "connected_end": row["connected_end"],
        "connected_orientation": row["connected_orientation"],
        "orientation_verified": bool(row["orientation_verified"]),
        "orientation_status": (
            ("verified" if row["orientation_verified"] else "pending_review")
            if row["state"] == "connected"
            else None
        ),
        "updated_at": row["updated_at"],
    }
