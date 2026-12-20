"""MixAI 2.0 算子层。

用法::

    from mixai import ops
    op = ops.get("math.add")            # Op: .spec / .null_policy / .run(...)
    op.run({"a": 1, "b": 2})            # {"result": 3}

导入本包即注册全部内置 pure 算子（``pure`` 子包的导入副作用）。
"""
from __future__ import annotations

from .registry import (
    Op,
    OpFn,
    Registry,
    default_registry,
    describe_ops,
    get,
    list_ops,
    namespaces,
    ops_lock,
    register,
    specs,
    validate_spec,
)
from . import pure  # noqa: E402,F401  —— 导入即注册内置算子

__all__ = [
    "Op",
    "OpFn",
    "Registry",
    "default_registry",
    "describe_ops",
    "get",
    "list_ops",
    "namespaces",
    "ops_lock",
    "pure",
    "register",
    "specs",
    "validate_spec",
]
