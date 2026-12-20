"""把内容包自带的 ``schema.sql`` 应用到该包的库（幂等）。

背景：底座只会用 ``mixai/db/schema.sql`` 建系统表（_meta/tables/records/runs/steps），
从来没有人执行过 pack 目录下的 ``schema.sql``，于是 medical 的 ``patients``、
sci-camp 的 ``cases/evidence/claims/checks`` 这类业务表在库里根本不存在。

本模块补的就是这一步：读 pack 的 schema.sql → 执行 CREATE TABLE →
把表名与列定义登记进 ``tables`` 表，让规则能按字段校验、``/api/run`` 能找到表。
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Iterable

SCHEMA_FILE = "schema.sql"

_CREATE_RE = re.compile(
    r"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?[\"`\[]?(\w+)[\"`\]]?\s*\((.*)\)\s*$",
    re.I | re.S,
)
_ALLOWED_RE = re.compile(r"^\s*CREATE\s+(?:UNIQUE\s+)?(?:TABLE|INDEX)\b", re.I)
_COLUMN_SKIP = ("PRIMARY", "FOREIGN", "UNIQUE", "CHECK", "CONSTRAINT", "KEY")


def split_statements(sql: str) -> list[str]:
    """去注释、按分号切分。只用于业务表 DDL，够用即可。"""
    text = re.sub(r"/\*.*?\*/", "", sql, flags=re.S)
    text = re.sub(r"--[^\n]*", "", text)
    return [part.strip() for part in text.split(";") if part.strip()]


def parse_columns(create_sql: str) -> list[dict[str, str]]:
    """从一条 CREATE TABLE 里抽列名与类型（text/number/bool）。"""
    match = _CREATE_RE.search(create_sql.strip())
    if not match:
        return []
    body = match.group(2)
    columns: list[dict[str, str]] = []
    for raw in body.split(","):
        line = raw.strip()
        if not line or line.upper().startswith(_COLUMN_SKIP):
            continue
        parts = line.split()
        if len(parts) < 2:
            continue
        name = parts[0].strip('"`[]')
        typ = parts[1].lower()
        if typ in ("text", "number", "bool", "integer", "real"):
            columns.append(
                {"name": name, "type": "number" if typ in ("number", "integer", "real") else typ}
            )
    return columns


def table_names(statements: Iterable[str]) -> list[str]:
    names = []
    for stmt in statements:
        match = _CREATE_RE.search(stmt.strip())
        if match:
            name = match.group(1)
            if not name.startswith("_"):
                names.append(name)
    return names


def apply_pack_schema(repo: Any, pack_root: str | Path) -> list[str]:
    """执行 pack 的 schema.sql 并登记表；返回登记的表名（按 DDL 顺序）。

    幂等：DDL 用 CREATE TABLE IF NOT EXISTS，登记用 upsert。
    """
    path = Path(pack_root) / SCHEMA_FILE
    if not path.is_file():
        return []
    statements = split_statements(path.read_text(encoding="utf-8"))
    # schema.sql 只是"声明"，不是可执行脚本：只放行 CREATE TABLE / CREATE [UNIQUE] INDEX，
    # DROP / INSERT / UPDATE / PRAGMA / ATTACH 一律拒绝——否则上层就能借 schema 改底座数据。
    for stmt in statements:
        if not _ALLOWED_RE.match(stmt):
            head = " ".join(stmt.split())[:80]
            raise ValueError(f"schema.sql 含不允许的语句（只接受 CREATE TABLE/INDEX）：{head}")
    ddl = [s for s in statements if _CREATE_RE.search(s.strip())]
    if not ddl:
        return []

    repo.conn.executescript(";\n".join(ddl) + ";")
    names = []
    for stmt in ddl:
        match = _CREATE_RE.search(stmt.strip())
        if not match:
            continue
        name = match.group(1)
        if name.startswith("_"):
            continue
        repo.upsert_table(name, {"columns": parse_columns(stmt)})
        names.append(name)
    return names
