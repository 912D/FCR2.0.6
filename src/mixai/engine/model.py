"""模型端口（组 1 能力的唯一入口）。

引擎侧只需要实现 ``ModelPort`` 协议；A 侧规则解释器只认 ``InferResult`` 的三态：

============  ==========================================================
``ok``        正常答案：``label`` + ``confidence``
``abstain``   答“不知道”：同样是正常结果，不能当错误处理
``unavailable`` 引擎/模型不在：规则解释器应把 ``infer`` 降级成 ``skip``，
              不能崩，也不能当成 abstain
============  ==========================================================

``StubModel`` 用于“B 未安装/未启动”：永远 ``unavailable``。
``MockModel`` 用于联调与单测：同一请求永远得到同一 ``label/confidence``，
并能通过 ``abstain_below`` 故意进入 ``abstain`` 态。
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any, Literal, Mapping, Protocol, Sequence, runtime_checkable

ModelStatus = Literal["ok", "abstain", "unavailable"]

#: 采样默认值（与 models/MODEL.lock 一致；temperature=0 便于回放）
DEFAULT_SAMPLING: Mapping[str, Any] = {
    "temperature": 0.0,
    "top_p": 1.0,
    "top_k": 1,
    "seed": 42,
    "max_tokens": 512,
}

#: 母体请求默认项：必须显式关思考，否则 reasoning_content 会吃光 max_tokens
DEFAULT_CHAT_OPTIONS: Mapping[str, Any] = {
    "chat_template_kwargs": {"enable_thinking": False},
    "response_format": {"type": "json_object"},
}

_DETAIL: Mapping[str, Any] = {}  # 共享只读空 detail


@dataclass(frozen=True)
class InferRequest:
    """一次判断题请求（classify / score / extract / rank / generate）。

    请求按 ``(model_id, subagent_id, session_id)`` 归属：母体（llama.cpp）一个
    进程可服务多个子体/会话，slot 分配与会话状态由 ``SessionManager`` 管理。
    """

    capability: str = "classify"
    persona: str = ""
    inputs: Mapping[str, Any] = field(default_factory=dict)
    params: Mapping[str, Any] = field(default_factory=dict)
    model_id: str = ""
    subagent_id: str = ""
    session_id: str = ""

    @classmethod
    def coerce(
        cls,
        value: InferRequest | Mapping[str, Any] | str | None = None,
        *,
        capability: str | None = None,
        persona: str | None = None,
        inputs: Mapping[str, Any] | None = None,
        params: Mapping[str, Any] | None = None,
        model_id: str | None = None,
        subagent_id: str | None = None,
        session_id: str | None = None,
    ) -> InferRequest:
        """把多种调用写法归一成 ``InferRequest``。

        - ``InferRequest`` → 原样（再用显式关键字覆盖）
        - ``{"text": "..."}`` → 当成 inputs
        - ``{"inputs": {...}, "capability": ...}`` → 当成完整请求
        - ``"..."`` → ``inputs={"text": "..."}``
        """
        if isinstance(value, InferRequest):
            base = value
        elif value is None:
            base = cls()
        elif isinstance(value, str):
            base = cls(inputs={"text": value})
        elif isinstance(value, Mapping):
            request_keys = {
                "capability",
                "persona",
                "inputs",
                "params",
                "model_id",
                "subagent_id",
                "session_id",
            }
            if request_keys.intersection(value):
                base = cls(
                    capability=str(value.get("capability") or "classify"),
                    persona=str(value.get("persona") or ""),
                    inputs=dict(value.get("inputs") or {}),
                    params=dict(value.get("params") or {}),
                    model_id=str(value.get("model_id") or ""),
                    subagent_id=str(value.get("subagent_id") or ""),
                    session_id=str(value.get("session_id") or ""),
                )
            else:
                base = cls(inputs=dict(value))
        else:
            raise TypeError(
                "infer request must be InferRequest / mapping / str / None, "
                f"got {type(value).__name__}"
            )

        return cls(
            capability=base.capability if capability is None else str(capability),
            persona=base.persona if persona is None else str(persona),
            inputs=dict(base.inputs if inputs is None else inputs),
            params=dict(base.params if params is None else params),
            model_id=base.model_id if model_id is None else str(model_id),
            subagent_id=base.subagent_id if subagent_id is None else str(subagent_id),
            session_id=base.session_id if session_id is None else str(session_id),
        )

    def key(self) -> tuple[str, str, str]:
        """请求归属键：母体/子体/会话。"""
        return (self.model_id, self.subagent_id, self.session_id)



@dataclass(frozen=True)
class InferResult:
    """三态结果；``to_dict()`` 就是 RPC 响应里的 ``result`` 形状。"""

    status: ModelStatus
    label: str | None = None
    confidence: float | None = None
    detail: Mapping[str, Any] = field(default_factory=dict)

    # ---- 构造 ------------------------------------------------------------
    @classmethod
    def make_ok(
        cls,
        label: str,
        confidence: float,
        detail: Mapping[str, Any] | None = None,
    ) -> InferResult:
        return cls("ok", label=label, confidence=float(confidence), detail=dict(detail or {}))

    @classmethod
    def make_abstain(
        cls,
        label: str | None = None,
        confidence: float | None = None,
        detail: Mapping[str, Any] | None = None,
    ) -> InferResult:
        return cls(
            "abstain",
            label=label,
            confidence=None if confidence is None else float(confidence),
            detail=dict(detail or {}),
        )

    @classmethod
    def make_unavailable(
        cls,
        detail: Mapping[str, Any] | None = None,
    ) -> InferResult:
        return cls("unavailable", detail=dict(detail or {}))

    # ---- 判定 ------------------------------------------------------------
    @property
    def is_ok(self) -> bool:
        return self.status == "ok"

    @property
    def is_abstain(self) -> bool:
        return self.status == "abstain"

    @property
    def is_unavailable(self) -> bool:
        return self.status == "unavailable"

    def to_dict(self) -> dict[str, Any]:
        """JSON 友好输出；``None`` 字段与空 ``detail`` 会被省略。"""
        payload: dict[str, Any] = {"status": self.status}
        if self.label is not None:
            payload["label"] = self.label
        if self.confidence is not None:
            payload["confidence"] = self.confidence
        if self.detail:
            payload["detail"] = dict(self.detail)
        return payload


@runtime_checkable
class ModelPort(Protocol):
    """引擎必须实现的唯一模型接口。"""

    def infer(
        self,
        request: InferRequest | Mapping[str, Any] | str | None = None,
        *,
        capability: str | None = None,
        persona: str | None = None,
        inputs: Mapping[str, Any] | None = None,
        params: Mapping[str, Any] | None = None,
        model_id: str | None = None,
        subagent_id: str | None = None,
        session_id: str | None = None,
    ) -> InferResult:
        ...

    def health(self) -> bool:
        ...


def _canonical_digest(request: InferRequest) -> bytes:
    payload = json.dumps(
        {
            "capability": request.capability,
            "persona": request.persona,
            "inputs": request.inputs,
            "params": request.params,
            "model_id": request.model_id,
            "subagent_id": request.subagent_id,
            "session_id": request.session_id,
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    ).encode("utf-8")
    return hashlib.sha256(payload).digest()


class StubModel:
    """引擎缺失时的占位实现：永远 ``unavailable``（不是 abstain）。"""

    def __init__(self, reason: str | None = None) -> None:
        self.reason = reason

    def infer(
        self,
        request: InferRequest | Mapping[str, Any] | str | None = None,
        *,
        capability: str | None = None,
        persona: str | None = None,
        inputs: Mapping[str, Any] | None = None,
        params: Mapping[str, Any] | None = None,
        model_id: str | None = None,
        subagent_id: str | None = None,
        session_id: str | None = None,
    ) -> InferResult:
        # 解析一次请求，顺便校验调用方参数（结果本身与输入无关）
        InferRequest.coerce(
            request,
            capability=capability,
            persona=persona,
            inputs=inputs,
            params=params,
            model_id=model_id,
            subagent_id=subagent_id,
            session_id=session_id,
        )
        detail: Mapping[str, Any] = {"reason": self.reason} if self.reason else _DETAIL
        return InferResult.make_unavailable(detail)

    def health(self) -> bool:
        return False


class MockModel:
    """可预测的假模型：同输入 → 同 ``label`` + 同 ``confidence``。

    适合 A 侧规则联调与单测；不加载权重、不联网。
    """

    def __init__(
        self,
        labels: Sequence[str] = ("negative", "positive"),
        *,
        label: str | None = None,
        confidence: float | None = None,
        abstain_below: float = 0.0,
        model: str = "mock",
    ) -> None:
        labels = tuple(str(item) for item in labels)
        if not labels:
            raise ValueError("labels must not be empty")
        if label is not None and not isinstance(label, str):
            raise ValueError("label must be a string")
        if confidence is not None and not 0.0 <= float(confidence) <= 1.0:
            raise ValueError("confidence must be within [0, 1]")
        if not 0.0 <= float(abstain_below) <= 1.0:
            raise ValueError("abstain_below must be within [0, 1]")
        self.labels = labels
        self.fixed_label = label
        self.fixed_confidence = None if confidence is None else float(confidence)
        self.abstain_below = float(abstain_below)
        self.model = model

    # MockModel 是"已经就绪"的模型：server 用 running 判断权重是否在内存里，
    # StubModel 没有这个属性（故意），这样两者在握手里分别报 ok / unavailable。
    running = True

    def infer(
        self,
        request: InferRequest | Mapping[str, Any] | str | None = None,
        *,
        capability: str | None = None,
        persona: str | None = None,
        inputs: Mapping[str, Any] | None = None,
        params: Mapping[str, Any] | None = None,
        model_id: str | None = None,
        subagent_id: str | None = None,
        session_id: str | None = None,
    ) -> InferResult:
        req = InferRequest.coerce(
            request,
            capability=capability,
            persona=persona,
            inputs=inputs,
            params=params,
            model_id=model_id,
            subagent_id=subagent_id,
            session_id=session_id,
        )
        digest = _canonical_digest(req)
        label = (
            self.fixed_label
            if self.fixed_label is not None
            else self.labels[digest[0] % len(self.labels)]
        )
        if self.fixed_confidence is not None:
            confidence = self.fixed_confidence
        else:
            confidence = round(0.5 + 0.4999 * (digest[1] / 255.0), 4)

        if confidence < self.abstain_below:
            return InferResult.make_abstain(label, confidence)
        return InferResult.make_ok(label, confidence)

    def health(self) -> bool:
        return True
