"""engine 层错误（会话 / 模型端口）。

异常都带 ``code``（``contracts.ErrorCode``），RPC 路由层可以直接把它映射成
``{code, message, detail}``，不需要字符串匹配。
"""
from __future__ import annotations

from typing import Any, Mapping

from ..contracts import ErrorCode


class EngineError(Exception):
    """engine 层错误基类。"""

    def __init__(
        self,
        message: str,
        code: ErrorCode | str = ErrorCode.INVALID,
        *,
        detail: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code if isinstance(code, ErrorCode) else ErrorCode(code)
        self.detail: dict[str, Any] = dict(detail or {})

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"code": self.code.value, "message": str(self)}
        if self.detail:
            payload["detail"] = dict(self.detail)
        return payload


class BusyError(EngineError):
    """并发会话已满且排队也满。"""

    def __init__(
        self,
        message: str = "session limit reached and queue is full",
        *,
        detail: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(message, ErrorCode.BUSY, detail=detail)


class SessionNotFound(EngineError):
    """会话 id 不存在（既不在活跃集合也不在队列）。"""

    def __init__(
        self,
        session_id: str,
        *,
        detail: Mapping[str, Any] | None = None,
    ) -> None:
        merged: dict[str, Any] = {"session_id": session_id}
        merged.update(detail or {})
        super().__init__(
            f"session not found: {session_id!r}",
            ErrorCode.NOT_FOUND,
            detail=merged,
        )
        self.session_id = session_id


class InvalidSnapshot(EngineError):
    """快照结构不合法，无法重建会话。"""

    def __init__(
        self,
        message: str,
        *,
        detail: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(message, ErrorCode.INVALID, detail=detail)
