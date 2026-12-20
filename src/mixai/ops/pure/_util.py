"""pure 算子的共用小工具（内部模块，不对外承诺 API）。"""
from __future__ import annotations

from typing import Any

import numpy as np

from ...values import as_array, invalid

_MISSING = object()


def param(params: dict[str, Any], name: str, default: Any = _MISSING) -> Any:
    """取参数；未提供时用 default，default 也缺失则 INVALID。"""
    if name in params:
        return params[name]
    if default is _MISSING:
        raise invalid(f"缺少参数: {name}")
    return default


def num_param(params: dict[str, Any], name: str, default: Any = _MISSING) -> int | float:
    value = param(params, name, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise invalid(f"参数 {name!r} 必须是 number，实际 {type(value).__name__}")
    return value


def opt_num_param(
    params: dict[str, Any], name: str, default: Any = _MISSING
) -> int | float | None:
    """可选数值参数：显式 null / 未提供时返回 ``None``。"""
    value = param(params, name, default)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise invalid(f"参数 {name!r} 必须是 number 或 null，实际 {type(value).__name__}")
    return value


def int_param(params: dict[str, Any], name: str, default: Any = _MISSING) -> int:
    value = param(params, name, default)
    if isinstance(value, bool) or not isinstance(value, int):
        raise invalid(f"参数 {name!r} 必须是整数，实际 {type(value).__name__}")
    return value


def str_param(params: dict[str, Any], name: str, default: Any = _MISSING) -> str:
    value = param(params, name, default)
    if not isinstance(value, str):
        raise invalid(f"参数 {name!r} 必须是 text，实际 {type(value).__name__}")
    return value


def bool_param(params: dict[str, Any], name: str, default: Any = _MISSING) -> bool:
    value = param(params, name, default)
    if not isinstance(value, bool):
        raise invalid(f"参数 {name!r} 必须是 bool，实际 {type(value).__name__}")
    return value


def str_list_param(
    params: dict[str, Any],
    name: str,
    default: Any = _MISSING,
    *,
    allow_empty: bool = True,
) -> list[str]:
    value = param(params, name, default)
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise invalid(f"参数 {name!r} 必须是 text 或 list[text]")
    if not value and not allow_empty:
        raise invalid(f"参数 {name!r} 不能为空")
    return list(value)


def str_map_param(params: dict[str, Any], name: str, default: Any = _MISSING) -> dict[str, str]:
    value = param(params, name, default)
    if not isinstance(value, dict) or not all(
        isinstance(key, str) and isinstance(item, str) for key, item in value.items()
    ):
        raise invalid(f"参数 {name!r} 必须是 dict[text, text]")
    return dict(value)


def numeric_array(value: Any, what: str = "data") -> np.ndarray:
    """取数值 ndarray（Handle 会在这里被拒绝）。"""
    array = as_array(value)
    if array.dtype.kind not in "iuf":
        raise invalid(f"{what} 必须是数值 ndarray，实际 dtype={array.dtype}")
    return array


def finite_flat(value: Any, what: str = "data") -> np.ndarray:
    """数值 ndarray → 非空、全有限的 float64 一维数组。"""
    array = numeric_array(value, what)
    if array.size == 0:
        raise invalid(f"{what} 不能为空")
    flat = np.ascontiguousarray(array, dtype=np.float64).ravel()
    if not np.all(np.isfinite(flat)):
        raise invalid(f"{what} 含 NaN/Inf，拒绝计算")
    return flat
