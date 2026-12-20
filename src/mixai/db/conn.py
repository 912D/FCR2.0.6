"""SQLite 连接工厂 + 事务上下文。

规范第 4 节要求所有连接都带固定参数：
``journal_mode=WAL`` / ``busy_timeout=5000`` / ``foreign_keys=ON`` /
``row_factory=sqlite3.Row``。模块内所有建连都走 :func:`connect`，并在建连后
立即校验 PRAGMA 实际生效（SQLite 对不支持 WAL 的库会静默降级，不能只发命令
不检查）。

线程约定：``sqlite3.Connection`` 可跨线程传入，但同一连接上的写事务不做
互斥；并发写请每个线程各自持有 :class:`mixai.db.repo.Repository`（WAL 负责
多读单写，``busy_timeout`` 负责等锁）。
"""
from __future__ import annotations

import itertools
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from ..contracts import ErrorCode

BUSY_TIMEOUT_MS = 5000
JOURNAL_MODE = "wal"
SYNCHRONOUS = "NORMAL"

_SAVEPOINT_IDS = itertools.count(1)


class DbError(RuntimeError):
    """数据库层统一异常；``code`` 取契约 :class:`~mixai.contracts.ErrorCode`。"""

    code: str = ErrorCode.INTERNAL.value

    def __init__(self, message: str, *, code: str | None = None) -> None:
        if code is not None:
            self.code = code
        super().__init__(f"{self.code}: {message}")


def is_memory_path(path: str | Path) -> bool:
    """内存库无法启用 WAL，只允许测试使用，不做 WAL 校验。"""
    text = str(path)
    return text == ":memory:" or text.startswith("file::memory:") or "mode=memory" in text


def _prepare_parent(path: str | Path) -> None:
    text = str(path)
    if is_memory_path(path) or text.startswith("file:"):
        return
    parent = Path(text).expanduser().resolve().parent
    if not parent.exists():
        parent.mkdir(parents=True, exist_ok=True)


def _fetch_scalar(conn: sqlite3.Connection, sql: str) -> Any:
    row = conn.execute(sql).fetchone()
    return None if row is None else row[0]


def _configure(conn: sqlite3.Connection, path: str | Path) -> None:
    """启用并校验连接级 PRAGMA；任何一项未生效即关闭连接并抛错。"""
    mode = _fetch_scalar(conn, f"PRAGMA journal_mode={JOURNAL_MODE.upper()}")
    mode = mode.decode() if isinstance(mode, bytes) else str(mode)
    if not is_memory_path(path) and mode.lower() != JOURNAL_MODE:
        conn.close()
        raise DbError(
            f"journal_mode 未能切换为 WAL（实际 {mode!r}），拒绝使用该数据库",
            code=ErrorCode.UNAVAILABLE.value,
        )

    timeout = _fetch_scalar(conn, f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
    if int(timeout or 0) != BUSY_TIMEOUT_MS:
        conn.close()
        raise DbError(
            f"busy_timeout 未能设为 {BUSY_TIMEOUT_MS}（实际 {timeout!r}）",
            code=ErrorCode.INTERNAL.value,
        )

    conn.execute("PRAGMA foreign_keys=ON")
    foreign_keys = _fetch_scalar(conn, "PRAGMA foreign_keys")
    if int(foreign_keys or 0) != 1:
        conn.close()
        raise DbError(
            "foreign_keys 未能开启；拒绝在无外键约束下运行",
            code=ErrorCode.INTERNAL.value,
        )

    conn.execute(f"PRAGMA synchronous={SYNCHRONOUS}")


def connect(
    path: str | Path,
    *,
    timeout: float = BUSY_TIMEOUT_MS / 1000.0,
    check_same_thread: bool = False,
    create_parent: bool = True,
) -> sqlite3.Connection:
    """按规范参数打开连接。

    :param path: 数据库文件路径（``:memory:`` 仅测试用）。
    :param timeout: ``sqlite3.connect`` 的等锁秒数，默认与 ``busy_timeout`` 一致。
    :param check_same_thread: 默认允许跨线程传递连接（调用方自行保证串行写）。
    """
    if create_parent:
        _prepare_parent(path)
    conn = sqlite3.connect(
        str(path),
        timeout=timeout,
        check_same_thread=check_same_thread,
        # 禁用 sqlite3 的隐式事务：事务边界只由 transaction() 显式控制
        isolation_level=None,
    )
    conn.row_factory = sqlite3.Row
    try:
        _configure(conn, path)
    except BaseException:
        conn.close()
        raise
    return conn


@contextmanager
def connection(path: str | Path, **kwargs: Any) -> Iterator[sqlite3.Connection]:
    """连接上下文管理器：整块一个事务，正常退出提交，异常回滚，最后关闭。

    进入时发 ``BEGIN``（延迟事务，只读也安全）；块内若再调用
    :func:`transaction` 会用 ``SAVEPOINT`` 嵌套。调用方在块内手动
    ``commit()/rollback()`` 也可以，退出时不再重复提交。

    用法::

        with connection("mixai.db") as conn:
            conn.execute(...)
    """
    conn = connect(path, **kwargs)
    try:
        conn.execute("BEGIN")
        try:
            yield conn
            if conn.in_transaction:
                conn.commit()
        except BaseException:
            if conn.in_transaction:
                conn.rollback()
            raise
    finally:
        conn.close()


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """写事务上下文：外层用 ``BEGIN IMMEDIATE``，嵌套用 ``SAVEPOINT``。

    - 正常退出：commit / release；
    - 任意异常：rollback 到事务或保存点后原样抛出；
    - 用 ``BEGIN IMMEDIATE`` 让锁立即升级，避免 DEFERRED 事务在读锁升级为写锁时
      直接抛 ``database is locked``（配合 busy_timeout 等锁）。
    """
    if conn.in_transaction:
        name = f"mixai_sp_{next(_SAVEPOINT_IDS)}"
        conn.execute(f"SAVEPOINT {name}")
        try:
            yield conn
        except BaseException:
            conn.execute(f"ROLLBACK TO SAVEPOINT {name}")
            conn.execute(f"RELEASE SAVEPOINT {name}")
            raise
        else:
            conn.execute(f"RELEASE SAVEPOINT {name}")
        return

    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.rollback()
        raise
    else:
        conn.commit()
