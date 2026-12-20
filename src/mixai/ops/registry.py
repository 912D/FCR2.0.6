"""MixAI 2.0 —— 算子注册表（契约 §2）。

职责：

- ``register(spec, fn, null_policy=...)`` 注册算子；``get(op_id)`` 取用；
  ``list_ops(namespace)`` 列举；``describe()`` / ``ops_lock()`` 输出可进
  handshake 与 ``ops.lock`` 的 JSON 结构。
- 取用的对象带 ``.spec``（``contracts.OpSpec``）与 ``.run(inputs, params)``；
  ``run`` 统一完成：输入/参数/输出键校验、类型校验、null 三态处理、
  异常映射（``MixAIError`` 保留错误码，意外异常统一 INTERNAL）。

**关于 null_policy 的落点**：``contracts.OpSpec``（v1.0.0，只读）没有
``null_policy`` 字段，但契约文档 §2 的算子签名要求每个算子声明它。因此本模块
把 ``null_policy`` 放在注册项 :class:`Op` 上（``op.null_policy``），并由
``op.describe()`` / ``Registry.describe()`` / ``Registry.ops_lock()`` 序列化出
与文档一致的结构；不改 contracts.py。
"""
from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Callable

from ..contracts import ErrorCode, Kind, NullPolicy, OpSpec
from .hashing import op_impl_hash
from ..values import (
    MixAIError,
    as_kind,
    check_kind,
    invalid,
    prepare_null_inputs,
    unbox,
)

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
    "register",
    "specs",
    "validate_spec",
]

OpFn = Callable[[dict[str, Any], dict[str, Any]], Mapping[str, Any]]

_NAMESPACES = frozenset({"math", "str", "table", "graph", "stats", "text", "ml", "pack"})
_OP_KINDS = frozenset({"pure", "weighted", "model", "composite"})
_VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")


# ---------------------------------------------------------------- 校验

def _validate_kind_map(values: Mapping[str, Any], what: str) -> dict[str, Kind]:
    if not isinstance(values, Mapping):
        raise invalid(f"{what} 必须是 dict[str, Kind]")
    result: dict[str, Kind] = {}
    for name, kind in values.items():
        if not isinstance(name, str) or not name:
            raise invalid(f"{what} 的名字必须是非空 str")
        result[name] = as_kind(kind)
    return result


def _validate_policy(policy: NullPolicy | str) -> NullPolicy:
    try:
        return policy if isinstance(policy, NullPolicy) else NullPolicy(policy)
    except (TypeError, ValueError):
        raise invalid(f"未知 null_policy: {policy!r}") from None


def validate_spec(spec: OpSpec) -> None:
    """校验 ``OpSpec`` 是否可注册；不合格抛 INVALID。"""
    if not isinstance(spec, OpSpec):
        raise invalid(f"spec 必须是 OpSpec，实际 {type(spec).__name__}")

    op_id = spec.id
    if not isinstance(op_id, str) or op_id.count(".") != 1:
        raise invalid(f"算子 id 必须是 '命名空间.动作' 形式: {op_id!r}")
    namespace, action = op_id.split(".", 1)
    if not namespace or not action:
        raise invalid(f"算子 id 非法: {op_id!r}")
    if namespace not in _NAMESPACES:
        raise invalid(f"{op_id}: 未知命名空间 {namespace!r}（允许 pack.* 扩展）")
    if spec.kind not in _OP_KINDS:
        raise invalid(f"{op_id}: 未知算子种类 {spec.kind!r}")
    if not isinstance(spec.version, str) or not _VERSION_RE.match(spec.version):
        raise invalid(f"{op_id}: version 必须是 x.y.z，实际 {spec.version!r}")
    if not spec.outputs:
        raise invalid(f"{op_id}: 必须声明至少一个输出")
    if spec.kind == "weighted" and not spec.hash:
        raise invalid(f"{op_id}: weighted 算子必须带 hash")
    if not isinstance(spec.params, Mapping):
        raise invalid(f"{op_id}: params 必须是 dict")
    for name in spec.params:
        if not isinstance(name, str) or not name:
            raise invalid(f"{op_id}: 参数名必须是非空 str")

    _validate_kind_map(spec.inputs, f"{op_id}.inputs")
    _validate_kind_map(spec.outputs, f"{op_id}.outputs")


def _key_diff(given: Mapping[str, Any], expected: Mapping[str, Any]) -> str | None:
    missing = sorted(set(expected) - set(given))
    extra = sorted(set(given) - set(expected))
    if not missing and not extra:
        return None
    parts: list[str] = []
    if missing:
        parts.append(f"缺少 {missing}")
    if extra:
        parts.append(f"多余 {extra}")
    return "，".join(parts)


# ---------------------------------------------------------------- 算子对象

@dataclass(frozen=True)
class Op:
    """注册项：``spec`` + ``null_policy`` + 实现函数；``run`` 是唯一调用入口。"""

    spec: OpSpec
    null_policy: NullPolicy
    fn: OpFn

    @property
    def id(self) -> str:
        return self.spec.id

    @property
    def namespace(self) -> str:
        return self.spec.id.split(".", 1)[0]

    @property
    def impl_hash(self) -> str:
        """``spec.hash`` 优先（weighted 算子自带权重哈希），否则用实现指纹。"""
        return self.spec.hash or op_impl_hash(self.fn)

    def describe(self) -> dict[str, Any]:
        """契约 §2 的算子签名（含 null_policy），供 handshake / ops.lock 使用。"""
        return {
            "id": self.spec.id,
            "kind": self.spec.kind,
            "inputs": {name: kind.value for name, kind in self.spec.inputs.items()},
            "outputs": {name: kind.value for name, kind in self.spec.outputs.items()},
            "params": dict(self.spec.params),
            "null_policy": self.null_policy.value,
            "version": self.spec.version,
            "hash": self.impl_hash,
            "impl": self.spec.impl,
        }

    def run(
        self,
        inputs: Mapping[str, Any] | None = None,
        params: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """校验 → null 三态 → 计算 → 校验输出，返回 Python 原生值 dict。"""
        given_inputs = dict(inputs or {})
        diff = _key_diff(given_inputs, self.spec.inputs)
        if diff is not None:
            raise invalid(f"{self.id}: 输入不匹配（{diff}）")

        merged_params = dict(self.spec.params)
        given_params = dict(params or {})
        unknown_params = sorted(set(given_params) - set(merged_params))
        if unknown_params:
            raise invalid(f"{self.id}: 未知参数 {unknown_params}")
        merged_params.update(given_params)

        all_null, prepared = prepare_null_inputs(
            given_inputs,
            self.null_policy,
            default=merged_params.get("default"),
            op_id=self.id,
        )
        if all_null:
            return {name: None for name in self.spec.outputs}

        checked_inputs: dict[str, Any] = {}
        for name, kind in self.spec.inputs.items():
            checked_inputs[name] = unbox(check_kind(prepared[name], kind))

        try:
            raw = self.fn(checked_inputs, merged_params)
        except MixAIError as exc:
            raise MixAIError(exc.code, f"{self.id}: {exc.message}") from exc
        except Exception as exc:  # 算子实现 bug：不吞掉，映射成 INTERNAL
            raise MixAIError(
                ErrorCode.INTERNAL,
                f"{self.id}: 内部错误 {type(exc).__name__}: {exc}",
            ) from exc

        if not isinstance(raw, Mapping):
            raise MixAIError(
                ErrorCode.INTERNAL,
                f"{self.id}: 算子必须返回 dict，实际 {type(raw).__name__}",
            )
        diff = _key_diff(raw, self.spec.outputs)
        if diff is not None:
            raise MixAIError(ErrorCode.INTERNAL, f"{self.id}: 输出不匹配（{diff}）")

        result: dict[str, Any] = {}
        for name, kind in self.spec.outputs.items():
            try:
                result[name] = unbox(check_kind(raw[name], kind))
            except MixAIError as exc:
                raise MixAIError(
                    ErrorCode.INTERNAL,
                    f"{self.id}: 输出 {name!r} 类型错误（{exc.message}）",
                ) from exc
        return result


# ---------------------------------------------------------------- 注册表

class Registry:
    """一个独立的算子注册表；内置算子注册在进程默认表里。"""

    def __init__(self) -> None:
        self._ops: dict[str, Op] = {}

    # -- 注册 / 取用 --------------------------------------------------
    def register(
        self,
        spec: OpSpec,
        fn: OpFn,
        *,
        null_policy: NullPolicy | str = NullPolicy.PROPAGATE,
    ) -> Op:
        validate_spec(spec)
        if not callable(fn):
            raise invalid(f"{spec.id}: fn 必须可调用")
        policy = _validate_policy(null_policy)
        if policy is NullPolicy.DEFAULT:
            if "default" not in spec.params or spec.params["default"] is None:
                raise invalid(
                    f"{spec.id}: null_policy=default 必须在 params 中声明非 null 的 default"
                )
        if spec.id in self._ops:
            raise invalid(f"算子已注册: {spec.id}")
        op = Op(spec=spec, null_policy=policy, fn=fn)
        self._ops[spec.id] = op
        return op

    def get(self, op_id: str) -> Op:
        try:
            return self._ops[op_id]
        except KeyError:
            raise MixAIError(ErrorCode.NOT_FOUND, f"未注册的算子: {op_id!r}") from None

    def list_ops(self, namespace: str | None = None) -> list[Op]:
        ns = _normalize_namespace(namespace)
        ops = [op for op in self._ops.values() if ns is None or op.namespace == ns]
        return sorted(ops, key=lambda op: op.id)

    def specs(self, namespace: str | None = None) -> list[OpSpec]:
        return [op.spec for op in self.list_ops(namespace)]

    def ids(self) -> list[str]:
        """全部已注册算子 id（供 ``pack.loader`` 等外部组件校验引用）。"""
        return sorted(self._ops)

    def namespaces(self) -> list[str]:
        return sorted({op.namespace for op in self._ops.values()})

    def describe(self, namespace: str | None = None) -> list[dict[str, Any]]:
        return [op.describe() for op in self.list_ops(namespace)]

    def ops_lock(self, namespace: str | None = None) -> list[dict[str, str]]:
        """契约 §6 的 ``ops.lock`` 结构：``[{id, version, hash}]``。"""
        return [
            {"id": op.id, "version": op.spec.version, "hash": op.impl_hash}
            for op in self.list_ops(namespace)
        ]

    def unregister(self, op_id: str) -> bool:
        return self._ops.pop(op_id, None) is not None

    def clear(self) -> None:
        self._ops.clear()

    def __len__(self) -> int:
        return len(self._ops)

    def __contains__(self, op_id: object) -> bool:
        return op_id in self._ops

    def __iter__(self) -> Iterable[Op]:
        return iter(self.list_ops())


def _normalize_namespace(namespace: str | None) -> str | None:
    if namespace is None:
        return None
    ns = namespace.strip()
    if ns.endswith(".*"):
        ns = ns[:-2]
    ns = ns.rstrip(".")
    return ns or None


_DEFAULT = Registry()


def default_registry() -> Registry:
    """进程默认注册表（内置 pure 算子在 ``import mixai.ops`` 时注册）。"""
    return _DEFAULT


def register(
    spec: OpSpec,
    fn: OpFn,
    *,
    null_policy: NullPolicy | str = NullPolicy.PROPAGATE,
) -> Op:
    return _DEFAULT.register(spec, fn, null_policy=null_policy)


def get(op_id: str) -> Op:
    return _DEFAULT.get(op_id)


def list_ops(namespace: str | None = None) -> list[Op]:
    return _DEFAULT.list_ops(namespace)


def specs(namespace: str | None = None) -> list[OpSpec]:
    return _DEFAULT.specs(namespace)


def namespaces() -> list[str]:
    return _DEFAULT.namespaces()


def describe_ops(namespace: str | None = None) -> list[dict[str, Any]]:
    return _DEFAULT.describe(namespace)


def ops_lock(namespace: str | None = None) -> list[dict[str, str]]:
    return _DEFAULT.ops_lock(namespace)
