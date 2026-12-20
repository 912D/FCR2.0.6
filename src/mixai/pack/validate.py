"""pack 内容校验：版本主号、子体三要素。

设计原则（对应 docs/契约规范-v1.0.md 第 5、6 节）：
- ``eval.n == 0`` 的子体不许入库（也没有 eval 的同样拒绝）；
- ``bound_to`` 缺 ``base`` / ``version`` / ``hash`` 任一字段即拒绝；
- ``capability.kind`` 只允许 classify / score / extract / rank / generate。

这里只依赖 ``contracts``，不 import ``mixai.rules`` / ``mixai.db`` / ``mixai.ops``，
方便单测与独立运行。
"""
from __future__ import annotations

import re
from typing import Any, Mapping, Sequence, cast

from ..contracts import CONTRACT_VERSION, Capability, Family, Kind, SubAgent
from .errors import PackError, VersionMismatch

#: 合法能力类型（契约第 5 节）
CAPABILITY_KINDS: frozenset[str] = frozenset(
    {"classify", "score", "extract", "rank", "generate"}
)

#: 合法子体类型（契约 SubAgent.type）
SUBAGENT_TYPES: frozenset[str] = frozenset({"prompt", "adapter", "gate", "hybrid"})

#: bound_to 必填字段
BOUND_TO_FIELDS: tuple[str, ...] = ("base", "version", "hash")

#: scope 的合法形状。以前只校验"是字符串"，`pack:sci-camp` 与 `base:...` 都算对，
#: 但写错（少冒号、用空格）也没有任何提示。
_SCOPE_RE = re.compile(r"^(pack|base|op):[A-Za-z0-9][A-Za-z0-9_.\-]*$")

_VERSION_RE = re.compile(r"^\d+(?:\.\d+)*$")


def schema_major(version: Any) -> int:
    """取版本主号；格式不合法抛 ``PackError(INVALID)``。"""
    if not isinstance(version, str) or not _VERSION_RE.match(version.strip()):
        raise PackError(
            f"invalid version {version!r}; expected dotted integers such as '1.0.0'",
            detail={"version": version},
        )
    return int(version.strip().split(".", 1)[0])


def check_schema_version(
    schema_version: Any,
    contract_version: str = CONTRACT_VERSION,
) -> None:
    """校验 pack 的 schema_version 主号与契约一致，否则抛 VERSION_MISMATCH。"""
    expected_major = schema_major(contract_version)
    got_major = schema_major(schema_version)
    if got_major != expected_major:
        raise VersionMismatch(
            schema_version,
            contract_version,
            detail={"expected_major": expected_major, "got_major": got_major},
        )


def _require_mapping(value: Any, label: str, agent_id: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise PackError(
            f"agent {agent_id!r}: {label} must be an object, got {type(value).__name__}",
            detail={"agent": agent_id, "field": label},
        )
    return value


def _validate_kind_map(
    value: Any,
    label: str,
    agent_id: str,
) -> dict[str, str]:
    """校验 ``{name: value_kind}`` 映射，返回纯字符串字典。"""
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise PackError(
            f"agent {agent_id!r}: {label} must be an object",
            detail={"agent": agent_id, "field": label},
        )
    out: dict[str, str] = {}
    for name, kind in value.items():
        if not isinstance(name, str) or not name:
            raise PackError(
                f"agent {agent_id!r}: {label} has a non-string port name {name!r}",
                detail={"agent": agent_id, "field": label},
            )
        if not isinstance(kind, str):
            raise PackError(
                f"agent {agent_id!r}: {label}.{name} must be a value-kind string, "
                f"got {kind!r}",
                detail={"agent": agent_id, "field": f"{label}.{name}"},
            )
        try:
            out[name] = Kind(kind).value
        except ValueError:
            raise PackError(
                f"agent {agent_id!r}: {label}.{name} uses illegal value kind {kind!r}",
                detail={
                    "agent": agent_id,
                    "field": f"{label}.{name}",
                    "allowed": [k.value for k in Kind],
                },
            ) from None
    return out


def validate_subagent(payload: Mapping[str, Any]) -> SubAgent:
    """把一份子体 JSON 校验并转成 ``contracts.SubAgent``。

    抛 ``PackError(INVALID)``；``eval.n`` 必须存在且为正整数。
    """
    if not isinstance(payload, Mapping):
        raise PackError(
            f"subagent must be a JSON object, got {type(payload).__name__}"
        )

    agent_id = payload.get("id")
    if not isinstance(agent_id, str) or not agent_id.strip():
        raise PackError("subagent is missing a non-empty string 'id'")
    agent_id = agent_id.strip()

    # ---- capability.kind -------------------------------------------------
    capability_obj = payload.get("capability")
    if not isinstance(capability_obj, Mapping):
        raise PackError(
            f"agent {agent_id!r}: missing 'capability' object",
            detail={"agent": agent_id, "field": "capability"},
        )
    kind = capability_obj.get("kind")
    if kind not in CAPABILITY_KINDS:
        raise PackError(
            f"agent {agent_id!r}: illegal capability.kind {kind!r}; "
            f"allowed: {sorted(CAPABILITY_KINDS)}",
            detail={
                "agent": agent_id,
                "field": "capability.kind",
                "allowed": sorted(CAPABILITY_KINDS),
            },
        )

    confidence = capability_obj.get("confidence", True)
    abstain = capability_obj.get("abstain", True)
    if not isinstance(confidence, bool) or not isinstance(abstain, bool):
        raise PackError(
            f"agent {agent_id!r}: capability.confidence/abstain must be booleans",
            detail={"agent": agent_id, "field": "capability"},
        )

    capability = Capability(
        kind=cast(Any, kind),  # 已用 CAPABILITY_KINDS 收窄
        inputs=_validate_kind_map(capability_obj.get("inputs"), "capability.inputs", agent_id),
        output=_validate_kind_map(capability_obj.get("output"), "capability.output", agent_id),
        confidence=confidence,
        abstain=abstain,
    )

    # ---- bound_to --------------------------------------------------------
    bound = payload.get("bound_to")
    if not isinstance(bound, Mapping):
        raise PackError(
            f"agent {agent_id!r}: missing 'bound_to' object",
            detail={"agent": agent_id, "field": "bound_to"},
        )
    missing = [
        field
        for field in BOUND_TO_FIELDS
        if not isinstance(bound.get(field), str) or not str(bound.get(field)).strip()
    ]
    if missing:
        raise PackError(
            f"agent {agent_id!r}: bound_to missing field(s): {', '.join(missing)}",
            detail={"agent": agent_id, "field": "bound_to", "missing": missing},
        )
    bound_to: dict[str, str] = {field: str(bound[field]).strip() for field in BOUND_TO_FIELDS}
    for extra_key, extra_value in bound.items():
        if extra_key not in bound_to and isinstance(extra_key, str) and isinstance(extra_value, str):
            bound_to[extra_key] = extra_value

    # ---- lineage.eval.n --------------------------------------------------
    lineage_obj = payload.get("lineage")
    if not isinstance(lineage_obj, Mapping):
        raise PackError(
            f"agent {agent_id!r}: missing 'lineage' (lineage.eval.n is required)",
            detail={"agent": agent_id, "field": "lineage"},
        )
    eval_obj = lineage_obj.get("eval")
    if not isinstance(eval_obj, Mapping):
        raise PackError(
            f"agent {agent_id!r}: missing lineage.eval (n must be > 0)",
            detail={"agent": agent_id, "field": "lineage.eval"},
        )
    n = eval_obj.get("n")
    if isinstance(n, bool) or not isinstance(n, int) or n <= 0:
        raise PackError(
            f"agent {agent_id!r}: lineage.eval.n must be a positive integer, got {n!r} "
            "(n == 0 subagents may not be stored)",
            detail={"agent": agent_id, "field": "lineage.eval.n", "n": n},
        )

    # ---- 其余可选字段 ----------------------------------------------------
    agent_type = payload.get("type", "prompt")
    if agent_type not in SUBAGENT_TYPES:
        raise PackError(
            f"agent {agent_id!r}: illegal type {agent_type!r}; "
            f"allowed: {sorted(SUBAGENT_TYPES)}",
            detail={"agent": agent_id, "field": "type", "allowed": sorted(SUBAGENT_TYPES)},
        )

    scope = payload.get("scope", "")
    if not isinstance(scope, str):
        raise PackError(
            f"agent {agent_id!r}: 'scope' must be a string",
            detail={"agent": agent_id, "field": "scope"},
        )
    if scope and not _SCOPE_RE.fullmatch(scope):
        raise PackError(
            f"agent {agent_id!r}: illegal 'scope' {scope!r}; "
            f"允许 pack:<name> / base:<model> / op:<name>",
            detail={"agent": agent_id, "field": "scope"},
        )

    spec = payload.get("spec", {})
    guard = payload.get("guard", {})
    if not isinstance(spec, Mapping):
        raise PackError(
            f"agent {agent_id!r}: 'spec' must be an object",
            detail={"agent": agent_id, "field": "spec"},
        )
    if not isinstance(guard, Mapping):
        raise PackError(
            f"agent {agent_id!r}: 'guard' must be an object",
            detail={"agent": agent_id, "field": "guard"},
        )

    return SubAgent(
        id=agent_id,
        scope=scope,
        type=cast(Any, agent_type),  # 已用 SUBAGENT_TYPES 收窄
        spec=dict(spec),
        capability=capability,
        bound_to=bound_to,
        guard=dict(guard),
        lineage=dict(lineage_obj),
    )


def validate_agents(payloads: Sequence[Mapping[str, Any]]) -> tuple[SubAgent, ...]:
    """校验一组子体；id 重复按契约拒绝（不做静默取一）。"""
    if isinstance(payloads, Mapping):  # 容忍单对象误用
        payloads = [payloads]
    agents: list[SubAgent] = []
    seen: dict[str, int] = {}
    for index, payload in enumerate(payloads):
        agent = validate_subagent(payload)
        if agent.id in seen:
            raise PackError(
                f"duplicate subagent id {agent.id!r} "
                f"(positions {seen[agent.id]} and {index})",
                detail={"agent": agent.id},
            )
        seen[agent.id] = index
        agents.append(agent)
    return tuple(agents)


#: 兼容别名
validate_agent = validate_subagent


# --------------------------------------------------------------------- 门控族（M6-B）

def _agent_index(agents: Any) -> dict[str, SubAgent]:
    """把"子体集合"归一成 ``{id: SubAgent}``；容忍序列、映射与 ``LoadedPack``。"""
    if agents is None:
        return {}
    if isinstance(agents, Mapping):
        return {str(key): value for key, value in agents.items()}
    for attr in ("agents",):
        value = getattr(agents, attr, None)
        if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
            agents = value
            break
    index: dict[str, SubAgent] = {}
    for item in agents:
        agent_id = getattr(item, "id", None)
        if isinstance(agent_id, str):
            index[agent_id] = item
    return index


def _member_labels(agent: SubAgent) -> tuple[str, ...]:
    """子体 spec.decode.choices（声明了才返回，否则空元组）。"""
    spec = agent.spec if isinstance(agent.spec, Mapping) else {}
    decode = spec.get("decode") if isinstance(spec.get("decode"), Mapping) else {}
    raw = decode.get("choices")
    if not isinstance(raw, (list, tuple)):
        return ()
    return tuple(str(item) for item in raw)


def validate_family(payload: Mapping[str, Any], agents: Any) -> Family:
    """校验一个 ``families/*.json`` 并转成 ``contracts.Family``。

    规则（M6-施工标准 §一 M6-B）：

    * ``id`` 非空、成员至少一个且不重复；
    * 每个成员的 ``persona`` 必须在 pack 的子体里存在；
    * 成员的 ``capability.kind`` 必须等于 family 的 ``capability.kind``；
    * 若 family 声明了 ``capability.labels``，必须与成员 ``spec.decode.choices`` 一致；
      成员之间声明的 choices 也必须一致；
    * ``Σ g0 > 0``（全是 0 或负数无法形成有意义的权重）；
    * ``gate.max_delta`` 为正数、``cooldown_steps`` 为非负整数、``learning`` 为布尔。
    """
    if not isinstance(payload, Mapping):
        raise PackError(
            f"family must be a JSON object, got {type(payload).__name__}"
        )

    family_id = payload.get("id")
    if not isinstance(family_id, str) or not family_id.strip():
        raise PackError("family is missing a non-empty string 'id'")
    family_id = family_id.strip()

    # ---- capability ------------------------------------------------------
    capability_obj = payload.get("capability")
    if not isinstance(capability_obj, Mapping):
        raise PackError(
            f"family {family_id!r}: missing 'capability' object",
            detail={"family": family_id, "field": "capability"},
        )
    kind = capability_obj.get("kind")
    if kind not in CAPABILITY_KINDS:
        raise PackError(
            f"family {family_id!r}: illegal capability.kind {kind!r}; "
            f"allowed: {sorted(CAPABILITY_KINDS)}",
            detail={"family": family_id, "field": "capability.kind"},
        )

    labels: tuple[str, ...] = ()
    raw_labels = capability_obj.get("labels")
    if raw_labels is not None:
        if not isinstance(raw_labels, (list, tuple)) or not raw_labels:
            raise PackError(
                f"family {family_id!r}: capability.labels must be a non-empty array",
                detail={"family": family_id, "field": "capability.labels"},
            )
        out_labels: list[str] = []
        for index, item in enumerate(raw_labels):
            if not isinstance(item, str) or not item.strip():
                raise PackError(
                    f"family {family_id!r}: capability.labels[{index}] must be a "
                    f"non-empty string, got {item!r}",
                    detail={"family": family_id, "field": "capability.labels"},
                )
            if item.strip() in out_labels:
                raise PackError(
                    f"family {family_id!r}: duplicate label {item.strip()!r}",
                    detail={"family": family_id, "field": "capability.labels"},
                )
            out_labels.append(item.strip())
        labels = tuple(out_labels)

    # ---- members ---------------------------------------------------------
    raw_members = payload.get("members")
    if not isinstance(raw_members, (list, tuple)) or not raw_members:
        raise PackError(
            f"family {family_id!r}: 'members' must be a non-empty array",
            detail={"family": family_id, "field": "members"},
        )

    index = _agent_index(agents)
    members: list[dict[str, Any]] = []
    seen: set[str] = set()
    member_labels: dict[str, tuple[str, ...]] = {}
    g0_sum = 0.0
    for position, item in enumerate(raw_members):
        if not isinstance(item, Mapping):
            raise PackError(
                f"family {family_id!r}: members[{position}] must be an object",
                detail={"family": family_id, "field": f"members[{position}]"},
            )
        persona = item.get("persona")
        if not isinstance(persona, str) or not persona.strip():
            raise PackError(
                f"family {family_id!r}: members[{position}].persona must be a "
                f"non-empty string, got {persona!r}",
                detail={"family": family_id, "field": f"members[{position}].persona"},
            )
        persona = persona.strip()
        if persona in seen:
            raise PackError(
                f"family {family_id!r}: duplicate member {persona!r}",
                detail={"family": family_id, "member": persona},
            )
        seen.add(persona)

        agent = index.get(persona)
        if agent is None:
            raise PackError(
                f"family {family_id!r}: member {persona!r} is not a subagent of this pack",
                detail={"family": family_id, "member": persona},
            )
        agent_kind = getattr(getattr(agent, "capability", None), "kind", None)
        agent_kind = getattr(agent_kind, "value", agent_kind)
        if agent_kind != kind:
            raise PackError(
                f"family {family_id!r}: member {persona!r} has capability.kind "
                f"{agent_kind!r}, family declares {kind!r}",
                detail={"family": family_id, "member": persona, "field": "capability.kind"},
            )

        g0 = item.get("g0", 0.0)
        if isinstance(g0, bool) or not isinstance(g0, (int, float)):
            raise PackError(
                f"family {family_id!r}: member {persona!r} g0 must be a number, got {g0!r}",
                detail={"family": family_id, "member": persona, "field": "g0"},
            )
        g0_sum += float(g0)

        choices = _member_labels(agent)
        if choices:
            member_labels[persona] = choices
        members.append({"persona": persona, "g0": float(g0)})

    if labels:
        for persona, choices in member_labels.items():
            if set(choices) != set(labels):
                raise PackError(
                    f"family {family_id!r}: member {persona!r} declares choices "
                    f"{list(choices)}, family labels {list(labels)}",
                    detail={"family": family_id, "member": persona, "field": "capability.labels"},
                )
    else:
        # 未声明 labels：若成员都声明了同一组 choices，则沿用（便于 trace 展示）
        distinct = {tuple(sorted(choices)) for choices in member_labels.values()}
        if len(distinct) == 1 and member_labels:
            labels = next(iter(member_labels.values()))
        elif len(distinct) > 1:
            raise PackError(
                f"family {family_id!r}: members declare different label sets: "
                + ", ".join(
                    f"{persona}={list(choices)}" for persona, choices in sorted(member_labels.items())
                ),
                detail={"family": family_id, "field": "capability.labels"},
            )

    if not g0_sum > 0:
        raise PackError(
            f"family {family_id!r}: sum of member g0 must be positive, got {g0_sum!r}",
            detail={"family": family_id, "field": "members.g0"},
        )

    # ---- gate ------------------------------------------------------------
    gate_obj = payload.get("gate", {})
    if not isinstance(gate_obj, Mapping):
        raise PackError(
            f"family {family_id!r}: 'gate' must be an object",
            detail={"family": family_id, "field": "gate"},
        )
    max_delta = gate_obj.get("max_delta", 0.15)
    if isinstance(max_delta, bool) or not isinstance(max_delta, (int, float)) or not max_delta > 0:
        raise PackError(
            f"family {family_id!r}: gate.max_delta must be a positive number, got {max_delta!r}",
            detail={"family": family_id, "field": "gate.max_delta"},
        )
    cooldown = gate_obj.get("cooldown_steps", 0)
    if isinstance(cooldown, bool) or not isinstance(cooldown, int) or cooldown < 0:
        raise PackError(
            f"family {family_id!r}: gate.cooldown_steps must be a non-negative integer, "
            f"got {cooldown!r}",
            detail={"family": family_id, "field": "gate.cooldown_steps"},
        )
    learning = gate_obj.get("learning", False)
    if not isinstance(learning, bool):
        raise PackError(
            f"family {family_id!r}: gate.learning must be a boolean, got {learning!r}",
            detail={"family": family_id, "field": "gate.learning"},
        )

    return Family(
        id=family_id,
        capability={"kind": kind, "labels": list(labels)},
        members=tuple(members),
        gate={
            "max_delta": float(max_delta),
            "cooldown_steps": cooldown,
            "learning": learning,
        },
    )


def validate_families(
    payloads: Sequence[Mapping[str, Any]],
    agents: Any,
) -> tuple[Family, ...]:
    """校验一组 family；id 重复按契约拒绝。"""
    if isinstance(payloads, Mapping):  # 容忍单对象误用
        payloads = [payloads]
    families: list[Family] = []
    seen: dict[str, int] = {}
    for position, payload in enumerate(payloads):
        family = validate_family(payload, agents)
        if family.id in seen:
            raise PackError(
                f"duplicate family id {family.id!r} "
                f"(positions {seen[family.id]} and {position})",
                detail={"family": family.id},
            )
        seen[family.id] = position
        families.append(family)
    return tuple(families)
