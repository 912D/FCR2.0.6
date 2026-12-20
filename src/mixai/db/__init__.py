"""``mixai.db`` —— SQLite 持久层（契约规范 v1.0 第 4 节）。

对外只需三个名字：:class:`Repository`、:func:`init_db`、:class:`DbError`
（及其子类 :class:`VersionMismatch` / :class:`RecordNotFound` / :class:`RunNotFound`）。
业务代码不得绕过 Repository 直接 ``execute``。
"""
from __future__ import annotations

from .conn import (
    BUSY_TIMEOUT_MS,
    JOURNAL_MODE,
    DbError,
    connect,
    connection,
    is_memory_path,
    transaction,
)
from .migrate import (
    CREATED_KEY,
    SCHEMA_PATH,
    SCHEMA_VERSION_KEY,
    VersionMismatch,
    ensure_schema,
    major_version,
    read_schema_version,
)
from .repo import (
    RUN_ABORTED,
    RUN_COMPLETED,
    RUN_FAILED,
    RUN_RUNNING,
    Record,
    RecordNotFound,
    Repository,
    RunNotFound,
    init_db,
)

__all__ = [
    "BUSY_TIMEOUT_MS",
    "CREATED_KEY",
    "DbError",
    "JOURNAL_MODE",
    "Record",
    "RecordNotFound",
    "Repository",
    "RunNotFound",
    "RUN_ABORTED",
    "RUN_COMPLETED",
    "RUN_FAILED",
    "RUN_RUNNING",
    "SCHEMA_PATH",
    "SCHEMA_VERSION_KEY",
    "VersionMismatch",
    "connect",
    "connection",
    "ensure_schema",
    "init_db",
    "is_memory_path",
    "major_version",
    "read_schema_version",
    "transaction",
]
