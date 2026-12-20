"""角色层：把"一次判断"装配成一条流水线。

分层不变：**内容层**给子体/词表，**角色层**（本模块）给"用哪个库、哪个提供者、什么阈值"，
**引擎层**只回答"这个人能不能算"，**接口层**负责 HTTP 与 jsonl。

不变量：
- 不碰规则引擎、不碰数据库——这里只做"自然语言 → 标签/字段"的翻译。
- 路由只在这里出现；``engine.manager`` 不知道 stage，只认 provider id。
- 每条结果带 ``mode`` / ``tier_used`` / ``steps``，事后可回放"为什么是这个答案"。
"""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any, Mapping

MODES_FILE = "modes.json"
DEFAULT_ESCALATE = 0.7

LOG = logging.getLogger("mixai.pipeline")


def load_modes(pack_root: Path | str | None) -> dict[str, Any]:
    """读 ``packs/<pack>/modes.json``；没有就返回空字典（= 2.1.x 行为）。"""
    if pack_root is None:
        return {}
    path = Path(pack_root) / MODES_FILE
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def mode_table(modes: Mapping[str, Any]) -> dict[str, Any]:
    table = modes.get("modes")
    return dict(table) if isinstance(table, Mapping) else {}


class Pipeline:
    """一条记录一条流水线；无状态，可复用于 HTTP 与批量。"""

    def __init__(self, state: Any) -> None:
        self.state = state

    # ------------------------------------------------------------ 配置
    @property
    def modes(self) -> dict[str, Any]:
        pack = getattr(getattr(self.state, "runner", None), "pack", None)
        return load_modes(getattr(pack, "root", None))

    def default_mode(self) -> str:
        return str(self.modes.get("default") or "")

    def public(self) -> dict[str, Any]:
        modes = self.modes
        return {
            "ok": True,
            "default": self.default_mode(),
            "providers": dict(modes.get("providers") or {}),
            "modes": mode_table(modes),
        }

    # ------------------------------------------------------------ 执行
    def run(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        mode_name = str(payload.get("mode") or self.default_mode() or "").strip()
        spec = mode_table(self.modes).get(mode_name) if mode_name else None
        if not isinstance(spec, Mapping):
            return self._plain(payload, mode_name)
        inputs = dict(payload.get("inputs") or {})
        steps: list[dict[str, Any]] = []
        result: dict[str, Any] | None = None
        for step in spec.get("steps") or []:
            if not isinstance(step, Mapping):
                continue
            result, record = self._step(payload, step, inputs)
            steps.append(record)
            if result.get("status") == "unavailable":
                break
        escalate = spec.get("escalate")
        if isinstance(escalate, Mapping) and result is not None and result.get("status") != "unavailable":
            if self._should_escalate(result, escalate):
                result, record = self._step(payload, escalate, inputs)
                record["escalated"] = True
                steps.append(record)
        if result is None:
            return {"status": "unavailable", "detail": {"reason": "mode has no steps", "mode": mode_name}}
        out = dict(result)
        detail = dict(out.get("detail") or {})
        detail.update(
            {
                "mode": mode_name,
                "tier_used": steps[-1].get("stage") if steps else "",
                "steps": steps,
            }
        )
        out["detail"] = detail
        return out

    def _should_escalate(self, result: Mapping[str, Any], escalate: Mapping[str, Any]) -> bool:
        """升级判据：弃权 / 份额低于阈值 / 命中"错了代价高"的标签。"""
        if str(result.get("status")) != "ok":
            return True
        confidence = result.get("confidence")
        when = escalate.get("when_below", DEFAULT_ESCALATE)
        try:
            when = float(when)
        except (TypeError, ValueError):
            when = DEFAULT_ESCALATE
        if isinstance(confidence, (int, float)) and float(confidence) < when:
            return True
        always = escalate.get("always_labels") or []
        return bool(always) and result.get("label") in set(always)

    def _binding_mismatch(self, agent_id: str, provider: str | None) -> dict[str, Any] | None:
        """``bound_to.base`` 与提供者实际模型是否对不上；对不上返回说明，否则 None。

        只比对 base（子体声明绑的模型名 vs 提供者 ``model_info()`` 的 id 或模型文件名主干）。
        对照是**只声明**：默认只警告；``modes.json`` 的 ``strict_binding: true`` 或环境变量
        ``MIXAI_STRICT_BINDING=1`` 时，错配直接 abstain（reason 以 provider_mismatch 开头）。
        """
        if not agent_id:
            return None
        try:
            pack = getattr(getattr(self.state, "runner", None), "pack", None)
            agent = pack.agent(agent_id) if pack is not None else None
            bound = dict(getattr(agent, "bound_to", {}) or {}) if agent is not None else {}
            base = str(bound.get("base") or "").strip().lower()
            if not base:
                return None
            providers = getattr(self.state, "providers", None)
            if providers is None:
                return None
            target = providers.provider(provider) if provider else providers.current()
            info = dict(target.model_info()) if target is not None else {}
            pid = str(info.get("id") or "").strip().lower()
            stem = Path(str(info.get("path") or "")).stem.lower()
            if base == pid or base == stem:
                return None
            return {
                "bound_to": base,
                "provider": provider or getattr(providers, "current_id", ""),
                "model": info.get("id") or "",
                "path": info.get("path") or "",
            }
        except Exception:  # noqa: BLE001 - 检查失败不阻断推理
            return None

    def _step(
        self,
        payload: Mapping[str, Any],
        step: Mapping[str, Any],
        inputs: Mapping[str, Any],
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        agent_id = str(step.get("agent") or payload.get("persona") or "")
        capability = str(step.get("capability") or payload.get("capability") or "classify")
        provider = str(step.get("provider") or "") or None
        mismatch = self._binding_mismatch(agent_id, provider)
        if mismatch:
            strict = bool(self.modes.get("strict_binding")) or os.environ.get(
                "MIXAI_STRICT_BINDING", ""
            ).strip().lower() in {"1", "true", "yes", "on"}
            message = (
                f"provider_mismatch: 子体 {agent_id} 绑定 {mismatch['bound_to']}，"
                f"当前提供者 {mismatch['provider']} 的模型是 {mismatch['model'] or mismatch['path']}"
            )
            if strict:
                started = _now()
                data = {
                    "status": "abstain",
                    "detail": {
                        "reason": message,
                        "confidence_source": "none",
                        "binding_enforced": True,
                    },
                }
                record = {
                    "stage": str(step.get("stage") or ""),
                    "provider": provider or getattr(self.state.providers, "current_id", ""),
                    "agent": agent_id,
                    "status": "abstain",
                    "label": None,
                    "confidence": None,
                    "ms": round((_now() - started) * 1000.0, 1),
                }
                return data, record
            LOG.warning(message)
        persona, params = self.state._expand_agent(agent_id, dict(payload.get("params") or {}))
        started = _now()
        result = self.state.providers.infer(
            capability=capability,
            inputs=inputs,
            persona=persona,
            params=params,
            subagent_id=agent_id,
            provider=provider,
        )
        data = result.to_dict()
        record = {
            "stage": str(step.get("stage") or ""),
            "provider": provider or getattr(self.state.providers, "current_id", ""),
            "agent": agent_id,
            "status": data.get("status"),
            "label": data.get("label"),
            "confidence": data.get("confidence"),
            "ms": round((_now() - started) * 1000.0, 1),
        }
        return data, record

    def _plain(self, payload: Mapping[str, Any], mode_name: str) -> dict[str, Any]:
        """没有 modes.json / 档位不存在：退回 2.1.x 的单步行为。"""
        persona, params = self.state._expand_agent(
            str(payload.get("persona") or ""), dict(payload.get("params") or {})
        )
        result = self.state.providers.infer(
            capability=str(payload.get("capability") or "classify"),
            inputs=dict(payload.get("inputs") or {}),
            persona=persona,
            params=params,
            subagent_id=str(payload.get("subagent_id") or ""),
        )
        data = result.to_dict()
        detail = dict(data.get("detail") or {})
        detail["mode"] = mode_name or "default"
        data["detail"] = detail
        return data


def _now() -> float:
    import time

    return time.perf_counter()
