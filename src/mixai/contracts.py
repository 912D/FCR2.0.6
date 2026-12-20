"""MixAI 2.0 —— 契约层（唯一共享类型定义）。

任何模块只允许依赖本文件，不允许互相定义"第二套"类型。
与 docs/契约规范-v1.0.md 一一对应；改这里必须同步改文档，并把
CONTRACT_VERSION 加一。
"""
from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Literal, Mapping, Sequence

CONTRACT_VERSION = "1.0.3"

# ---------------------------------------------------------------- 值类型

class Kind(str, Enum):
    NUMBER = "number"
    BOOL = "bool"
    TEXT = "text"
    NDARRAY = "ndarray"
    TABLE = "table"
    GRAPH = "graph"
    NULL = "null"


class NullPolicy(str, Enum):
    PROPAGATE = "propagate"   # 默认：输入有 null → 输出 null
    ERROR = "error"           # 输入有 null → 报错
    DEFAULT = "default"       # 输入有 null → 用 params.default


@dataclass(frozen=True)
class Handle:
    """大对象引用。跨进程/进 trace 一律用句柄，不传实体。"""
    ref: str
    shape: tuple[int, ...] | None = None
    dtype: str | None = None


@dataclass(frozen=True)
class Value:
    kind: Kind
    data: Any = None

    # 便捷构造
    @staticmethod
    def num(x: float | int) -> "Value":
        return Value(Kind.NUMBER, x)

    @staticmethod
    def text(s: str) -> "Value":
        return Value(Kind.TEXT, s)

    @staticmethod
    def boolean(b: bool) -> "Value":
        return Value(Kind.BOOL, b)

    @staticmethod
    def null() -> "Value":
        return Value(Kind.NULL, None)


# ---------------------------------------------------------------- 规则 IR

class Node:
    """条件/值表达式的基类（12 节点里的 8 个）。"""


@dataclass(frozen=True)
class Const(Node):
    value: Value


@dataclass(frozen=True)
class Field(Node):
    name: str


@dataclass(frozen=True)
class Cmp(Node):
    op: Literal["==", "!=", "<", "<=", ">", ">=", "in", "not in"]
    left: Node
    right: Node


@dataclass(frozen=True)
class Arith(Node):
    op: Literal["+", "-", "*", "/", "//", "%", "**"]
    args: tuple[Node, ...]


@dataclass(frozen=True)
class And(Node):
    args: tuple[Node, ...]


@dataclass(frozen=True)
class Or(Node):
    args: tuple[Node, ...]


@dataclass(frozen=True)
class Not(Node):
    arg: Node


@dataclass(frozen=True)
class Exists(Node):
    """字段存在性（有 / 无），不看值。"""
    field: str


class Action:
    """动作节点（12 节点里的 5 个）。"""


@dataclass(frozen=True)
class Set(Action):
    field: str
    value: Node


@dataclass(frozen=True)
class Call(Action):
    """调用组2算子（纯函数 / 带权算子）。"""
    op_id: str
    inputs: Mapping[str, Node]
    output: str
    params: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Infer(Action):
    """调用组1能力（母体 ⊕ 子体）。"""
    capability: str            # classify / score / extract / rank / generate
    persona: str               # 子体 id；用 family 时留空
    inputs: Mapping[str, Node]
    output: str
    params: Mapping[str, Any] = field(default_factory=dict)
    family: str = ""           # M6：门控族 id；非空时由 Gate 在 persona 之间加权


@dataclass(frozen=True)
class If(Action):
    cond: Node
    then: tuple[Action, ...]
    otherwise: tuple[Action, ...] = ()


@dataclass(frozen=True)
class Foreach(Action):
    """遍历一张表；item 是每行的别名。"""
    table: str
    item: str
    do: tuple[Action, ...]
    limit: int | None = None


@dataclass(frozen=True)
class Rule:
    id: str
    priority: int
    when: Node
    do: tuple[Action, ...]
    description: str = ""
    gate: str | None = None          # 静态引用族名（可追溯）
    group: str = "default"

    def read_fields(self) -> frozenset[str]:
        """条件里读到的字段——增量匹配的唯一依据（条件不得读动作产出之外的东西）。"""
        raise NotImplementedError  # 由 rules/ir.py 提供实现

# ---------------------------------------------------------------- 算子

OpKind = Literal["pure", "weighted", "model", "composite"]


@dataclass(frozen=True)
class OpSpec:
    id: str
    kind: OpKind
    inputs: Mapping[str, Kind]       # 名称 → 值类型
    outputs: Mapping[str, Kind]
    params: Mapping[str, Any] = field(default_factory=dict)   # 默认参数
    version: str = "1.0.0"
    hash: str = ""                   # weighted 必须非空
    impl: str = ""                   # 模块:函数，供注册表加载


# ---------------------------------------------------------------- 子体 / 族

@dataclass(frozen=True)
class Capability:
    kind: Literal["classify", "score", "extract", "rank", "generate"]
    inputs: Mapping[str, Kind]
    output: Mapping[str, Kind]
    confidence: bool = True
    abstain: bool = True


@dataclass(frozen=True)
class Family:
    """M6：门控族——同一 capability 的若干子体，按 g = softmax(g0 + delta) 加权。"""

    id: str
    capability: Mapping[str, Any]          # {"kind": "classify", "labels": [...]}
    members: tuple[Mapping[str, Any], ...]  # [{"persona": "a", "g0": 0.6}, ...]
    gate: Mapping[str, Any] = field(default_factory=dict)  # max_delta/cooldown_steps/learning


@dataclass(frozen=True)
class SubAgent:
    """特化单元：只存"另一半"，不存母体副本。"""
    id: str
    scope: str                       # pack:<name> | base:<model> | op:<name>
    type: Literal["prompt", "adapter", "gate", "hybrid"]
    spec: Mapping[str, Any]
    capability: Capability
    bound_to: Mapping[str, str]      # {base, version, hash}
    guard: Mapping[str, Any] = field(default_factory=dict)   # {max_delta, cooldown_steps}
    lineage: Mapping[str, Any] = field(default_factory=dict)


# ---------------------------------------------------------------- 包 / 会话 / 轨迹

@dataclass(frozen=True)
class PackManifest:
    name: str
    version: str
    schema_version: str = CONTRACT_VERSION
    rules: tuple[str, ...] = ()
    tables: tuple[str, ...] = ()
    agents: tuple[str, ...] = ()
    ops_lock: str = "ops.lock"


@dataclass
class Session:
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    client_id: str = ""
    persona: str = ""
    spec_hash: str = ""
    context_len: int = 0
    created_at: float = field(default_factory=time.time)
    last_used_at: float = field(default_factory=time.time)


@dataclass(frozen=True)
class Step:
    """trace 的一步。"""
    seq: int
    rule_id: str | None
    action: str
    detail: Mapping[str, Any]
    state_after: Mapping[str, Any]


# ---------------------------------------------------------------- RPC

@dataclass(frozen=True)
class RpcRequest:
    id: str
    method: str
    params: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class RpcResponse:
    id: str
    ok: bool
    result: Any = None
    error: Mapping[str, Any] | None = None


class ErrorCode(str, Enum):
    NOT_FOUND = "NOT_FOUND"
    INVALID = "INVALID"
    VERSION_MISMATCH = "VERSION_MISMATCH"
    UNAVAILABLE = "UNAVAILABLE"     # 引擎/模型不在——与"答不知道"区分
    BUSY = "BUSY"                   # 会话上限
    INTERNAL = "INTERNAL"
