"""门控族（M6-B）—— 把"动态加权"从占位变成真值。

一个 *family*（``contracts.Family``）是同一能力下的若干子体::

    {"id": "risk",
     "capability": {"kind": "classify", "labels": ["low", "high"]},
     "members": [{"persona": "demo_judge", "g0": 0.6},
                 {"persona": "demo_judge2", "g0": 0.4}],
     "gate": {"max_delta": 0.15, "cooldown_steps": 5, "learning": false}}

语义（docs/M6-施工标准.md §一 M6-B）：

* 权重 ``g = softmax(g0 + Δg)``，始终归一（负数 g0 也照样归一）。
* ``classify``：``label`` 取"权重和最大"的标签，``confidence`` 取加权和
  ``Σ g_i c_i``；``score``：输出取 ``Σ g_i s_i``。
* 其它 kind（``extract`` / ``rank`` / ``generate``）一律"取 g 最大者的输出"，
  并在 trace 里标 ``mode="pick"``。
* ``learning:true`` 时用在线 bandit 更新 Δg：``|Δg| ≤ max_delta``，
  冷却期（``cooldown_steps`` 步）内不更新；默认不学，保证可回放。
* 状态落 ``data/packs/<name>.gate.json``，删掉即回到 g0。

本模块只依赖标准库与 ``contracts``，不 import ``mixai.pack`` / ``mixai.rules``，
方便单测，也避免 engine ↔ pack 的 import 环。
"""
from __future__ import annotations

import json
import math
import os
import tempfile
from pathlib import Path
from typing import Any, Mapping

from ..contracts import Family

__all__ = ["Gate", "GateError", "softmax", "WEIGHTED_KINDS", "DEFAULT_MAX_DELTA"]

#: 需要"加权"的 kind；其余 kind 一律 pick。
WEIGHTED_KINDS: frozenset[str] = frozenset({"classify", "score"})

#: 未在 family.gate 里声明 max_delta 时的默认值（与 contracts.SubAgent.guard 一致）。
DEFAULT_MAX_DELTA = 0.15


class GateError(ValueError):
    """门控配置/调用错误：未知族或成员、g0 全空、状态文件损坏等。"""


def softmax(scores: Mapping[str, float]) -> dict[str, float]:
    """数值稳定的 softmax；空输入返回空字典，结果之和恒为 1。"""
    if not scores:
        return {}
    values: dict[str, float] = {}
    for key, value in scores.items():
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise GateError(f"softmax 的权重必须是数值，{key!r} 得到 {value!r}")
        values[str(key)] = float(value)
    peak = max(values.values())
    exps = {key: math.exp(value - peak) for key, value in values.items()}
    total = sum(exps.values())
    if not total > 0:  # exp() ≥ 0；只有全 -inf 之类才会到 0
        raise GateError(f"softmax 分母为 0（输入 {values!r}）")
    return {key: value / total for key, value in exps.items()}


class Gate:
    """一个 family 的门控状态：g0、Δg、学习开关与持久化。

    ``delta`` 是``{persona: Δg}``；缺失的成员按 0.0 处理，所以"删掉状态文件"
    精确等价于回到 g0。
    """

    def __init__(
        self,
        family: Family,
        state_path: str | Path | None = None,
        *,
        delta: Mapping[str, float] | None = None,
        last_step: int = -1,
        load: bool = False,
    ) -> None:
        self.family = family
        self.state_path: Path | None = Path(state_path) if state_path is not None else None
        self.delta: dict[str, float] = {}
        self.last_step: int = int(last_step)
        if delta:
            self.delta = {str(k): float(v) for k, v in delta.items()}
        if load and self.state_path is not None:
            self.load_state(self.state_path)

    # ---- 只读视图 ------------------------------------------------------
    @property
    def family_id(self) -> str:
        return str(self.family.id)

    @property
    def kind(self) -> str:
        capability = self.family.capability or {}
        return str(capability.get("kind", "classify"))

    @property
    def labels(self) -> tuple[str, ...]:
        capability = self.family.capability or {}
        raw = capability.get("labels") or ()
        return tuple(str(item) for item in raw)

    @property
    def members(self) -> tuple[str, ...]:
        return tuple(str(m.get("persona")) for m in self.family.members)

    @property
    def gate_config(self) -> Mapping[str, Any]:
        return self.family.gate or {}

    @property
    def learning(self) -> bool:
        """默认 false：可回放优先（标准 §一 M6-B）。"""
        return bool(self.gate_config.get("learning", False))

    @property
    def max_delta(self) -> float:
        try:
            value = float(self.gate_config.get("max_delta", DEFAULT_MAX_DELTA))
        except (TypeError, ValueError):
            raise GateError(f"family {self.family_id!r} 的 max_delta 不是数值") from None
        return value

    @property
    def cooldown_steps(self) -> int:
        value = self.gate_config.get("cooldown_steps", 0)
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise GateError(f"family {self.family_id!r} 的 cooldown_steps 必须是非负整数")
        return value

    # ---- 权重 ----------------------------------------------------------
    def g0(self) -> dict[str, float]:
        """成员初值；未写 ``g0`` 的成员按 0.0。"""
        out: dict[str, float] = {}
        for item in self.family.members:
            persona = str(item.get("persona"))
            value = item.get("g0", 0.0)
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise GateError(
                    f"family {self.family_id!r} 成员 {persona!r} 的 g0 不是数值：{value!r}"
                )
            out[persona] = float(value)
        if not out:
            raise GateError(f"family {self.family_id!r} 没有成员，无法计算权重")
        return out

    def softmax_weights(
        self,
        g0: Mapping[str, float] | None = None,
        delta: Mapping[str, float] | None = None,
    ) -> dict[str, float]:
        """``softmax(g0 + Δg)``；两个参数缺省时用本族的 g0 / 已加载的 Δg。"""
        base = dict(self.g0() if g0 is None else g0)
        shift = dict(self.delta if delta is None else delta)
        scores = {persona: float(value) + float(shift.get(persona, 0.0))
                  for persona, value in base.items()}
        return softmax(scores)

    def weights(self) -> dict[str, float]:
        return self.softmax_weights()

    # ---- 选择 ----------------------------------------------------------
    def choose(
        self,
        outputs: Mapping[str, Mapping[str, Any] | None],
        weights: Mapping[str, float],
    ) -> dict[str, Any]:
        """按权重合并成员输出。

        ``outputs`` 是 ``{persona: {"label": ..., "confidence": ..., "value": ...}}``；
        ``weights`` 必须只含本族成员（未知成员 → :class:`GateError`）。

        返回::

            {"mode": "weighted"|"pick", "chosen": persona, "output": 该成员输出,
             "weights": {persona: 归一化后的 g},
             "label": 加权标签（weighted）, "value": 加权数值（score）,
             "confidence": 加权置信度（weighted）}
        """
        if not isinstance(weights, Mapping) or not weights:
            raise GateError(f"family {self.family_id!r} 的权重为空")
        unknown = [str(key) for key in weights if str(key) not in self.members]
        if unknown:
            raise GateError(
                f"family {self.family_id!r} 没有成员 {sorted(unknown)}；"
                f"已知成员 {list(self.members)}"
            )

        order = {persona: index for index, persona in enumerate(self.members)}
        usable: dict[str, float] = {}
        for persona, weight in weights.items():
            persona = str(persona)
            value = float(weight)
            if value <= 0:
                continue
            if persona not in outputs:
                continue
            usable[persona] = value
        if not usable:
            raise GateError(
                f"family {self.family_id!r} 没有可用输出（成员 {list(weights)} 全部缺失或权重为 0）"
            )

        total = sum(usable.values())
        merged = {persona: value / total for persona, value in usable.items()}
        chosen = max(merged, key=lambda persona: (merged[persona], -order[persona]))
        chosen_output = outputs[chosen]

        if self.kind not in WEIGHTED_KINDS:
            return {
                "mode": "pick",
                "chosen": chosen,
                "output": chosen_output,
                "weights": merged,
            }

        scores: dict[str, float] = {}
        confidence = 0.0
        for persona, weight in merged.items():
            item = outputs.get(persona) or {}
            if not isinstance(item, Mapping):
                continue
            conf = item.get("confidence")
            if isinstance(conf, bool) or not isinstance(conf, (int, float)):
                conf = 1.0
            confidence += weight * float(conf)
            value = item.get("value")
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                value = item.get("score")
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                value = None
            if value is not None:
                scores[persona] = float(value)

        result: dict[str, Any] = {
            "mode": "weighted",
            "chosen": chosen,
            "output": chosen_output,
            "weights": merged,
            "confidence": max(0.0, min(1.0, confidence)),
        }
        if self.kind == "score":
            if scores:
                result["value"] = sum(merged[p] * s for p, s in scores.items()) / sum(
                    merged[p] for p in scores
                )
            else:
                result["value"] = None
            result["label"] = None
            return result

        # classify：label 取"权重和最大者"
        totals: dict[str, float] = {}
        for persona, weight in merged.items():
            item = outputs.get(persona) or {}
            label = item.get("label") if isinstance(item, Mapping) else None
            if isinstance(label, str) and label:
                totals[label] = totals.get(label, 0.0) + weight
        if totals:
            result["label"] = max(totals, key=lambda label: totals[label])
        else:
            result["label"] = None
        return result

    # ---- 学习（online bandit） -----------------------------------------
    def update(
        self,
        delta: Mapping[str, float] | None,
        member: str,
        reward: float,
        max_delta: float | None = None,
        cooldown_steps: int | None = None,
        step: int | None = None,
    ) -> dict[str, float]:
        """一次 bandit 增量更新，返回新的 Δg（不修改入参）。

        * 奖励按 ``2r-1`` 映射到 [-1, 1]；单步增量 = ``max_delta × (2r-1)``；
        * 更新后逐成员剪裁到 ``|Δg| ≤ max_delta``；
        * 冷却期内（距上次更新不足 ``cooldown_steps`` 步）原样返回，不推进 ``last_step``。
        """
        current = {str(k): float(v) for k, v in dict(delta or {}).items()}
        if member not in self.members:
            raise GateError(
                f"family {self.family_id!r} 没有成员 {member!r}；已知成员 {list(self.members)}"
            )
        if isinstance(reward, bool) or not isinstance(reward, (int, float)):
            raise GateError(f"reward 必须是数值，得到 {reward!r}")
        limit = self.max_delta if max_delta is None else float(max_delta)
        if not limit > 0:
            raise GateError(f"max_delta 必须为正数，得到 {limit!r}")

        cooldown = self.cooldown_steps if cooldown_steps is None else int(cooldown_steps)
        now = self.last_step + 1 if step is None else int(step)
        if cooldown > 0 and self.last_step >= 0 and now - self.last_step < cooldown:
            # 冷却期内：Δg 不变，也不推进 last_step
            return dict(current)

        bumped = current.get(member, 0.0) + limit * (2.0 * float(reward) - 1.0)
        current[member] = max(-limit, min(limit, bumped))
        for persona in list(current):
            if persona in self.members:
                current[persona] = max(-limit, min(limit, current[persona]))
        self.delta = dict(current)
        self.last_step = now
        return current

    # ---- 持久化 --------------------------------------------------------
    def _read_payload(self, target: Path) -> Mapping[str, Any]:
        try:
            payload = json.loads(target.read_text(encoding="utf-8-sig"))
        except (OSError, json.JSONDecodeError) as exc:
            raise GateError(f"门控状态文件无法读取：{target}（{exc}）") from exc
        if not isinstance(payload, Mapping):
            raise GateError(f"门控状态文件必须是 JSON 对象：{target}")
        return payload

    def _entry(self, payload: Mapping[str, Any]) -> Mapping[str, Any]:
        """单族文件直接读；多族文件（``{"families": {...}}``）按 id 取自己那段。"""
        families = payload.get("families")
        if isinstance(families, Mapping):
            entry = families.get(self.family_id)
            return entry if isinstance(entry, Mapping) else {}
        owner = payload.get("family")
        if owner not in (None, self.family_id):
            return {}  # 别的族的旧单族文件，不能当成自己的状态
        return payload

    def load_state(self, path: str | Path | None = None) -> dict[str, float]:
        """读 ``{"delta": {...}, "step": n}``；文件不存在 → 清空 Δg（回到 g0）。

        同一个 pack 有多个族时，状态文件可以写成
        ``{"families": {"<family>": {"delta": ..., "step": ...}}}``（Runner 走这条路），
        本方法会自动取自己那一段。
        """
        target = Path(path) if path is not None else self.state_path
        if target is None:
            raise GateError("load_state 需要显式 path（Gate 没有 state_path）")
        if not target.is_file():
            self.delta = {}
            self.last_step = -1
            return {}
        payload = self._read_payload(target)
        entry = self._entry(payload)
        raw = entry.get("delta", {})
        if not isinstance(raw, Mapping):
            raise GateError(f"门控状态 delta 必须是对象：{target}")
        delta: dict[str, float] = {}
        for persona, value in raw.items():
            if str(persona) not in self.members:
                continue  # 成员被删掉后，旧 Δg 直接忽略（不报错，便于回退）
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise GateError(f"门控状态 delta[{persona!r}] 不是数值：{value!r}")
            delta[str(persona)] = float(value)
        self.delta = delta
        step = entry.get("step", -1)
        self.last_step = int(step) if isinstance(step, int) and not isinstance(step, bool) else -1
        return dict(delta)

    def save_state(
        self,
        path: str | Path | None = None,
        delta: Mapping[str, float] | None = None,
    ) -> Path:
        """原子写 ``{"family", "delta", "step"}``；已有别的族的单族文件时自动升级成多族格式。"""
        target = Path(path) if path is not None else self.state_path
        if target is None:
            raise GateError("save_state 需要显式 path（Gate 没有 state_path）")
        entry = {
            "delta": {str(k): float(v) for k, v in dict(delta or self.delta).items()},
            "step": int(self.last_step),
        }
        payload: dict[str, Any]
        existing: Mapping[str, Any] = {}
        if target.is_file():
            existing = self._read_payload(target)
        families = existing.get("families")
        if isinstance(families, Mapping):
            merged = {str(k): dict(v) for k, v in families.items() if isinstance(v, Mapping)}
            merged[self.family_id] = entry
            payload = {"families": merged}
        elif isinstance(existing.get("family"), str) and existing.get("family") != self.family_id:
            # 旧格式是"一文件一族"：把旧族搬进 families，再写上自己
            old_id = str(existing["family"])
            merged = {
                old_id: {
                    "delta": dict(existing.get("delta") or {}),
                    "step": existing.get("step", -1),
                },
                self.family_id: entry,
            }
            payload = {"families": merged}
        else:
            payload = {"family": self.family_id, **entry}
        target.parent.mkdir(parents=True, exist_ok=True)
        handle, tmp_name = tempfile.mkstemp(
            prefix=target.name + ".", suffix=".tmp", dir=str(target.parent)
        )
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as stream:
                json.dump(payload, stream, ensure_ascii=False, indent=2, sort_keys=True)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(tmp_name, target)
        except BaseException:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
        return target

    # ---- 杂项 ----------------------------------------------------------
    def __repr__(self) -> str:  # pragma: no cover - 调试用
        return (
            f"Gate(family={self.family_id!r}, kind={self.kind!r}, "
            f"delta={self.delta!r}, last_step={self.last_step})"
        )
