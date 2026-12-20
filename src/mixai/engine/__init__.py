"""会话管理与模型端口（A4）。

::

    from mixai.engine import SessionManager, ModelPort, StubModel, MockModel

    manager = SessionManager(max_sessions=4, queue_limit=8, idle_seconds=600)
    session = manager.open(client_id="web-1", persona="judge_medical_v1")
"""
from __future__ import annotations

from .errors import BusyError, EngineError, InvalidSnapshot, SessionNotFound
from .model import (
    InferRequest,
    InferResult,
    MockModel,
    ModelPort,
    ModelStatus,
    StubModel,
)
from .session import SNAPSHOT_VERSION, SessionManager

__all__ = [
    "BusyError",
    "EngineError",
    "InferRequest",
    "InferResult",
    "InvalidSnapshot",
    "MockModel",
    "ModelPort",
    "ModelStatus",
    "SNAPSHOT_VERSION",
    "SessionManager",
    "SessionNotFound",
    "StubModel",
]
