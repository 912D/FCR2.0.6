"""会话管理：上限、排队、闲置回收、快照/重建。

对应 docs/架构设计-v3.md 第 3 节：

- 默认上限 4（``max_sessions``），排队上限 8（``queue_limit``）；
- 超上限的 ``open`` **进入队列**并正常返回 ``Session``（用
  ``is_queued()`` / ``stats()["queued"]`` 区分），队列也满才抛
  ``BusyError``（``code=BUSY``）；
- 活跃会话闲置超过 ``idle_seconds``（默认 600 s）时释放，快照留在
  ``SessionManager`` 内，可用 ``restore()`` 重建；
- ``snapshot()`` / ``restore()`` 只依赖 ``contracts.Session`` 与普通 dict，
  B 重启后可由 A 侧快照重建。

线程安全：所有公开方法都在同一把 ``RLock`` 下执行，可直接被 RPC 服务端
的多线程 dispatcher 调用。
"""
from __future__ import annotations

import copy
import threading
import time
import uuid
from collections.abc import Mapping
from typing import Any, Callable

from ..contracts import Session
from .errors import BusyError, InvalidSnapshot, SessionNotFound

SNAPSHOT_VERSION = 1


def _check_int(value: Any, name: str, minimum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ValueError(f"{name} must be an integer >= {minimum}, got {value!r}")
    return value


def _check_number(value: Any, name: str, minimum: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a number >= {minimum}, got {value!r}")
    number = float(value)
    if number < minimum:
        raise ValueError(f"{name} must be >= {minimum}, got {value!r}")
    return number


def _session_payload(session: Session) -> dict[str, Any]:
    """会话的可 JSON 化字段（快照/统计共用）。"""
    return {
        "id": session.id,
        "client_id": session.client_id,
        "persona": session.persona,
        "spec_hash": session.spec_hash,
        "context_len": session.context_len,
        "created_at": session.created_at,
        "last_used_at": session.last_used_at,
    }


class SessionManager:
    """固定容量 + 队列的会话池。"""

    def __init__(
        self,
        max_sessions: int = 4,
        queue_limit: int = 8,
        idle_seconds: float = 600,
        *,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._lock = threading.RLock()
        self._clock = clock
        self._active: dict[str, Session] = {}
        self._queued: dict[str, Session] = {}
        self._snapshots: dict[str, dict[str, Any]] = {}
        self._max_sessions = _check_int(max_sessions, "max_sessions", 1)
        self._queue_limit = _check_int(queue_limit, "queue_limit", 0)
        self._idle_seconds = _check_number(idle_seconds, "idle_seconds", 0.0)

    # ------------------------------------------------------------------ 属性
    @property
    def max_sessions(self) -> int:
        return self._max_sessions

    @property
    def queue_limit(self) -> int:
        return self._queue_limit

    @property
    def idle_seconds(self) -> float:
        return self._idle_seconds

    def _now(self) -> float:
        return float(self._clock())

    # ------------------------------------------------------------------ 核心
    def open(
        self,
        client_id: str = "",
        persona: str = "",
        spec_hash: str = "",
        context_len: int = 0,
        session_id: str | None = None,
    ) -> Session:
        """打开（或排队）一个会话。

        返回的 ``Session`` 可能是活跃的，也可能在队列里；用
        ``is_queued(session.id)`` 判断。队列也满时抛 ``BusyError``。
        """
        if session_id is not None and (not isinstance(session_id, str) or not session_id.strip()):
            raise ValueError("session_id must be a non-empty string when provided")
        context_len = _check_int(context_len, "context_len", 0)

        with self._lock:
            now = self._now()
            self._reclaim_locked(now)

            if session_id is not None:
                existing = self._active.get(session_id) or self._queued.get(session_id)
                if existing is not None:
                    existing.last_used_at = now
                    return existing

            session = Session(
                id=session_id or uuid.uuid4().hex[:12],
                client_id=str(client_id),
                persona=str(persona),
                spec_hash=str(spec_hash),
                context_len=context_len,
                created_at=now,
                last_used_at=now,
            )
            if len(self._active) < self._max_sessions:
                self._active[session.id] = session
            elif len(self._queued) < self._queue_limit:
                self._queued[session.id] = session
            else:
                raise BusyError(
                    f"all {self._max_sessions} session slot(s) busy and "
                    f"queue ({self._queue_limit}) is full",
                    detail={
                        "max_sessions": self._max_sessions,
                        "queue_limit": self._queue_limit,
                    },
                )
            return session

    def close(self, session_id: str) -> Session:
        """关闭会话；活跃会话让位后自动提升队首。未知 id 抛 NOT_FOUND。"""
        with self._lock:
            session = self._active.pop(session_id, None)
            if session is not None:
                self._promote_locked(self._now())
                return session
            queued = self._queued.pop(session_id, None)
            if queued is not None:
                return queued
            raise SessionNotFound(session_id)

    def get(self, session_id: str) -> Session:
        """取会话（活跃或排队），不存在抛 ``SessionNotFound``。"""
        with self._lock:
            session = self._active.get(session_id) or self._queued.get(session_id)
            if session is None:
                raise SessionNotFound(session_id)
            return session

    def touch(self, session_id: str) -> Session:
        """刷新 last_used_at（每次 RPC 使用会话时调用）。"""
        with self._lock:
            session = self._active.get(session_id) or self._queued.get(session_id)
            if session is None:
                raise SessionNotFound(session_id)
            session.last_used_at = self._now()
            return session

    # ------------------------------------------------------------------ 快照
    def snapshot(self, session_id: str) -> dict[str, Any]:
        """生成可 JSON 序列化、可跨进程保存的会话快照。"""
        with self._lock:
            return self._snapshot_locked(session_id, self._now())

    def restore(self, snapshot: Mapping[str, Any] | Session) -> Session:
        """从快照重建会话；``snapshot()`` 的输出可直接传回。

        若会话 id 当前已存在（活跃或排队），就地更新其字段并刷新时间；
        否则按容量规则重新入池/入队，队列满抛 ``BusyError``。
        """
        with self._lock:
            now = self._now()
            session = self._read_snapshot(snapshot, now)
            self._reclaim_locked(now)
            existing = self._active.get(session.id) or self._queued.get(session.id)
            if existing is not None:
                existing.client_id = session.client_id
                existing.persona = session.persona
                existing.spec_hash = session.spec_hash
                existing.context_len = session.context_len
                existing.created_at = session.created_at
                existing.last_used_at = now
                self._snapshots.pop(session.id, None)
                return existing

            session.last_used_at = now
            if len(self._active) < self._max_sessions:
                self._active[session.id] = session
            elif len(self._queued) < self._queue_limit:
                self._queued[session.id] = session
            else:
                raise BusyError(
                    f"cannot restore session {session.id!r}: "
                    f"{self._max_sessions} active and queue ({self._queue_limit}) full",
                    detail={
                        "session_id": session.id,
                        "max_sessions": self._max_sessions,
                        "queue_limit": self._queue_limit,
                    },
                )
            self._snapshots.pop(session.id, None)
            return session

    # ------------------------------------------------------------------ 闲置
    def reclaim_idle(self, now: float | None = None) -> list[str]:
        """回收闲置超过 ``idle_seconds`` 的活跃会话，返回被回收的 id 列表。

        回收前自动生成快照存入 ``self._snapshots``，之后可 ``restore()``。
        ``idle_seconds == 0`` 表示关闭自动回收。
        """
        with self._lock:
            moment = self._now() if now is None else float(now)
            return self._reclaim_locked(moment)

    def snapshots(self) -> dict[str, dict[str, Any]]:
        """闲置回收留下的快照副本（id → snapshot）。"""
        with self._lock:
            return copy.deepcopy(self._snapshots)

    # ------------------------------------------------------------------ 限额
    def set_limits(
        self,
        *,
        max_sessions: int | None = None,
        queue_limit: int | None = None,
        idle_seconds: float | None = None,
    ) -> None:
        """运行期调整上限（设置界面改 settings.json 后即时生效）。

        降低 ``max_sessions`` 不会驱逐已有会话，只是新会话开始排队；
        提高则立刻提升排队的会话。
        """
        with self._lock:
            if max_sessions is not None:
                self._max_sessions = _check_int(max_sessions, "max_sessions", 1)
            if queue_limit is not None:
                self._queue_limit = _check_int(queue_limit, "queue_limit", 0)
            if idle_seconds is not None:
                self._idle_seconds = _check_number(idle_seconds, "idle_seconds", 0.0)
            self._promote_locked(self._now())

    # ------------------------------------------------------------------ 统计
    def stats(self) -> dict[str, Any]:
        """容量与占用快照（JSON 友好，可直接进 RPC 响应）。"""
        with self._lock:
            now = self._now()
            sessions = []
            idle_count = 0
            for session in self._active.values():
                idle_for = max(0.0, now - session.last_used_at)
                if self._idle_seconds > 0 and idle_for >= self._idle_seconds:
                    idle_count += 1
                item = _session_payload(session)
                item["idle_for"] = round(idle_for, 3)
                item["queued"] = False
                sessions.append(item)
            queued = []
            for position, session in enumerate(self._queued.values(), start=1):
                item = _session_payload(session)
                item["queue_position"] = position
                item["waiting_for"] = round(max(0.0, now - session.last_used_at), 3)
                item["queued"] = True
                queued.append(item)
            return {
                "active": len(self._active),
                "queued": len(self._queued),
                "idle": idle_count,
                "max_sessions": self._max_sessions,
                "queue_limit": self._queue_limit,
                "idle_seconds": self._idle_seconds,
                "snapshots": len(self._snapshots),
                "snapshot_ids": list(self._snapshots),
                "sessions": sessions,
                "queued_sessions": queued,
            }

    # ------------------------------------------------------------------ 集合
    def active_sessions(self) -> tuple[Session, ...]:
        with self._lock:
            return tuple(self._active.values())

    def queued_sessions(self) -> tuple[Session, ...]:
        with self._lock:
            return tuple(self._queued.values())

    def queued_ids(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(self._queued)

    def is_queued(self, session_id: str) -> bool:
        with self._lock:
            return session_id in self._queued

    def queue_position(self, session_id: str) -> int:
        """1 起的队列位置；不在队列返回 0。"""
        with self._lock:
            for position, queued_id in enumerate(self._queued, start=1):
                if queued_id == session_id:
                    return position
            return 0

    def __len__(self) -> int:
        with self._lock:
            return len(self._active)

    def __contains__(self, session_id: object) -> bool:
        with self._lock:
            return session_id in self._active or session_id in self._queued

    # ------------------------------------------------------------------ 内部
    def _promote_locked(self, now: float) -> list[str]:
        promoted: list[str] = []
        while len(self._active) < self._max_sessions and self._queued:
            session_id, session = next(iter(self._queued.items()))
            del self._queued[session_id]
            session.last_used_at = now
            self._active[session_id] = session
            promoted.append(session_id)
        return promoted

    def _reclaim_locked(self, now: float) -> list[str]:
        if self._idle_seconds <= 0:
            return []
        idle_ids = [
            session_id
            for session_id, session in self._active.items()
            if now - session.last_used_at >= self._idle_seconds
        ]
        for session_id in idle_ids:
            self._snapshots[session_id] = self._snapshot_locked(session_id, now)
            del self._active[session_id]
        if idle_ids:
            self._promote_locked(now)
        return idle_ids

    def _snapshot_locked(self, session_id: str, now: float) -> dict[str, Any]:
        session = self._active.get(session_id) or self._queued.get(session_id)
        if session is None:
            raise SessionNotFound(session_id)
        return {
            "version": SNAPSHOT_VERSION,
            "taken_at": now,
            "queued": session_id in self._queued,
            "session": _session_payload(session),
        }

    def _read_snapshot(
        self,
        snapshot: Mapping[str, Any] | Session,
        now: float,
    ) -> Session:
        if isinstance(snapshot, Session):
            block: Mapping[str, Any] = _session_payload(snapshot)
            version = SNAPSHOT_VERSION
        elif isinstance(snapshot, Mapping):
            version = snapshot.get("version", SNAPSHOT_VERSION)
            inner = snapshot.get("session", snapshot)
            if not isinstance(inner, Mapping):
                raise InvalidSnapshot("snapshot['session'] must be an object")
            block = inner
        else:
            raise InvalidSnapshot(
                f"snapshot must be an object, got {type(snapshot).__name__}"
            )

        if version != SNAPSHOT_VERSION:
            raise InvalidSnapshot(
                f"unsupported snapshot version {version!r}; expected {SNAPSHOT_VERSION}",
                detail={"version": version},
            )

        session_id = block.get("id")
        if not isinstance(session_id, str) or not session_id.strip():
            raise InvalidSnapshot("snapshot is missing a non-empty string 'id'")

        client_id = block.get("client_id", "")
        persona = block.get("persona", "")
        spec_hash = block.get("spec_hash", "")
        for field_name, value in (
            ("client_id", client_id),
            ("persona", persona),
            ("spec_hash", spec_hash),
        ):
            if not isinstance(value, str):
                raise InvalidSnapshot(
                    f"snapshot.{field_name} must be a string",
                    detail={"session_id": session_id, "field": field_name},
                )

        context_len = block.get("context_len", 0)
        if isinstance(context_len, bool) or not isinstance(context_len, int) or context_len < 0:
            raise InvalidSnapshot(
                f"snapshot.context_len must be a non-negative integer, got {context_len!r}",
                detail={"session_id": session_id},
            )

        created_at = block.get("created_at", now)
        last_used_at = block.get("last_used_at", created_at)
        for field_name, value in (
            ("created_at", created_at),
            ("last_used_at", last_used_at),
        ):
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise InvalidSnapshot(
                    f"snapshot.{field_name} must be a number",
                    detail={"session_id": session_id, "field": field_name},
                )

        return Session(
            id=session_id,
            client_id=client_id,
            persona=persona,
            spec_hash=spec_hash,
            context_len=context_len,
            created_at=float(created_at),
            last_used_at=float(last_used_at),
        )
