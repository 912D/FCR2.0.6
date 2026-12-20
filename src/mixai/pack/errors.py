"""pack 装载/校验错误。

错误码取 ``contracts.ErrorCode``；RPC 层可把它原样映射成 ``{code, message, detail}``。
"""
from __future__ import annotations

from typing import Any, Mapping

from ..contracts import ErrorCode


class PackError(Exception):
    """pack 结构不合法或版本不符。"""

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


class VersionMismatch(PackError):
    """manifest.schema_version 主版本与契约不一致。"""

    def __init__(
        self,
        schema_version: Any,
        contract_version: Any,
        *,
        detail: Mapping[str, Any] | None = None,
    ) -> None:
        merged: dict[str, Any] = {
            "schema_version": schema_version,
            "contract_version": contract_version,
        }
        merged.update(detail or {})
        super().__init__(
            f"pack schema_version {schema_version!r} is incompatible with "
            f"contract {contract_version!r} (major version must match)",
            ErrorCode.VERSION_MISMATCH,
            detail=merged,
        )
        self.schema_version = schema_version
        self.contract_version = contract_version
