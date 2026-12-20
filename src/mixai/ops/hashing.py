"""算子实现指纹：给 ``ops.lock`` 用的"这段逻辑还是不是原来那段"。

为什么不用 ``inspect.getsource``：打包（PyInstaller）后源码不带，冻结态拿不到；
为什么不用 ``marshal.dumps(func.__code__)``：里面含文件名与行号，挪一行就变，
锁文件会天天报"不符"。这里取 ``co_code + co_consts + co_names + co_varnames``，
既能感知逻辑改动，又不受行号/路径影响。
"""
from __future__ import annotations

import hashlib
from functools import lru_cache
from typing import Any, Callable

__all__ = ["op_impl_hash", "EMPTY_HASH"]

# 与 OpSpec.hash 的默认值同形，便于判断"没锁"与"锁了但为空"。
EMPTY_HASH = "0" * 64


def _fingerprint(fn: Callable[..., Any]) -> bytes:
    code = getattr(fn, "__code__", None)
    if code is None:  # 内建/C 扩展/partial：退化为可调用对象的名字
        return repr(getattr(fn, "__qualname__", repr(fn))).encode("utf-8")
    parts = [
        repr(code.co_code),
        repr(code.co_consts),
        repr(code.co_names),
        repr(code.co_varnames),
        repr(code.co_argcount),
        repr(code.co_kwonlyargcount),
    ]
    return "|".join(parts).encode("utf-8")


@lru_cache(maxsize=None)
def op_impl_hash(fn: Callable[..., Any]) -> str:
    """返回 64 位十六进制指纹；同一逻辑换行/换路径不变，改逻辑必变。"""
    return hashlib.sha256(_fingerprint(fn)).hexdigest()


def is_unset(digest: str | None) -> bool:
    """``""`` / ``"0"*64`` 都视为"未固定"，装载时只提示不拦截。"""
    if not digest:
        return True
    return set(digest) <= {"0"}
