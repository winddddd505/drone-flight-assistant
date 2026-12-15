"""保存和读取已确认的任务版本及评估快照。"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from src.workflows.checkpointer import DEFAULT_DB_PATH
from src.workflows.intent_state import IntentState

_SCHEMA = """
CREATE TABLE IF NOT EXISTS task_records (
    task_id TEXT PRIMARY KEY,
    thread_id TEXT NOT NULL,
    current_revision INTEGER NOT NULL,
    task_status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS task_number_sequence (
    task_no INTEGER PRIMARY KEY AUTOINCREMENT
);
CREATE TABLE IF NOT EXISTS task_revisions (
    task_id TEXT NOT NULL REFERENCES task_records(task_id),
    revision INTEGER NOT NULL,
    snapshot TEXT NOT NULL,
    changed_fields TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (task_id, revision)
);
CREATE TABLE IF NOT EXISTS evaluation_records (
    evaluation_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    revision INTEGER NOT NULL,
    evaluation_status TEXT NOT NULL,
    input_snapshot TEXT NOT NULL,
    weather_snapshot TEXT NOT NULL,
    sensor_snapshot TEXT NOT NULL,
    result_snapshot TEXT NOT NULL,
    report_id TEXT,
    created_at TEXT NOT NULL,
    FOREIGN KEY (task_id, revision) REFERENCES task_revisions(task_id, revision)
);
CREATE INDEX IF NOT EXISTS idx_evaluation_revision
    ON evaluation_records(task_id, revision);
"""

_JSON_FIELDS = {
    "snapshot", "changed_fields", "input_snapshot", "weather_snapshot",
    "sensor_snapshot", "result_snapshot",
}


def _encode(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


def _decode(row: sqlite3.Row) -> dict[str, Any]:
    return {
        key: json.loads(value) if key in _JSON_FIELDS else value
        for key, value in dict(row).items()
    }


class TaskHistory:
    """本地历史任务查询入口，使用与工作流检查点相同的 SQLite 文件。"""

    def __init__(self, db_path: str | Path = DEFAULT_DB_PATH) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connection() as db:
            db.executescript(_SCHEMA)
            self._ensure_task_numbers(db)

    @staticmethod
    def _ensure_task_numbers(db: sqlite3.Connection) -> None:
        """为旧数据库补充稳定短编号，并建立唯一索引。"""
        columns = {row[1] for row in db.execute("PRAGMA table_info(task_records)")}
        if "task_no" not in columns:
            db.execute("ALTER TABLE task_records ADD COLUMN task_no INTEGER")
        rows = db.execute(
            "SELECT task_id FROM task_records WHERE task_no IS NULL ORDER BY created_at, task_id"
        ).fetchall()
        next_no = db.execute("SELECT COALESCE(MAX(task_no), 0) + 1 FROM task_records").fetchone()[0]
        for row in rows:
            db.execute(
                "UPDATE task_records SET task_no = ? WHERE task_id = ?",
                (next_no, row[0]),
            )
            next_no += 1
        db.execute(
            """
            INSERT OR IGNORE INTO task_number_sequence (task_no)
            SELECT task_no FROM task_records WHERE task_no IS NOT NULL
            """
        )
        db.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_task_records_task_no ON task_records(task_no)"
        )

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        with closing(sqlite3.connect(self.db_path)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys = ON")
            yield db

    @staticmethod
    def _save_revision(
        db: sqlite3.Connection, thread_id: str, state: IntentState, now: str
    ) -> int:
        task_id, revision = state["task_id"], state["task_revision"]
        snapshot = state["confirmed_draft"]
        stored_task = db.execute(
            "SELECT task_no FROM task_records WHERE task_id = ?", (task_id,)
        ).fetchone()
        if stored_task is not None:
            task_no = stored_task["task_no"]
        else:
            task_no = db.execute(
                "INSERT INTO task_number_sequence DEFAULT VALUES"
            ).lastrowid
        db.execute(
            """
            INSERT INTO task_records
                (task_id, task_no, thread_id, current_revision, task_status, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (task_id) DO UPDATE SET
                current_revision = excluded.current_revision,
                task_status = excluded.task_status,
                updated_at = excluded.updated_at
            WHERE task_records.thread_id = excluded.thread_id
              AND task_records.current_revision < excluded.current_revision
            """,
            (task_id, task_no, thread_id, revision, state["task_status"], now, now),
        )
        db.execute(
            """
            INSERT INTO task_revisions (task_id, revision, snapshot, changed_fields, created_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT (task_id, revision) DO NOTHING
            """,
            (
                task_id, revision, _encode(snapshot),
                _encode(state.get("changed_fields", [])), now,
            ),
        )
        stored = db.execute(
            """
            SELECT task_records.thread_id, task_revisions.snapshot
            FROM task_revisions JOIN task_records USING (task_id)
            WHERE task_id = ? AND revision = ?
            """,
            (task_id, revision),
        ).fetchone()
        if stored["thread_id"] != thread_id or json.loads(stored["snapshot"]) != snapshot:
            raise ValueError("同一任务版本已保存其他参数，请重新加载任务后再修改。")
        return task_no

    def save_revision(self, thread_id: str, state: IntentState) -> int:
        """保存已确认的任务参数，重试时保留同版本的原始快照。"""
        with self._connection() as db:
            return self._save_revision(
                db, thread_id, state, datetime.now(timezone.utc).isoformat()
            )

    def get_evaluation(self, evaluation_id: str) -> dict[str, Any] | None:
        """按评估编号读取结果，用于恢复已写入但尚未保存检查点的运行。"""
        with self._connection() as db:
            row = db.execute(
                "SELECT * FROM evaluation_records WHERE evaluation_id = ?", (evaluation_id,)
            ).fetchone()
            return _decode(row) if row is not None else None

    def save_evaluation(
        self,
        thread_id: str,
        state: IntentState,
        evaluation_id: str,
        inputs: dict[str, Any],
    ) -> dict[str, Any]:
        """保存评估及实际使用的数据，并更新当前历史任务的状态。"""
        now = datetime.now(timezone.utc).isoformat()
        task_id, revision = state["task_id"], state["task_revision"]
        result = state["flight_result"]
        with self._connection() as db:
            self._save_revision(db, thread_id, state, now)
            inserted = db.execute(
                """
                INSERT INTO evaluation_records
                    (evaluation_id, task_id, revision, evaluation_status, input_snapshot,
                     weather_snapshot, sensor_snapshot, result_snapshot, report_id, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (evaluation_id) DO NOTHING
                """,
                (
                    evaluation_id, task_id, revision, state["evaluation_status"], _encode(inputs),
                    _encode(result.get("weather_data", inputs["weather_data"])),
                    _encode(result.get("sensor_data", inputs["sensor_data"])),
                    _encode(result), state.get("report_id"), now,
                ),
            ).rowcount
            if inserted:
                db.execute(
                    """
                    UPDATE task_records SET task_status = ?, updated_at = ?
                    WHERE task_id = ? AND current_revision = ?
                    """,
                    (state["task_status"], now, task_id, revision),
                )
            row = db.execute(
                "SELECT * FROM evaluation_records WHERE evaluation_id = ?", (evaluation_id,)
            ).fetchone()
            return _decode(row)

    def get_task(self, task_id: str) -> dict[str, Any] | None:
        """按编号读取任务、已归档的参数版本及每次评估。"""
        with self._connection() as db:
            db.execute("BEGIN")
            task = db.execute("SELECT * FROM task_records WHERE task_id = ?", (task_id,)).fetchone()
            if task is None:
                return None
            revisions = db.execute(
                "SELECT * FROM task_revisions WHERE task_id = ? ORDER BY revision", (task_id,)
            )
            evaluations = db.execute(
                """
                SELECT * FROM evaluation_records WHERE task_id = ?
                ORDER BY revision, created_at, evaluation_id
                """,
                (task_id,),
            )
            return {
                **dict(task),
                "revisions": [_decode(row) for row in revisions],
                "evaluations": [_decode(row) for row in evaluations],
            }

    def list_tasks(self, limit: int = 10) -> list[dict[str, Any]]:
        """按最近更新时间返回已确认任务摘要。"""
        with self._connection() as db:
            rows = db.execute(
                """
                SELECT task_id, task_no, thread_id, current_revision, task_status,
                       created_at, updated_at
                FROM task_records
                ORDER BY updated_at DESC, task_id DESC
                LIMIT ?
                """,
                (limit,),
            )
            return [dict(row) for row in rows]

    def get_thread_id(self, task_id: str) -> str | None:
        """将前端持有的任务编号解析为 LangGraph 会话线程。"""
        with self._connection() as db:
            row = db.execute(
                "SELECT thread_id FROM task_records WHERE task_id = ?", (task_id,)
            ).fetchone()
            return row["thread_id"] if row is not None else None
