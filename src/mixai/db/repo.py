"""Repository —— SQLite 的唯一读写入口。

契约规范 v1.0 第 4 节：所有写操作必须走本类，业务代码不得裸 ``execute``。
本模块负责：

- 记录的 JSON 序列化/反序列化（UTF-8、键排序、紧凑分隔符，保证可重放）；
- 表注册（``tables``）、记录（``records``）、运行（``runs``）与步骤（``steps``）读写；
- 一次 run 一个事务（:meth:`Repository.run_tx`），``steps`` 批量插入且可幂等重放；
- ``_meta`` 键值读写。

并发：每个线程持有各自的 :class:`Repository`；WAL 下多读单写，写锁由
``busy_timeout=5000`` 等待。
"""
from __future__ import annotations

import json
import sqlite3
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any, Iterable, Iterator, Mapping, Sequence

from ..contracts import ErrorCode, PackManifest, Step
from .conn import DbError, connect, transaction
from .migrate import ensure_schema

RUN_RUNNING = "running"
RUN_COMPLETED = "completed"
RUN_FAILED = "failed"
RUN_ABORTED = "aborted"

_JSON_KWARGS: dict[str, Any] = {
    "ensure_ascii": False,
    "sort_keys": True,
    "separators": (",", ":"),
}


class RecordNotFound(DbError):
    """指定 ``records.id`` 不存在。"""

    code = ErrorCode.NOT_FOUND.value


class RunNotFound(DbError):
    """指定 ``runs.id`` 不存在。"""

    code = ErrorCode.NOT_FOUND.value


@dataclass(frozen=True)
class Record:
    """一条记录；``data`` 已从 ``data_json`` 反序列化。"""

    id: int
    table_id: str
    data: dict[str, Any]
    updated_at: float


def _json_default(obj: Any) -> Any:
    if isinstance(obj, Enum):
        return obj.value
    if isinstance(obj, (set, frozenset)):
        return sorted(obj)
    raise TypeError(f"不支持序列化为 JSON 的类型: {type(obj).__name__}")


def _dump_json(value: Any, *, what: str) -> str:
    try:
        return json.dumps(value, default=_json_default, **_JSON_KWARGS)
    except (TypeError, ValueError) as exc:
        raise DbError(f"{what} 不是合法 JSON: {exc}", code=ErrorCode.INVALID.value) from exc


def _dump_mapping(value: Mapping[str, Any] | str | None, *, what: str) -> str:
    """对象 → 规范化 JSON 文本；``None`` 视为空对象。"""
    if value is None:
        return "{}"
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError as exc:
            raise DbError(f"{what} 不是合法 JSON: {exc}", code=ErrorCode.INVALID.value) from exc
        if not isinstance(parsed, dict):
            raise DbError(f"{what} 必须是 JSON 对象", code=ErrorCode.INVALID.value)
        return _dump_json(parsed, what=what)
    if not isinstance(value, Mapping):
        raise DbError(f"{what} 必须是映射或 JSON 文本", code=ErrorCode.INVALID.value)
    return _dump_json(dict(value), what=what)


def _load_mapping(text: str | None, *, what: str) -> dict[str, Any]:
    if text is None:
        return {}
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        raise DbError(
            f"数据库中的 {what} 已损坏: {exc}", code=ErrorCode.INTERNAL.value
        ) from exc
    if not isinstance(parsed, dict):
        raise DbError(f"数据库中的 {what} 不是 JSON 对象", code=ErrorCode.INTERNAL.value)
    return parsed


def _dump_schema(schema_json: Mapping[str, Any] | str | None) -> str:
    if schema_json is None:
        return "{}"
    if isinstance(schema_json, str):
        try:
            parsed = json.loads(schema_json)
        except json.JSONDecodeError as exc:
            raise DbError(
                f"table schema_json 不是合法 JSON: {exc}", code=ErrorCode.INVALID.value
            ) from exc
        return _dump_json(parsed, what="table schema_json")
    if not isinstance(schema_json, Mapping):
        raise DbError("table schema_json 必须是映射或 JSON 文本", code=ErrorCode.INVALID.value)
    return _dump_json(dict(schema_json), what="table schema_json")


def _pack_text(pack: str | Mapping[str, Any] | PackManifest | None) -> str | None:
    if pack is None:
        return None
    if isinstance(pack, str):
        return pack
    if isinstance(pack, PackManifest):
        return pack.name
    if isinstance(pack, Mapping):
        name = pack.get("name")
        if isinstance(name, str) and name:
            return name
        return _dump_json(dict(pack), what="pack")
    raise DbError("pack 必须是字符串、映射或带 name 的 manifest", code=ErrorCode.INVALID.value)


class Repository:
    """SQLite 仓储。构造时自动建库/校验版本，方法内自带事务。"""

    def __init__(
        self,
        db: str | Path | sqlite3.Connection,
        *,
        ensure: bool = True,
        check_same_thread: bool = False,
    ) -> None:
        self._owns_conn = not isinstance(db, sqlite3.Connection)
        if self._owns_conn:
            self._conn = connect(db, check_same_thread=check_same_thread)
        else:
            self._conn = db
        self._closed = False
        if ensure:
            try:
                ensure_schema(self._conn)
            except BaseException:
                if self._owns_conn:
                    self._conn.close()
                    self._closed = True
                raise

    # ------------------------------------------------------------ 生命周期
    @property
    def conn(self) -> sqlite3.Connection:
        """底层连接（只读用途：诊断/迁移）；业务读写请走本类方法。"""
        return self._conn

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._conn.in_transaction:
            self._conn.rollback()
        if self._owns_conn:
            self._conn.close()

    def __enter__(self) -> "Repository":
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> bool:
        if exc_type is not None and self._conn.in_transaction:
            self._conn.rollback()
        self.close()
        return False

    def __repr__(self) -> str:
        return f"Repository(closed={self._closed})"

    # ------------------------------------------------------------ _meta
    def set_meta(self, key: str, value: str | int | float | bool) -> None:
        """写 ``_meta``（非字符串按 JSON 编码）。"""
        if not isinstance(key, str) or not key:
            raise DbError("meta key 必须是非空字符串", code=ErrorCode.INVALID.value)
        text = value if isinstance(value, str) else _dump_json(value, what=f"meta[{key}]")
        with transaction(self._conn):
            self._conn.execute(
                "INSERT INTO _meta(key, value) VALUES(?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, text),
            )

    def get_meta(self, key: str, default: str | None = None) -> str | None:
        row = self._conn.execute(
            "SELECT value FROM _meta WHERE key=?", (key,)
        ).fetchone()
        return default if row is None else row[0]

    # ------------------------------------------------------------ tables
    def upsert_table(
        self, name: str, schema_json: Mapping[str, Any] | str | None = None
    ) -> str:
        """注册/更新一张表，返回 ``table_id``（约定等于表名）。"""
        if not isinstance(name, str) or not name.strip():
            raise DbError("表名必须是非空字符串", code=ErrorCode.INVALID.value)
        table_id = name
        schema_text = _dump_schema(schema_json)
        with transaction(self._conn):
            self._conn.execute(
                "INSERT INTO tables(id, name, schema_json) VALUES(?, ?, ?) "
                "ON CONFLICT(id) DO UPDATE SET "
                "name=excluded.name, schema_json=excluded.schema_json",
                (table_id, name, schema_text),
            )
        return table_id

    def get_table(self, table_id: str) -> dict[str, Any] | None:
        row = self._conn.execute(
            "SELECT id, name, schema_json FROM tables WHERE id=?", (table_id,)
        ).fetchone()
        if row is None:
            return None
        return {
            "id": row["id"],
            "name": row["name"],
            "schema_json": row["schema_json"],
            "schema": _load_mapping(row["schema_json"], what="tables.schema_json"),
        }

    def list_tables(self) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT id, name, schema_json FROM tables ORDER BY name"
        ).fetchall()
        return [
            {
                "id": row["id"],
                "name": row["name"],
                "schema_json": row["schema_json"],
                "schema": _load_mapping(row["schema_json"], what="tables.schema_json"),
            }
            for row in rows
        ]

    # ------------------------------------------------------------ records
    def insert_records(
        self, table_id: str, rows: Sequence[Mapping[str, Any] | str]
    ) -> list[int]:
        """批量插入记录，返回新 id（升序）；整批一个事务。"""
        if not isinstance(table_id, str) or not table_id:
            raise DbError("table_id 必须是非空字符串", code=ErrorCode.INVALID.value)
        batch = list(rows)
        if not batch:
            return []
        now = time.time()
        payload = [(table_id, _dump_mapping(row, what="record"), now) for row in batch]
        with transaction(self._conn):
            cursor = self._conn.executemany(
                "INSERT INTO records(table_id, data_json, updated_at) VALUES(?, ?, ?)",
                payload,
            )
            if cursor.rowcount != len(payload):
                raise DbError(
                    f"批量插入行数不符：期望 {len(payload)}，实际 {cursor.rowcount}",
                    code=ErrorCode.INTERNAL.value,
                )
            # sqlite3 的 executemany 不更新 cursor.lastrowid，取连接级最后 rowid
            last_id = self._conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        if last_id is None:
            raise DbError("批量插入未返回 rowid", code=ErrorCode.INTERNAL.value)
        first_id = int(last_id) - len(payload) + 1
        return list(range(first_id, int(last_id) + 1))

    def count_records(self, table_id: str) -> int:
        row = self._conn.execute(
            "SELECT COUNT(*) FROM records WHERE table_id=?", (table_id,)
        ).fetchone()
        return int(row[0])

    def get_record(self, rec_id: int) -> Record | None:
        row = self._conn.execute(
            "SELECT id, table_id, data_json, updated_at FROM records WHERE id=?",
            (int(rec_id),),
        ).fetchone()
        return None if row is None else self._row_to_record(row)

    def iter_records(
        self,
        table_id: str,
        *,
        limit: int | None = None,
        offset: int = 0,
    ) -> Iterator[Record]:
        """按 ``id`` 升序流式遍历一张表的记录。"""
        sql = "SELECT id, table_id, data_json, updated_at FROM records WHERE table_id=? ORDER BY id"
        params: list[Any] = [table_id]
        if limit is not None:
            sql += " LIMIT ?"
            params.append(int(limit))
            if offset:
                sql += " OFFSET ?"
                params.append(int(offset))
        elif offset:
            sql += " LIMIT -1 OFFSET ?"
            params.append(int(offset))
        cursor = self._conn.execute(sql, params)
        for row in cursor:
            yield self._row_to_record(row)

    def update_record(self, rec_id: int, data: Mapping[str, Any] | str) -> Record:
        """整行替换 ``records.data``；记录不存在报 ``NOT_FOUND``。"""
        text = _dump_mapping(data, what="record")
        now = time.time()
        with transaction(self._conn):
            cursor = self._conn.execute(
                "UPDATE records SET data_json=?, updated_at=? WHERE id=?",
                (text, now, int(rec_id)),
            )
            if cursor.rowcount == 0:
                raise RecordNotFound(f"记录 {rec_id} 不存在")
        record = self.get_record(rec_id)
        if record is None:  # pragma: no cover - 同一写锁内不可能被删
            raise RecordNotFound(f"记录 {rec_id} 不存在")
        return record

    def _row_to_record(self, row: sqlite3.Row) -> Record:
        return Record(
            id=int(row["id"]),
            table_id=row["table_id"],
            data=_load_mapping(row["data_json"], what="records.data_json"),
            updated_at=float(row["updated_at"]),
        )

    # ------------------------------------------------------------ runs
    def start_run(
        self, pack: str | Mapping[str, Any] | PackManifest | None = None
    ) -> str:
        """开一次运行，返回 ``run_id``；状态 ``running``。"""
        run_id = uuid.uuid4().hex
        with transaction(self._conn):
            self._conn.execute(
                "INSERT INTO runs(id, started_at, pack, status) VALUES(?, ?, ?, ?)",
                (run_id, time.time(), _pack_text(pack), RUN_RUNNING),
            )
        return run_id

    def finish_run(self, run_id: str, status: str) -> None:
        """结束运行并写终态（状态文本由调用方约定，非空即可）。"""
        if not isinstance(status, str) or not status.strip():
            raise DbError("run status 必须是非空字符串", code=ErrorCode.INVALID.value)
        with transaction(self._conn):
            cursor = self._conn.execute(
                "UPDATE runs SET status=? WHERE id=?", (status.strip(), run_id)
            )
            if cursor.rowcount == 0:
                raise RunNotFound(f"run {run_id} 不存在")

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        row = self._conn.execute(
            "SELECT id, started_at, pack, status FROM runs WHERE id=?", (run_id,)
        ).fetchone()
        return None if row is None else dict(row)

    def list_runs(self, limit: int = 100) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT id, started_at, pack, status FROM runs "
            "ORDER BY started_at DESC LIMIT ?",
            (int(limit),),
        ).fetchall()
        return [dict(row) for row in rows]

    # ------------------------------------------------------------ steps
    def add_steps(self, run_id: str, steps: Iterable[Step | Mapping[str, Any]]) -> int:
        """批量写入步骤；``(run_id, seq)`` 冲突时覆盖，便于按 run 幂等重放。"""
        payload: list[tuple[str, int, str | None, str, str, str]] = []
        for index, step in enumerate(steps):
            payload.append(self._normalize_step(run_id, step, index))
        if not payload:
            return 0
        with transaction(self._conn):
            exists = self._conn.execute(
                "SELECT 1 FROM runs WHERE id=?", (run_id,)
            ).fetchone()
            if exists is None:
                raise RunNotFound(f"run {run_id} 不存在")
            self._conn.executemany(
                "INSERT INTO steps(run_id, seq, rule_id, action, detail_json, state_json) "
                "VALUES(?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(run_id, seq) DO UPDATE SET "
                "rule_id=excluded.rule_id, action=excluded.action, "
                "detail_json=excluded.detail_json, state_json=excluded.state_json",
                payload,
            )
        return len(payload)

    def _normalize_step(
        self,
        run_id: str,
        step: Step | Mapping[str, Any],
        index: int,
    ) -> tuple[str, int, str | None, str, str, str]:
        if isinstance(step, Step):
            seq = step.seq
            rule_id = step.rule_id
            action = step.action
            detail = step.detail
            state = step.state_after
        elif isinstance(step, Mapping):
            seq = step.get("seq", index + 1)
            rule_id = step.get("rule_id")
            action = step.get("action")
            detail = step.get("detail", step.get("detail_json"))
            state = step.get("state_after", step.get("state", step.get("state_json")))
        else:
            raise DbError(
                "step 必须是 contracts.Step 或映射", code=ErrorCode.INVALID.value
            )

        if not isinstance(seq, int) or isinstance(seq, bool):
            raise DbError(f"step.seq 必须是整数，实际 {seq!r}", code=ErrorCode.INVALID.value)
        if not isinstance(action, str) or not action:
            raise DbError("step.action 必须是非空字符串", code=ErrorCode.INVALID.value)
        if rule_id is not None and not isinstance(rule_id, str):
            raise DbError("step.rule_id 必须是字符串或 None", code=ErrorCode.INVALID.value)
        return (
            run_id,
            seq,
            rule_id,
            action,
            _dump_mapping(detail, what="step.detail"),
            _dump_mapping(state, what="step.state_after"),
        )

    def iter_steps(self, run_id: str) -> Iterator[Step]:
        """按 ``seq`` 升序回放一次 run 的全部步骤。"""
        cursor = self._conn.execute(
            "SELECT run_id, seq, rule_id, action, detail_json, state_json "
            "FROM steps WHERE run_id=? ORDER BY seq",
            (run_id,),
        )
        for row in cursor:
            yield Step(
                seq=int(row["seq"]),
                rule_id=row["rule_id"],
                action=row["action"],
                detail=_load_mapping(row["detail_json"], what="steps.detail_json"),
                state_after=_load_mapping(row["state_json"], what="steps.state_json"),
            )

    def step_count(self, run_id: str) -> int:
        row = self._conn.execute(
            "SELECT COUNT(*) FROM steps WHERE run_id=?", (run_id,)
        ).fetchone()
        return int(row[0])

    # ------------------------------------------------------------ 事务
    @contextmanager
    def run_tx(self) -> Iterator["Repository"]:
        """一次 run 一个事务：块内所有 Repository 写操作原子提交/回滚。"""
        with transaction(self._conn):
            yield self


def init_db(path: str | Path) -> Repository:
    """创建（或迁移）数据库并返回已连接的 Repository；调用方负责 ``close()``。

    典型用法::

        with init_db("mixai.db") as repo:
            ...
    """
    return Repository(path)


__all__ = [
    "Record",
    "RecordNotFound",
    "Repository",
    "RunNotFound",
    "init_db",
    "RUN_ABORTED",
    "RUN_COMPLETED",
    "RUN_FAILED",
    "RUN_RUNNING",
]
