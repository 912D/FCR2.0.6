"""规则解释器（A1）。

语义（与 docs/契约规范-v1.0.md §3 对齐）
=======================================

* **一轮（round）**：按 ``priority`` 升序扫描规则，取第一条 ``when`` 为真且本次
  运行尚未触发过的规则，执行它的 ``do``。
* **同一条规则一次运行最多触发一次**（``fired`` 集合），触发器只看规则 id。
* **一轮内没有任何字段被写 → 停止**，``reason="no_change"``。所以一轮要么写入
  一个字段、要么终止；不存在 ``while``。
* ``when`` 只读 state 字段，不执行任何动作；``Infer`` 只可能出现在 ``do`` 里
  （编译期就保证了这点，因为 ``Infer`` 是 ``Action``）。
* ``Call`` / ``Infer`` 通过构造器注入的回调执行（``op_resolver`` / ``infer_fn``），
  本模块**不 import** 算子注册表或引擎，避免与 A2/A4 形成 import 环。

关于 ``stop_on_no_write``
-------------------------
契约的字面语义是"本轮没有写入就停"。但 ``Infer`` 在后端不可用时按 §9.3 降级成
``skip``（不写入），此时若立刻停机，``priority`` 更靠后的确定性规则就再也没机会
执行。因此构造器给一个开关：

* ``stop_on_no_write=True``（默认，契约字面语义）：一条规则触发却没写字段 → 停机。
* ``stop_on_no_write=False``（工程模式）：本轮继续向后扫描，直到某条规则真的写了
  字段；整轮都没有写入才停机。``demo`` pack 把 ``infer`` 规则放在最后，两种模式
  结果一致。

值语义
------
* state 是普通 ``dict[str, Any]``，字段名支持点号嵌套：``"row.amount"`` 先找
  同名扁平键，再按 ``.`` 逐层下钻；写入时同理。
* ``Set`` 写一个字段算一次写；``Call``/``Infer`` 写 ``output`` 字段同理；
  ``Foreach`` 只有内部真的写了才算。
* 读不到字段 → ``None``（不抛错）。``Exists`` 看键是否存在，值是不是 ``None``
  不影响。
* 比较不做隐式转换：number 与 text 相比 → ``EvalError(code=INVALID)``。``None``
  参与比较时不报错：``==`` 判等、排序类一律 ``False``（缺字段的规则不炸）。
* 算术传 null → 返回 ``None``（null 传播）；除零 → ``INVALID``；``+`` 支持
  text 拼接。
* ``Foreach`` 的行是**只读**的：往里写（``row.x`` 或直接写别名）→ ``INVALID``。
  表本身按引用传入，不深拷贝（契约 §1）。
* ``Foreach`` 深度只能是 1：编译期拒绝；手工构造的嵌套 IR 在运行期抛
  ``ForeachDepthError``。

对外接口
--------
::

    rules = compile.load_author_rules("packs/demo/rules/01_xxx.json")
    engine = Interpreter(rules, op_resolver=..., infer_fn=...)
    result = engine.run({"amount": 1200})
    result.reason   # "no_change" | "max_rounds"
    result.steps    # tuple[contracts.Step, ...] 可直接进 steps 表

``op_resolver(op_id, inputs, params)`` 返回映射（取 ``output`` 键 / ``result`` 键 /
唯一键）或裸值；``infer_fn(capability, persona, inputs, params)`` 返回映射，支持
``{"label": ..., "confidence": ..., "abstain": bool}`` 或
``{"status": "unavailable"}`` / 抛 ``UnavailableError`` 表示 B 端不可用。
"""
from __future__ import annotations

import operator
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Literal, Mapping, MutableMapping, Sequence

from ..contracts import (
    Action,
    And,
    Arith,
    Call,
    Cmp,
    Const,
    ErrorCode,
    Exists,
    Field,
    Foreach,
    If,
    Infer,
    Kind,
    Node,
    Not,
    Or,
    Rule,
    Set,
    Step,
    Value,
)
from .ir import CallOp, to_jsonable

__all__ = [
    "EvalError",
    "ForeachDepthError",
    "UnavailableError",
    "RunResult",
    "Interpreter",
    "default_op_resolver",
    "default_infer_fn",
    "run",
]

State = dict[str, Any]
OpResolver = Callable[[str, Mapping[str, Any], Mapping[str, Any]], Any]
InferFn = Callable[[str, str, Mapping[str, Any], Mapping[str, Any]], Any]
StopReason = Literal["no_change", "max_rounds"]

_MISSING = object()


class EvalError(RuntimeError):
    """运行期求值错误。``code`` 用契约错误码，便于上层统一映射到 RPC。"""

    def __init__(self, code: ErrorCode | str, message: str) -> None:
        self.code = ErrorCode(code) if not isinstance(code, ErrorCode) else code
        super().__init__(f"[{self.code.value}] {message}")


class ForeachDepthError(EvalError):
    """Foreach 嵌套超过 1 层。"""

    def __init__(self, message: str = "Foreach 只允许 1 层（契约 §3）") -> None:
        super().__init__(ErrorCode.INVALID, message)


class UnavailableError(RuntimeError):
    """B 端不可用（没装引擎 / 没模型 / 管道断开）。解释器会把对应 Infer 降级为 skip。"""


# ------------------------------------------------------------------ 默认回调

def default_op_resolver(op_id: str, inputs: Mapping[str, Any], params: Mapping[str, Any]) -> Any:
    """未注入算子注册表时的默认实现：直接报错（配置问题，不该静默跳过）。"""
    raise NotImplementedError(
        f"未注入 op_resolver，无法调用算子 {op_id!r}；算子注册表在 A2，由上层注入"
    )


def default_infer_fn(
    capability: str, persona: str, inputs: Mapping[str, Any], params: Mapping[str, Any]
) -> Any:
    """未注入 infer 后端时的默认实现：按"引擎不可用"降级，而不是崩。"""
    raise UnavailableError(f"未注入 infer_fn，子体 {persona!r} 的能力 {capability!r} 不可用")


# ------------------------------------------------------------------ 结果

@dataclass(frozen=True)
class RunResult:
    """一次 run 的结果（可直接落 ``runs`` / ``steps`` 表）。"""

    state: Mapping[str, Any]
    steps: tuple[Step, ...]
    reason: StopReason
    rounds: int
    fired: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "reason": self.reason,
            "rounds": self.rounds,
            "fired": list(self.fired),
            "steps": [
                {
                    "seq": s.seq,
                    "rule_id": s.rule_id,
                    "action": s.action,
                    "detail": to_jsonable(dict(s.detail)),
                    "state_after": to_jsonable(dict(s.state_after)),
                }
                for s in self.steps
            ],
            "state": to_jsonable(dict(self.state)),
        }


# ------------------------------------------------------------------ 类型判断

def _is_num(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _kind_of(value: Any) -> Kind:
    if value is None:
        return Kind.NULL
    if isinstance(value, bool):
        return Kind.BOOL
    if _is_num(value):
        return Kind.NUMBER
    if isinstance(value, str):
        return Kind.TEXT
    if isinstance(value, (list, tuple)):
        return Kind.TABLE
    if isinstance(value, Mapping):
        return Kind.GRAPH
    return Kind.NDARRAY


def truthy(value: Any) -> bool:
    """条件位置的"真值"。只接受 number/bool/text/null（契约 §1 第 3 条）。"""
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    if _is_num(value):
        return value != 0
    if isinstance(value, str):
        return value != ""
    raise EvalError(ErrorCode.INVALID, f"条件位置只允许 number/bool/text/null，得到 {type(value).__name__}")


def _take_result(result: Any, output: str | None) -> Any:
    """从算子/子体返回里取输出值：同名键 → "result" 键 → 唯一键 → 裸值。"""
    if isinstance(result, Mapping):
        if output is not None and output in result:
            return result[output]
        if "result" in result:
            return result["result"]
        if len(result) == 1:
            return next(iter(result.values()))
        raise EvalError(
            ErrorCode.INTERNAL,
            f"返回映射 {sorted(result)} 无法定位输出 {output!r}（需要同名键、result 键或唯一键）",
        )
    return result


# ------------------------------------------------------------------ 解释器

class Interpreter:
    """确定性规则解释器。构造后无状态，``run`` 可反复调用（每次独立 fired 集合）。"""

    def __init__(
        self,
        rules: Iterable[Rule],
        *,
        op_resolver: OpResolver | None = None,
        infer_fn: InferFn | None = None,
        max_rounds: int | None = None,
        stop_on_no_write: bool = True,
    ) -> None:
        self._rules: tuple[Rule, ...] = tuple(rules)
        for rule in self._rules:
            if not isinstance(rule, Rule):
                raise TypeError(f"rules 里必须是 contracts.Rule，得到 {type(rule).__name__}")
        # 稳定排序：priority 相同保持传入顺序（文件顺序）
        indexed = sorted(enumerate(self._rules), key=lambda pair: (pair[1].priority, pair[0]))
        self._order: tuple[Rule, ...] = tuple(rule for _, rule in indexed)
        self.op_resolver: OpResolver = op_resolver or default_op_resolver
        self.infer_fn: InferFn = infer_fn or default_infer_fn
        if max_rounds is None:
            max_rounds = len(self._rules) + 2
        if max_rounds < 1:
            raise ValueError("max_rounds 必须 >= 1")
        self.max_rounds = max_rounds
        self.stop_on_no_write = stop_on_no_write

    # -- 只读属性 ---------------------------------------------------
    @property
    def rules(self) -> tuple[Rule, ...]:
        return self._rules

    @property
    def order(self) -> tuple[Rule, ...]:
        """实际执行顺序（priority 升序、同优先级按传入顺序）。"""
        return self._order

    # -- 主循环 -----------------------------------------------------
    def run(self, state: Mapping[str, Any] | None = None) -> RunResult:
        work: State = dict(state or {})
        steps: list[Step] = []
        fired: set[str] = set()
        fired_order: list[str] = []
        rounds = 0
        reason: StopReason = "max_rounds"

        for round_no in range(1, self.max_rounds + 1):
            rounds = round_no
            progressed = False
            for rule in self._order:
                if rule.id in fired:
                    continue
                if not truthy(self.evaluate(rule.when, work)):
                    continue
                fired.add(rule.id)
                fired_order.append(rule.id)
                writes = self._exec_actions(rule.do, work, steps, rule, readonly=(), depth=0)
                if writes:
                    progressed = True
                    break
                if self.stop_on_no_write:
                    # 契约字面语义：这一轮没有写字段 → 停机
                    break
            if not progressed:
                reason = "no_change"
                break

        return RunResult(
            state=work,
            steps=tuple(steps),
            reason=reason,
            rounds=rounds,
            fired=tuple(fired_order),
        )

    # -- 表达式求值 -------------------------------------------------
    def evaluate(self, node: Node, state: Mapping[str, Any]) -> Any:
        """求一个条件/值节点（公开，便于单测和 trace 复算）。"""
        if isinstance(node, Const):
            return node.value.data
        if isinstance(node, Field):
            value = _read_path(state, node.name)
            return None if value is _MISSING else value
        if isinstance(node, Cmp):
            return self._cmp(node.op, self.evaluate(node.left, state), self.evaluate(node.right, state))
        if isinstance(node, Arith):
            return self._arith(node.op, [self.evaluate(a, state) for a in node.args])
        if isinstance(node, And):
            # 短路求值：保留作者的书写顺序
            for arg in node.args:
                if not truthy(self.evaluate(arg, state)):
                    return False
            return True
        if isinstance(node, Or):
            for arg in node.args:
                if truthy(self.evaluate(arg, state)):
                    return True
            return False
        if isinstance(node, Not):
            return not truthy(self.evaluate(node.arg, state))
        if isinstance(node, Exists):
            return _read_path(state, node.field) is not _MISSING
        if isinstance(node, CallOp):
            inputs = {k: self.evaluate(v, state) for k, v in node.inputs.items()}
            result = self.op_resolver(node.op_id, inputs, dict(node.params))
            return _take_result(result, None)
        raise EvalError(ErrorCode.INTERNAL, f"未知表达式节点：{type(node).__name__}")

    # -- 比较 -------------------------------------------------------
    @staticmethod
    def _cmp(op: str, left: Any, right: Any) -> bool:
        if op in ("in", "not in"):
            if right is None:
                return op == "not in"
            if isinstance(right, (str, bytes)):
                raise EvalError(ErrorCode.INVALID, f"{op} 的右侧不能是字符串，请用字段引用或数组字面量")
            if not isinstance(right, (list, tuple, set, frozenset, Mapping)):
                raise EvalError(
                    ErrorCode.INVALID, f"{op} 的右侧必须是集合/表，得到 {type(right).__name__}"
                )
            hit = left in right
            return hit if op == "in" else not hit

        if left is None or right is None:
            if op == "==":
                return left is right
            if op == "!=":
                return left is not right
            return False  # 缺字段不炸：排序类判 False

        if op == "==":
            return _strict_equal(left, right)
        if op == "!=":
            return not _strict_equal(left, right)
        if not (_is_num(left) and _is_num(right)) and not (
            isinstance(left, str) and isinstance(right, str)
        ):
            raise EvalError(
                ErrorCode.INVALID,
                f"比较 {op!r} 不允许 {_kind_of(left).value} 与 {_kind_of(right).value} 混用（不做隐式转换）",
            )
        return bool(_ORDER_OPS[op](left, right))

    # -- 算术 -------------------------------------------------------
    @staticmethod
    def _arith(op: str, args: Sequence[Any]) -> Any:
        if not args:
            raise EvalError(ErrorCode.INVALID, "算术节点没有操作数")
        if any(a is None for a in args):
            return None  # null 传播
        if op == "+" and all(isinstance(a, str) for a in args):
            # 字符串 "+" 用作"追加"：已经出现过的片段不再重复追加，
            # 否则同一条记录每跑一次就会把同一句必查项再拼一遍。
            out = args[0]
            for part in args[1:]:
                if part and part in out:
                    continue
                out = out + part
            return out
        if not all(_is_num(a) for a in args):
            raise EvalError(
                ErrorCode.INVALID,
                f"算术 {op!r} 只接受 number，得到 {[_kind_of(a).value for a in args]}",
            )
        if len(args) == 1:
            if op == "-":
                return -args[0]
            raise EvalError(ErrorCode.INVALID, f"算术 {op!r} 需要至少 2 个操作数")
        try:
            if op == "/":
                if any(a == 0 for a in args[1:]):
                    raise EvalError(ErrorCode.INVALID, "除以零")
                result = args[0]
                for a in args[1:]:
                    result = result / a
                return result
            if op == "//":
                if any(a == 0 for a in args[1:]):
                    raise EvalError(ErrorCode.INVALID, "整除零")
                result = args[0]
                for a in args[1:]:
                    result = result // a
                return result
            if op == "%":
                if any(a == 0 for a in args[1:]):
                    raise EvalError(ErrorCode.INVALID, "模零")
                result = args[0]
                for a in args[1:]:
                    result = result % a
                return result
            if op == "**":
                result = args[0]
                for a in args[1:]:
                    result = result**a
                return result
            func = _ARITH_OPS[op]
            result = args[0]
            for a in args[1:]:
                result = func(result, a)
            return result
        except EvalError:
            raise
        except (OverflowError, ZeroDivisionError, TypeError) as exc:
            raise EvalError(ErrorCode.INVALID, f"算术 {op!r} 失败：{exc}") from exc

    # -- 动作 -------------------------------------------------------
    def _exec_actions(
        self,
        actions: Sequence[Action],
        state: State,
        steps: list[Step],
        rule: Rule,
        *,
        readonly: tuple[str, ...],
        depth: int,
    ) -> int:
        writes = 0
        for action in actions:
            if isinstance(action, Set):
                value = self.evaluate(action.value, state)
                old = _read_path(state, action.field)
                if value is None:
                    # 契约补充：写 null 视为“不写”（null 不落 state），记一次 skip 便于回放
                    steps.append(
                        self._step(
                            steps,
                            rule,
                            "skip",
                            {"reason": "null", "field": action.field, "action": "set"},
                            state,
                            hide=readonly,
                        )
                    )
                    continue
                self._write(action.field, value, state, readonly)
                steps.append(
                    self._step(
                        steps,
                        rule,
                        "set",
                        {
                            "field": action.field,
                            "value": to_jsonable(value),
                            "old": None if old is _MISSING else to_jsonable(old),
                        },
                        state,
                        hide=readonly,
                    )
                )
                writes += 1

            elif isinstance(action, Call):
                inputs = {k: self.evaluate(v, state) for k, v in action.inputs.items()}
                result = self.op_resolver(action.op_id, inputs, dict(action.params))
                value = _take_result(result, action.output)
                old = _read_path(state, action.output)
                if value is None:
                    # 同上：算子返回 null（例如 null_policy=propagate）时不写字段
                    steps.append(
                        self._step(
                            steps,
                            rule,
                            "skip",
                            {
                                "reason": "null",
                                "op_id": action.op_id,
                                "output": action.output,
                                "params": to_jsonable(dict(action.params)),
                            },
                            state,
                            hide=readonly,
                        )
                    )
                    continue
                self._write(action.output, value, state, readonly)
                steps.append(
                    self._step(
                        steps,
                        rule,
                        "call",
                        {
                            "op_id": action.op_id,
                            "output": action.output,
                            "value": to_jsonable(value),
                            "old": None if old is _MISSING else to_jsonable(old),
                            "params": to_jsonable(dict(action.params)),
                        },
                        state,
                        hide=readonly,
                    )
                )
                writes += 1

            elif isinstance(action, Infer):
                inputs = {k: self.evaluate(v, state) for k, v in action.inputs.items()}
                detail_base = {
                    "capability": action.capability,
                    "persona": action.persona,
                    "output": action.output,
                    "inputs": to_jsonable(inputs),
                }
                family = getattr(action, "family", "") or ""
                if family:
                    detail_base["family"] = family
                try:
                    params = dict(action.params)
                    if family:
                        params["family"] = family
                    result = self.infer_fn(
                        action.capability, action.persona, inputs, params
                    )
                except UnavailableError as exc:
                    # §9.3：B 端不可用 → 降级 skip 并记录，不崩
                    steps.append(
                        self._step(
                            steps,
                            rule,
                            "skip",
                            {**detail_base, "reason": "unavailable", "message": str(exc)},
                            state,
                            hide=readonly,
                        )
                    )
                    continue
                if isinstance(result, Mapping) and result.get("status") == "unavailable":
                    steps.append(
                        self._step(
                            steps,
                            rule,
                            "skip",
                            {**detail_base, "reason": "unavailable"},
                            state,
                            hide=readonly,
                        )
                    )
                    continue
                if isinstance(result, Mapping) and result.get("abstain"):
                    value = None
                else:
                    value = _take_result(result, action.output)
                old = _read_path(state, action.output)
                self._write(action.output, value, state, readonly)
                steps.append(
                    self._step(
                        steps,
                        rule,
                        "infer",
                        {
                            **detail_base,
                            "value": to_jsonable(value),
                            "old": None if old is _MISSING else to_jsonable(old),
                            "abstain": bool(isinstance(result, Mapping) and result.get("abstain")),
                            "confidence": to_jsonable(result.get("confidence"))
                            if isinstance(result, Mapping)
                            else None,
                        },
                        state,
                        hide=readonly,
                    )
                )
                writes += 1

            elif isinstance(action, If):
                branch = action.then if truthy(self.evaluate(action.cond, state)) else action.otherwise
                writes += self._exec_actions(
                    branch, state, steps, rule, readonly=readonly, depth=depth
                )

            elif isinstance(action, Foreach):
                if depth >= 1:
                    raise ForeachDepthError(
                        f"规则 {rule.id!r} 的 Foreach 嵌套超过 1 层"
                    )
                writes += self._exec_foreach(action, state, steps, rule, readonly=readonly)

            else:
                raise EvalError(ErrorCode.INTERNAL, f"未知动作节点：{type(action).__name__}")
        return writes

    def _exec_foreach(
        self,
        action: Foreach,
        state: State,
        steps: list[Step],
        rule: Rule,
        *,
        readonly: tuple[str, ...],
    ) -> int:
        table = _read_path(state, action.table)
        if table is _MISSING or table is None:
            return 0  # 表不存在 → 空遍历（不写、不炸）
        if not isinstance(table, (list, tuple)):
            raise EvalError(
                ErrorCode.INVALID,
                f"Foreach 的表 {action.table!r} 必须是 list[dict]，得到 {type(table).__name__}",
            )
        rows = list(table)
        if action.limit is not None:
            if not isinstance(action.limit, int) or isinstance(action.limit, bool) or action.limit < 0:
                raise EvalError(ErrorCode.INVALID, "Foreach.limit 必须是非负整数")
            rows = rows[: action.limit]

        writes = 0
        sentinel = _MISSING
        had_previous = action.item in state
        previous = state[action.item] if had_previous else sentinel
        try:
            for row in rows:
                if not isinstance(row, Mapping):
                    raise EvalError(
                        ErrorCode.INVALID,
                        f"Foreach 的行必须是 dict，得到 {type(row).__name__}",
                    )
                state[action.item] = row
                writes += self._exec_actions(
                    action.do,
                    state,
                    steps,
                    rule,
                    readonly=readonly + (action.item,),
                    depth=1,  # 深度已到 1，再遇到 Foreach 直接抛
                )
        finally:
            if had_previous:
                state[action.item] = previous
            else:
                state.pop(action.item, None)
        return writes

    def _write(
        self, field: str, value: Any, state: State, readonly: tuple[str, ...]
    ) -> None:
        for prefix in readonly:
            if field == prefix or field.startswith(prefix + "."):
                raise EvalError(
                    ErrorCode.INVALID,
                    f"Foreach 的行别名 {prefix!r} 是只读的，不允许写 {field!r}（契约 §1）",
                )
        _write_path(state, field, value)

    @staticmethod
    def _step(
        steps: list[Step],
        rule: Rule,
        action: str,
        detail: Mapping[str, Any],
        state: Mapping[str, Any],
        hide: tuple[str, ...] = (),
    ) -> Step:
        # hide 里的键是 Foreach 的循环变量：只活在一层动作里，不该进快照
        snapshot = {k: v for k, v in state.items() if k not in hide}
        return Step(
            seq=len(steps) + 1,
            rule_id=rule.id,
            action=action,
            detail=dict(detail),
            state_after=to_jsonable(snapshot),
        )


# ------------------------------------------------------------------ 路径与算子表

def _read_path(state: Mapping[str, Any], path: str) -> Any:
    """先找扁平键（允许键名自含点号），再按 ``.`` 下钻；找不到返回 _MISSING。"""
    if path in state:
        return state[path]
    if "." not in path:
        return _MISSING
    current: Any = state
    for part in path.split("."):
        if not isinstance(current, Mapping) or part not in current:
            return _MISSING
        current = current[part]
    return current


def _write_path(state: MutableMapping[str, Any], path: str, value: Any) -> None:
    if path in state or "." not in path:
        state[path] = value
        return
    parts = path.split(".")
    current: MutableMapping[str, Any] = state
    for part in parts[:-1]:
        nxt = current.get(part)
        if nxt is None:
            nxt = {}
            current[part] = nxt
        if not isinstance(nxt, MutableMapping):
            raise EvalError(
                ErrorCode.INVALID,
                f"写 {path!r} 时中间节点 {part!r} 不是映射（{type(nxt).__name__}）",
            )
        current = nxt
    current[parts[-1]] = value


def _strict_equal(left: Any, right: Any) -> bool:
    """同类型才比，跨类型直接 False（number/text 混比在 _cmp 里已经报 INVALID）。"""
    if left is None or right is None:
        return left is right
    left_kind, right_kind = _kind_of(left), _kind_of(right)
    if left_kind is not right_kind:
        return False
    return bool(left == right)


_ORDER_OPS: dict[str, Callable[[Any, Any], bool]] = {
    "<": operator.lt,
    "<=": operator.le,
    ">": operator.gt,
    ">=": operator.ge,
}

_ARITH_OPS: dict[str, Callable[[Any, Any], Any]] = {
    "+": operator.add,
    "-": operator.sub,
    "*": operator.mul,
}


# ------------------------------------------------------------------ 便捷函数

def run(
    rules: Iterable[Rule],
    state: Mapping[str, Any] | None = None,
    *,
    op_resolver: OpResolver | None = None,
    infer_fn: InferFn | None = None,
    max_rounds: int | None = None,
    stop_on_no_write: bool = True,
) -> RunResult:
    """一次性的 ``Interpreter(...).run(state)``。"""
    return Interpreter(
        rules,
        op_resolver=op_resolver,
        infer_fn=infer_fn,
        max_rounds=max_rounds,
        stop_on_no_write=stop_on_no_write,
    ).run(state)
