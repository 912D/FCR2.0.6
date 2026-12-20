"""schema 初始化与版本校验。

规则（契约规范 v1.0 第 4 节）：``_meta.schema_version`` 的主版本必须与
``contracts.CONTRACT_VERSION`` 的主版本一致，否则拒绝使用该库并报
``VERSION_MISMATCH``；主版本一致时允许幂等补建表/索引，并把版本号对齐到
当前契约版本。
"""
from __future__ import annotations

import re
import sqlite3
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path

from ..contracts import CONTRACT_VERSION, ErrorCode
from .conn import DbError, transaction

SCHEMA_PATH = Path(__file__).with_name("schema.sql")

SCHEMA_VERSION_KEY = "schema_version"
CREATED_KEY = "created"


class VersionMismatch(DbError):
    """``_meta.schema_version`` 与契约主版本不一致。"""

    code = ErrorCode.VERSION_MISMATCH.value


def major_version(version: str) -> str:
    """取语义版本主版本号（``"1.2.3" -> "1"``）。"""
    return str(version).strip().split(".", 1)[0]


@lru_cache(maxsize=1)
def schema_statements() -> tuple[str, ...]:
    """读取并拆分 ``schema.sql``（去掉行注释/块注释，按 ``;`` 切分）。"""
    text = SCHEMA_PATH.read_text(encoding="utf-8")
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.DOTALL)
    text = re.sub(r"--[^\n]*", "", text)
    return tuple(stmt.strip() for stmt in text.split(";") if stmt.strip())


def table_names(conn: sqlite3.Connection) -> set[str]:
    """当前库中的用户表名集合（不含 ``sqlite_*`` 内部表）。"""
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
    ).fetchall()
    return {row[0] for row in rows}


def read_schema_version(conn: sqlite3.Connection) -> str | None:
    """读 ``_meta.schema_version``；表不存在或无该键时返回 ``None``。"""
    if "_meta" not in table_names(conn):
        return None
    row = conn.execute(
        "SELECT value FROM _meta WHERE key=?", (SCHEMA_VERSION_KEY,)
    ).fetchone()
    if row is None or row[0] is None:
        return None
    return str(row[0])


def _read_meta(conn: sqlite3.Connection, key: str) -> str | None:
    if "_meta" not in table_names(conn):
        return None
    row = conn.execute("SELECT value FROM _meta WHERE key=?", (key,)).fetchone()
    return None if row is None or row[0] is None else str(row[0])


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def ensure_schema(conn: sqlite3.Connection) -> str:
    """建库/补迁移；成功返回当前契约版本。

    :raises VersionMismatch: ``_meta.schema_version`` 主版本与契约不符。
    """
    current = read_schema_version(conn)
    if current is not None and major_version(current) != major_version(CONTRACT_VERSION):
        raise VersionMismatch(
            f"数据库 schema_version={current!r} 与契约 CONTRACT_VERSION="
            f"{CONTRACT_VERSION!r} 主版本不一致"
        )

    with transaction(conn):
        for statement in schema_statements():
            conn.execute(statement)

        stored = read_schema_version(conn)
        if stored is None:
            conn.execute(
                "INSERT INTO _meta(key, value) VALUES(?, ?)",
                (SCHEMA_VERSION_KEY, CONTRACT_VERSION),
            )
        elif stored != CONTRACT_VERSION:
            conn.execute(
                "UPDATE _meta SET value=? WHERE key=?",
                (CONTRACT_VERSION, SCHEMA_VERSION_KEY),
            )

        if _read_meta(conn, CREATED_KEY) is None:
            conn.execute(
                "INSERT INTO _meta(key, value) VALUES(?, ?)",
                (CREATED_KEY, _utc_now()),
            )

    return CONTRACT_VERSION
