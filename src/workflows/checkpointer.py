"""飞行任务收集主图的本地 SQLite 检查点。"""

from __future__ import annotations

import asyncio
import sqlite3
from collections.abc import AsyncIterator, Iterator, Sequence
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import (
    WRITES_IDX_MAP,
    BaseCheckpointSaver,
    ChannelVersions,
    Checkpoint,
    CheckpointMetadata,
    CheckpointTuple,
    get_checkpoint_id,
    get_checkpoint_metadata,
)

DEFAULT_DB_PATH = Path(__file__).resolve().parents[2] / "data" / "agent_memory.db"


class SQLiteCheckpointer(BaseCheckpointSaver[int]):
    """按会话保存图状态，供同步和异步对话共同使用。"""

    def __init__(self, db_path: str | Path = DEFAULT_DB_PATH) -> None:
        super().__init__()
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connection() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS checkpoints (
                    thread_id TEXT NOT NULL,
                    checkpoint_ns TEXT NOT NULL,
                    checkpoint_id TEXT NOT NULL,
                    parent_id TEXT,
                    checkpoint_type TEXT NOT NULL,
                    checkpoint BLOB NOT NULL,
                    metadata_type TEXT NOT NULL,
                    metadata BLOB NOT NULL,
                    PRIMARY KEY (thread_id, checkpoint_ns, checkpoint_id)
                );
                CREATE TABLE IF NOT EXISTS writes (
                    thread_id TEXT NOT NULL,
                    checkpoint_ns TEXT NOT NULL,
                    checkpoint_id TEXT NOT NULL,
                    task_id TEXT NOT NULL,
                    idx INTEGER NOT NULL,
                    channel TEXT NOT NULL,
                    value_type TEXT NOT NULL,
                    value BLOB NOT NULL,
                    PRIMARY KEY (thread_id, checkpoint_ns, checkpoint_id, task_id, idx)
                );
            """)

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        with closing(sqlite3.connect(self.db_path)) as db, db:
            yield db

    @staticmethod
    def _config(thread_id: str, namespace: str, checkpoint_id: str) -> RunnableConfig:
        return {
            "configurable": {
                "thread_id": thread_id,
                "checkpoint_ns": namespace,
                "checkpoint_id": checkpoint_id,
            },
        }

    def get_tuple(self, config: RunnableConfig) -> CheckpointTuple | None:
        scoped_config = {
            **config,
            "configurable": {"checkpoint_ns": "", **config["configurable"]},
        }
        return next(self.list(scoped_config, limit=1), None)

    def list(
        self,
        config: RunnableConfig | None,
        *,
        filter: dict[str, Any] | None = None,
        before: RunnableConfig | None = None,
        limit: int | None = None,
    ) -> Iterator[CheckpointTuple]:
        scope = config["configurable"] if config else {}
        filters = {
            "thread_id": scope.get("thread_id"),
            "checkpoint_ns": scope.get("checkpoint_ns"),
            "checkpoint_id": scope.get("checkpoint_id"),
        }
        clauses = [f"{key} = ?" for key, value in filters.items() if value is not None]
        parameters = [value for value in filters.values() if value is not None]
        if before and (before_id := get_checkpoint_id(before)):
            clauses.append("checkpoint_id < ?")
            parameters.append(before_id)
        query = """
            SELECT thread_id, checkpoint_ns, checkpoint_id, parent_id,
                   checkpoint_type, checkpoint, metadata_type, metadata
            FROM checkpoints
        """
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        query += " ORDER BY checkpoint_id DESC"
        with self._connection() as db:
            for row in db.execute(query, parameters):
                if limit is not None and limit <= 0:
                    return
                thread_id, namespace, checkpoint_id, parent_id, kind, data, meta_kind, meta = row
                metadata = self.serde.loads_typed((meta_kind, meta))
                if filter and any(metadata.get(key) != value for key, value in filter.items()):
                    continue
                writes = db.execute(
                    """
                    SELECT task_id, channel, value_type, value FROM writes
                    WHERE thread_id = ? AND checkpoint_ns = ? AND checkpoint_id = ?
                    ORDER BY task_id, idx
                    """,
                    (thread_id, namespace, checkpoint_id),
                )
                yield CheckpointTuple(
                    config=self._config(thread_id, namespace, checkpoint_id),
                    checkpoint=self.serde.loads_typed((kind, data)),
                    metadata=metadata,
                    parent_config=self._config(thread_id, namespace, parent_id) if parent_id else None,
                    pending_writes=[
                        (task, channel, self.serde.loads_typed((write_kind, value)))
                        for task, channel, write_kind, value in writes
                    ],
                )
                if limit is not None:
                    limit -= 1

    def put(
        self,
        config: RunnableConfig,
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> RunnableConfig:
        scope = config["configurable"]
        thread_id = scope["thread_id"]
        namespace = scope.get("checkpoint_ns", "")
        checkpoint_id = checkpoint["id"]
        with self._connection() as db:
            db.execute(
                "INSERT OR REPLACE INTO checkpoints VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    thread_id, namespace, checkpoint_id, get_checkpoint_id(config),
                    *self.serde.dumps_typed(checkpoint),
                    *self.serde.dumps_typed(get_checkpoint_metadata(config, metadata)),
                ),
            )
        return self._config(thread_id, namespace, checkpoint_id)

    def put_writes(
        self,
        config: RunnableConfig,
        writes: Sequence[tuple[str, Any]],
        task_id: str,
        task_path: str = "",
    ) -> None:
        scope = config["configurable"]
        key = (scope["thread_id"], scope.get("checkpoint_ns", ""), scope["checkpoint_id"])
        with self._connection() as db:
            for index, (channel, value) in enumerate(writes):
                write_index = WRITES_IDX_MAP.get(channel, index)
                if write_index < 0:
                    query = "INSERT OR REPLACE INTO writes VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
                else:
                    query = "INSERT OR IGNORE INTO writes VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
                db.execute(
                    query,
                    (*key, task_id, write_index, channel, *self.serde.dumps_typed(value)),
                )

    def delete_thread(self, thread_id: str) -> None:
        """同时清除会话的检查点与中间状态。"""
        with self._connection() as db:
            db.execute("DELETE FROM writes WHERE thread_id = ?", (thread_id,))
            db.execute("DELETE FROM checkpoints WHERE thread_id = ?", (thread_id,))

    async def aget_tuple(self, config: RunnableConfig) -> CheckpointTuple | None:
        return await asyncio.to_thread(self.get_tuple, config)

    async def alist(
        self,
        config: RunnableConfig | None,
        *,
        filter: dict[str, Any] | None = None,
        before: RunnableConfig | None = None,
        limit: int | None = None,
    ) -> AsyncIterator[CheckpointTuple]:
        rows = await asyncio.to_thread(
            lambda: list(self.list(config, filter=filter, before=before, limit=limit))
        )
        for row in rows:
            yield row

    async def aput(
        self,
        config: RunnableConfig,
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> RunnableConfig:
        return await asyncio.to_thread(self.put, config, checkpoint, metadata, new_versions)

    async def aput_writes(
        self,
        config: RunnableConfig,
        writes: Sequence[tuple[str, Any]],
        task_id: str,
        task_path: str = "",
    ) -> None:
        await asyncio.to_thread(self.put_writes, config, writes, task_id, task_path)

    async def adelete_thread(self, thread_id: str) -> None:
        await asyncio.to_thread(self.delete_thread, thread_id)
