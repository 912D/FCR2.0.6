"""dlc.json（v1.0）的解析、字段校验与版本要求比对。

边界（任务书 §3.5）：DLC 是纯数据。本模块
  * 不 import 项目内其它模块（尤其不碰 engine.llama），可以单独跑；
  * 不加载模型、不算 sha256（925MB 的文件不该在扫描时被读一遍）；
  * 只做「读文本 → 校验 → 得到 DlcSpec」。
"""
from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any, Mapping, NoReturn

DLC_VERSION = "1.0"

#: 清单里唯一允许的五个能力，顺序即默认顺序，也是输出顺序。
CAPABILITIES: tuple[str, ...] = ("classify", "extract", "score", "rank", "generate")

#: 提供者类型白名单。
KINDS: tuple[str, ...] = ("llama_cpp", "openai_http")

_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]*$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")

#: requires 里允许出现的键。
_REQUIREMENT_KEYS: tuple[str, ...] = ("core", "contract")


class DlcSpecError(Exception):
    """DLC 清单不合格。

    code 给程序分支，message 是可直接展示给用户的中文说明。
    """

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message

    def __str__(self) -> str:  # 让 str(exc) / traceback 只出现中文说明
        return self.message


@dataclass(frozen=True)
class DlcSpec:
    """一份通过校验的 DLC 清单。frozen：装载后不允许壳层就地改字段。"""

    id: str
    name: str
    description: str
    kind: str
    root: Path
    source: Path
    model: Path | None
    base_url: str | None
    api_key: str | None
    context: int
    sessions: int
    threads: int
    gpu_layers: int
    max_tokens: int
    timeout_s: float
    max_input_chars: int
    capabilities: tuple[str, ...]
    prompts: Mapping[str, str]
    requires: Mapping[str, str]
    sha256: str | None
    #: 可选的结构化输出约束（约束解码），两者可同时给；都不给时用自动推导的标签 Schema。
    grammar: str | None = None
    json_schema: Mapping[str, Any] | None = None
    #: 可选：模型的下载地址。给 pull 脚本用，装载时不联网。
    model_url: str | None = None

    def __post_init__(self) -> None:
        # 允许调用方用 str/list/dict 构造，这里统一成路径/元组/只读映射。
        object.__setattr__(self, "root", Path(self.root))
        object.__setattr__(self, "source", Path(self.source))
        if self.model is not None:
            object.__setattr__(self, "model", Path(self.model))
        object.__setattr__(self, "capabilities", tuple(self.capabilities))
        object.__setattr__(self, "prompts", MappingProxyType(dict(self.prompts or {})))
        object.__setattr__(self, "requires", MappingProxyType(dict(self.requires or {})))
        if self.json_schema is not None:
            object.__setattr__(self, "json_schema", MappingProxyType(dict(self.json_schema)))

    def __hash__(self) -> int:
        # prompts/requires 是 MappingProxyType，不可哈希；用稳定字段组合。
        return hash((self.id, str(self.source), self.kind))

    def to_dict(self) -> dict:
        """给 /api/providers 用的展示字段（只含契约要求的键）。"""
        return {
            "id": self.id,
            "name": self.name,
            "kind": self.kind,
            "builtin": False,
            "model": str(self.model) if self.model is not None else None,
            "base_url": self.base_url,
            "description": self.description,
            "capabilities": list(self.capabilities),
        }


def load_spec(
    path: Path | str,
    *,
    root: Path | str,
    core_version: str,
    contract_version: str,
) -> DlcSpec:
    """读取并校验一份 DLC。

    path 可以是 ``dlc/<id>`` 目录，也可以直接是 ``dlc.json``；
    root 是支撑包体根，用于解析 model 相对路径并做越界判断。
    字段不合格抛 DlcSpecError；requires 不满足抛 code=INCOMPATIBLE。
    """
    spec = _read_spec(path, root=root)
    problems = validate_requirements(spec, core_version, contract_version)
    if problems:
        raise DlcSpecError("INCOMPATIBLE", _compat_message(problems))
    return spec


def validate_requirements(
    spec: DlcSpec,
    core_version: str,
    contract_version: str,
) -> list[str]:
    """返回 requires 里不满足的项（中文）；空列表表示全部满足。

    只支持 ``>=x.y.z``（也接受裸 ``x.y.z``，等价于 >=）；解析不了一律算不满足。
    """
    problems: list[str] = []
    current = {"core": core_version, "contract": contract_version}

    for key in spec.requires:
        if key not in _REQUIREMENT_KEYS:
            problems.append(
                f"requires 的键 “{key}” 不受支持，只允许 " + " / ".join(_REQUIREMENT_KEYS)
            )

    for key in _REQUIREMENT_KEYS:
        if key not in spec.requires:
            continue
        required_text = spec.requires[key]
        required = _parse_version(required_text)
        if required is None:
            problems.append(
                f"requires.{key} 的值 “{required_text}” 无法解析（只支持 >=x.y.z）"
            )
            continue
        current_text = str(current.get(key) or "")
        current_ver = _parse_version(current_text)
        if current_ver is None:
            problems.append(
                f"当前 {key} 版本 “{current_text}” 无法解析，无法比对 requires.{key} “{required_text}”"
            )
            continue
        if not _ge(current_ver, required):
            problems.append(
                f"需要 {key} >= {_fmt_version(required)}，当前 {_fmt_version(current_ver)}"
            )
    return problems


# ------------------------------------------------------------------ 内部实现


def _fail(code: str, message: str) -> NoReturn:
    raise DlcSpecError(code, message)


def _compat_message(problems: list[str]) -> str:
    return "DLC 与当前版本不兼容：" + "；".join(problems)


def _parse_version(text: str) -> tuple[int, ...] | None:
    """把 “>=2.1.0” / “2.1.0” 解析成 (2,1,0)；解析失败返回 None。"""
    if not isinstance(text, str):
        return None
    core = text.strip()
    if core.startswith(">="):
        core = core[2:].strip()
    if not core or any(ch not in "0123456789." for ch in core):
        return None
    parts = core.split(".")
    if any(not part for part in parts):
        return None
    try:
        return tuple(int(part) for part in parts)
    except ValueError:  # 理论上被字符白名单挡住，兜底
        return None


def _ge(current: tuple[int, ...], required: tuple[int, ...]) -> bool:
    """按段比较并右侧补 0：2.1 == 2.1.0。"""
    width = max(len(current), len(required))
    return current + (0,) * (width - len(current)) >= required + (0,) * (width - len(required))


def _fmt_version(version: tuple[int, ...]) -> str:
    return ".".join(str(part) for part in version)


def _manifest_path(path: Path | str) -> Path:
    candidate = Path(path)
    if candidate.is_dir():
        candidate = candidate / "dlc.json"
    if not candidate.is_file():
        _fail("BAD_FIELD", f"找不到 DLC 清单文件：{candidate}")
    return candidate.resolve()


def _read_json(manifest: Path) -> Any:
    try:
        text = manifest.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError as exc:
        _fail("BAD_JSON", f"dlc.json 必须是 UTF-8 文本，当前无法解码：{exc}")
    except OSError as exc:
        _fail("BAD_FIELD", f"无法读取 DLC 清单 {manifest}：{exc}")
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        _fail(
            "BAD_JSON",
            f"dlc.json 不是合法 JSON（第 {exc.lineno} 行第 {exc.colno} 列：{exc.msg}）",
        )


def _is_within(child: Path, parent: Path) -> bool:
    try:
        child.relative_to(parent)
    except ValueError:
        return False
    return True


def _opt_str(obj: Mapping[str, Any], key: str, *, where: str = "dlc.json") -> str | None:
    """取可选字符串字段；缺失/null 返回 None，类型不对抛 BAD_FIELD。"""
    if key not in obj or obj[key] is None:
        return None
    value = obj[key]
    if not isinstance(value, str):
        _fail("BAD_FIELD", f"{where} 的 {key} 必须是字符串（当前 {type(value).__name__}）")
    value = value.strip()
    return value or None


def _int_field(
    obj: Mapping[str, Any],
    key: str,
    *,
    default: int,
    minimum: int,
    where: str = "dlc.json",
) -> int:
    if key not in obj or obj[key] is None:
        return default
    value = obj[key]
    if isinstance(value, bool) or not isinstance(value, int):
        _fail("BAD_FIELD", f"{where} 的 {key} 必须是整数（当前 {value!r}）")
    if value < minimum:
        _fail("BAD_FIELD", f"{where} 的 {key} 必须 >= {minimum}（当前 {value}）")
    return value


def _positive_float(
    obj: Mapping[str, Any],
    key: str,
    *,
    default: float,
    where: str = "dlc.json",
) -> float:
    if key not in obj or obj[key] is None:
        return default
    value = obj[key]
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        _fail("BAD_FIELD", f"{where} 的 {key} 必须是数字（当前 {value!r}）")
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        _fail("BAD_FIELD", f"{where} 的 {key} 必须是大于 0 的有限数字（当前 {value!r}）")
    return number


def _limits(obj: Mapping[str, Any]) -> tuple[int, float, int]:
    raw = obj.get("limits")
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        _fail("BAD_FIELD", f"dlc.json 的 limits 必须是对象（当前 {type(raw).__name__}）")
    max_tokens = _int_field(raw, "max_tokens", default=1024, minimum=1, where="limits")
    timeout_s = _positive_float(raw, "timeout_s", default=180.0, where="limits")
    max_input_chars = _int_field(
        raw, "max_input_chars", default=20000, minimum=1, where="limits"
    )
    return max_tokens, timeout_s, max_input_chars


def _capabilities(obj: Mapping[str, Any]) -> tuple[str, ...]:
    if "capabilities" not in obj or obj["capabilities"] is None:
        return CAPABILITIES
    raw = obj["capabilities"]
    if not isinstance(raw, (list, tuple)):
        _fail(
            "BAD_FIELD",
            f"dlc.json 的 capabilities 必须是字符串数组（当前 {type(raw).__name__}）",
        )
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, str) or not item.strip():
            _fail("BAD_FIELD", f"capabilities 里含非法项 {item!r}，只允许：{'/'.join(CAPABILITIES)}")
        name = item.strip()
        if name not in CAPABILITIES:
            _fail(
                "BAD_FIELD",
                f"capabilities 含非法能力 “{item}”，只允许：{'/'.join(CAPABILITIES)}",
            )
        seen.add(name)
    return tuple(name for name in CAPABILITIES if name in seen)


def _prompts(obj: Mapping[str, Any]) -> Mapping[str, str]:
    raw = obj.get("prompts")
    if raw is None:
        return MappingProxyType({})
    if not isinstance(raw, dict):
        _fail("BAD_FIELD", f"dlc.json 的 prompts 必须是对象（能力名 → 提示词文本）")
    out: dict[str, str] = {}
    for key, value in raw.items():
        name = str(key).strip()
        if name not in CAPABILITIES:
            _fail(
                "BAD_FIELD",
                f"prompts 的键 “{key}” 不是能力名，只允许：{'/'.join(CAPABILITIES)}",
            )
        if not isinstance(value, str) or not value.strip():
            _fail("BAD_FIELD", f"prompts.{name} 必须是非空字符串（提示词文本）")
        out[name] = value
    return MappingProxyType(out)


def _requires(obj: Mapping[str, Any]) -> Mapping[str, str]:
    raw = obj.get("requires")
    if raw is None:
        return MappingProxyType({})
    if not isinstance(raw, dict):
        _fail("BAD_FIELD", 'dlc.json 的 requires 必须是对象，如 {"core": ">=2.1.0"}')
    out: dict[str, str] = {}
    for key, value in raw.items():
        name = str(key).strip()
        if name not in _REQUIREMENT_KEYS:
            _fail(
                "BAD_FIELD",
                f"requires 的键 “{key}” 不受支持，只允许 " + " / ".join(_REQUIREMENT_KEYS),
            )
        if not isinstance(value, str) or not value.strip():
            _fail("BAD_FIELD", f"requires.{name} 必须是非空字符串，如 “>=2.1.0”")
        out[name] = value.strip()
    return MappingProxyType(out)


def _opt_grammar(obj: Mapping[str, Any]) -> str | None:
    """GBNF 文法（可选）。只做形状与体量校验，语法交给 llama.cpp 判定。"""
    value = obj.get("grammar")
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        _fail("BAD_FIELD", "dlc.json 的 grammar 必须是非空字符串（GBNF 文法）")
    if len(value) > 20000:
        _fail("BAD_FIELD", "dlc.json 的 grammar 过长（上限 20000 字符）")
    return value


def _opt_json_schema(obj: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """JSON Schema（可选）：交给服务端做约束解码，比在提示词里写"只能选这几个"硬。"""
    value = obj.get("json_schema")
    if value is None:
        return None
    if not isinstance(value, Mapping) or not value:
        _fail("BAD_FIELD", "dlc.json 的 json_schema 必须是非空对象（JSON Schema）")
    if "type" not in value and "properties" not in value:
        _fail("BAD_FIELD", "dlc.json 的 json_schema 至少要含 type 或 properties")
    if len(json.dumps(value, ensure_ascii=False)) > 20000:
        _fail("BAD_FIELD", "dlc.json 的 json_schema 过大（序列化上限 20000 字符）")
    return value


def _sha256(obj: Mapping[str, Any]) -> str | None:
    if "sha256" not in obj or obj["sha256"] is None:
        return None
    value = obj["sha256"]
    if not isinstance(value, str):
        _fail("BAD_FIELD", f"dlc.json 的 sha256 必须是 64 位十六进制字符串（当前 {value!r}）")
    digest = value.strip().lower()
    if not _SHA256_RE.fullmatch(digest):
        _fail("BAD_FIELD", f"dlc.json 的 sha256 必须是 64 位十六进制字符串（当前 “{value}”）")
    return digest


def _read_spec(path: Path | str, *, root: Path | str) -> DlcSpec:
    """只读清单并校验字段，不比对 requires（供 registry 列出 incompatible）。"""
    root_path = Path(root).resolve()
    manifest = _manifest_path(path)

    raw = _read_json(manifest)
    if not isinstance(raw, dict):
        _fail("BAD_FIELD", f"dlc.json 顶层必须是 JSON 对象（当前 {type(raw).__name__}）")

    version = raw.get("dlc_version")
    if version != DLC_VERSION:
        shown = "未填写" if "dlc_version" not in raw else version
        _fail("BAD_VERSION", f"dlc.json 的 dlc_version 必须是 {DLC_VERSION}（当前 {shown}）")

    raw_id = raw.get("id")
    if not isinstance(raw_id, str) or not raw_id.strip():
        _fail("BAD_FIELD", "dlc.json 缺少必填字段 id（小写字母或数字开头，允许 . _ -）")
    spec_id = raw_id.strip()
    if spec_id == "builtin":
        _fail("BAD_FIELD", "id 不能使用保留名 “builtin”（builtin 是主模型提供者的固定 id）")
    if not _ID_RE.match(spec_id):
        _fail("BAD_FIELD", f"id 必须匹配 ^[a-z0-9][a-z0-9_.-]*$（当前 “{raw_id}”）")

    name = _opt_str(raw, "name")
    if not name:
        _fail("BAD_FIELD", "dlc.json 缺少必填字段 name（给用户看的名称）")

    description = ""
    raw_description = raw.get("description")
    if raw_description is not None:
        if not isinstance(raw_description, str):
            _fail(
                "BAD_FIELD",
                f"dlc.json 的 description 必须是字符串（当前 {type(raw_description).__name__}）",
            )
        description = raw_description.strip()

    kind = _opt_str(raw, "kind")
    if not kind:
        _fail("BAD_FIELD", "dlc.json 缺少必填字段 kind（llama_cpp 或 openai_http）")
    if kind not in KINDS:
        _fail("BAD_FIELD", f"kind 只能是 llama_cpp 或 openai_http（当前 “{kind}”）")

    api_key = _opt_str(raw, "api_key")
    sha256 = _sha256(raw)

    model: Path | None = None
    base_url: str | None = None
    if kind == "llama_cpp":
        model_rel = _opt_str(raw, "model")
        if not model_rel:
            _fail(
                "BAD_FIELD",
                "kind=llama_cpp 的 DLC 必须提供 model（相对支撑包体的 GGUF 路径）",
            )
        candidate = Path(model_rel)
        model_abs = (candidate if candidate.is_absolute() else root_path / candidate).resolve()
        if not model_abs.is_file() and not candidate.is_absolute():
            # 相对路径也允许相对 dlc/<id>/ 本身：模型跟 DLC 一起分发时更直观。
            beside = (manifest.parent / candidate).resolve()
            if beside.is_file() and _is_within(beside, root_path):
                model_abs = beside
        if not _is_within(model_abs, root_path):
            _fail(
                "BAD_FIELD",
                f"model 必须位于支撑包体内，当前解析为 {model_abs}（路径越界）",
            )
        if not model_abs.is_file():
            _fail(
                "MODEL_MISSING",
                f"找不到模型文件：{model_abs}（dlc.json 的 model = “{model_rel}”）",
            )
        model = model_abs
    else:  # openai_http
        base_url = _opt_str(raw, "base_url")
        if not base_url:
            _fail(
                "NO_BASE_URL",
                "kind=openai_http 的 DLC 必须提供 base_url（例如 http://127.0.0.1:11434/v1）",
            )
        if not base_url.startswith(("http://", "https://")):
            _fail(
                "BAD_FIELD",
                f"base_url 必须以 http:// 或 https:// 开头（当前 “{base_url}”）",
            )

    max_tokens, timeout_s, max_input_chars = _limits(raw)
    grammar = _opt_grammar(raw)
    json_schema = _opt_json_schema(raw)
    model_url = _opt_str(raw, "model_url")
    if model_url is not None and not model_url.startswith(("http://", "https://")):
        _fail("BAD_FIELD", f"model_url 必须以 http:// 或 https:// 开头（当前 “{model_url}”）")

    return DlcSpec(
        id=spec_id,
        name=name,
        description=description,
        kind=kind,
        root=root_path,
        source=manifest,
        model=model,
        base_url=base_url,
        api_key=api_key,
        context=_int_field(raw, "context", default=16384, minimum=1),
        sessions=_int_field(raw, "sessions", default=4, minimum=1),
        threads=_int_field(raw, "threads", default=8, minimum=1),
        gpu_layers=_int_field(raw, "gpu_layers", default=0, minimum=0),
        max_tokens=max_tokens,
        timeout_s=timeout_s,
        max_input_chars=max_input_chars,
        capabilities=_capabilities(raw),
        prompts=_prompts(raw),
        requires=_requires(raw),
        sha256=sha256,
        grammar=grammar,
        json_schema=json_schema,
        model_url=model_url,
    )
