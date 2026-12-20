"""pack 目录装载器。

契约（docs/契约规范-v1.0.md 第 6 节）::

    packs/<name>/
      manifest.json     {name, version, schema_version, rules[], tables[], agents[]}
      rules/*.json      规则 IR（数组）
      schema.sql        表结构
      agents/*.json     子体
      families/*.json   门控族（M6-B，可选；不写就自动发现）
      ops.lock          [{id, version, hash}]  扩展算子清单

装载规则：
- ``manifest.schema_version`` 主版本必须与 ``contracts.CONTRACT_VERSION`` 一致，
  否则抛 ``PackError(VERSION_MISMATCH)``；
- 规则里引用到的算子必须在注入的 registry 中；缺失的只记入
  ``LoadedPack.missing_ops``，不中断装载（这样 A1/A2 可以并行开发）；
- 只依赖标准库与 ``contracts``，不 import ``mixai.rules`` / ``mixai.db`` / ``mixai.ops``。
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from ..contracts import CONTRACT_VERSION, Family, PackManifest, SubAgent
from .errors import PackError
from .validate import check_schema_version, validate_agents, validate_families

MANIFEST_FILE = "manifest.json"
SCHEMA_FILE = "schema.sql"
RULES_DIR = "rules"
AGENTS_DIR = "agents"
FAMILIES_DIR = "families"
OPS_LOCK = "ops.lock"

#: 算子 id 形如 ``math.add`` / ``pack.my_ext``；用它把 IR 里的 ``op``（比较运算符）排除掉。
_OP_ID_RE = re.compile(r"^[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)+$")
_CREATE_TABLE_RE = re.compile(
    r"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?[\"'`\[]?([A-Za-z_][A-Za-z0-9_]*)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class OpRef:
    """ops.lock 里的一条扩展算子记录。"""

    id: str
    version: str = ""
    hash: str = ""


@dataclass(frozen=True)
class LoadedPack:
    """装载完成、已通过 manifest/子体校验的 pack 快照（只读）。"""

    root: Path
    manifest: PackManifest
    rules: tuple[Mapping[str, Any], ...]
    rule_files: tuple[Path, ...]
    schema_sql: str
    tables: tuple[str, ...]
    schema_tables: tuple[str, ...]
    agents: tuple[SubAgent, ...]
    agent_files: tuple[Path, ...]
    ops_lock: tuple[OpRef, ...]
    ops_lock_path: Path | None
    ops_used: tuple[str, ...]
    missing_ops: tuple[str, ...]
    warnings: tuple[str, ...] = ()
    families: Mapping[str, Family] = field(default_factory=dict)

    # ---- 便捷访问 --------------------------------------------------------
    @property
    def name(self) -> str:
        return self.manifest.name

    @property
    def version(self) -> str:
        return self.manifest.version

    @property
    def schema_version(self) -> str:
        return self.manifest.schema_version

    @property
    def path(self) -> Path:
        """``root`` 的别名（“pack 在哪”）。"""
        return self.root

    def agent(self, agent_id: str) -> SubAgent | None:
        for candidate in self.agents:
            if candidate.id == agent_id:
                return candidate
        return None

    def family(self, family_id: str) -> Family | None:
        """按 id 取门控族；没有该族返回 ``None``（M6-B）。"""
        return self.families.get(family_id)

    def rule_ids(self) -> tuple[str, ...]:
        ids: list[str] = []
        for rule in self.rules:
            rule_id = rule.get("id") if isinstance(rule, Mapping) else None
            if isinstance(rule_id, str) and rule_id:
                ids.append(rule_id)
        return tuple(ids)

    def has_op(self, op_id: str) -> bool:
        return op_id in self.ops_used or any(entry.id == op_id for entry in self.ops_lock)

    def to_dict(self) -> dict[str, Any]:
        """给 handshake / trace 用的 JSON 友好摘要（不含 schema.sql 正文）。"""
        return {
            "name": self.name,
            "version": self.version,
            "schema_version": self.schema_version,
            "rules": len(self.rules),
            "rule_ids": list(self.rule_ids()),
            "tables": list(self.tables),
            "agents": [agent.id for agent in self.agents],
            "families": {
                fid: [str(member.get("persona", "")) for member in family.members]
                for fid, family in self.families.items()
            },
            "ops": [entry.id for entry in self.ops_lock],
            "ops_used": list(self.ops_used),
            "missing_ops": list(self.missing_ops),
            "warnings": list(self.warnings),
        }


# --------------------------------------------------------------------- 基础读取

def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8-sig")
    except OSError as exc:
        raise PackError(f"cannot read {path}: {exc}", detail={"path": str(path)}) from exc


def _read_json(path: Path) -> Any:
    text = _read_text(path)
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise PackError(
            f"invalid JSON in {path}: {exc.msg} (line {exc.lineno}, column {exc.colno})",
            detail={"path": str(path), "line": exc.lineno, "column": exc.colno},
        ) from exc


def _as_file_list(value: Any, field_name: str) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        return (value,)
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        out: list[str] = []
        for index, item in enumerate(value):
            if isinstance(item, str) and item.strip():
                out.append(item.strip())
            elif isinstance(item, Mapping) and isinstance(item.get("name"), str):
                # 容忍 A3 风格的 {id, name, ...} 表声明
                out.append(str(item["name"]).strip())
            else:
                raise PackError(
                    f"manifest.{field_name}[{index}] must be a non-empty string",
                    detail={"field": f"manifest.{field_name}", "index": index},
                )
        return tuple(out)
    raise PackError(
        f"manifest.{field_name} must be an array of strings",
        detail={"field": f"manifest.{field_name}"},
    )


def _inside_root(root: Path, candidate: Path) -> Path:
    try:
        resolved = candidate.resolve()
        resolved.relative_to(root)
    except (OSError, ValueError):
        raise PackError(
            f"path escapes pack root: {candidate}",
            detail={"path": str(candidate)},
        ) from None
    return resolved


def _resolve_file(root: Path, entry: str, default_dir: str | None = None) -> Path:
    """把 manifest 里的相对路径解析成 pack 内的真实文件。"""
    if not isinstance(entry, str) or not entry.strip():
        raise PackError(f"invalid empty pack path: {entry!r}")
    relative = Path(entry.strip())
    if relative.is_absolute():
        raise PackError(f"pack path must be relative: {entry!r}", detail={"path": entry})
    names: list[Path] = [relative]
    if relative.suffix == "":
        names.append(relative.with_name(relative.name + ".json"))

    tried: list[str] = []
    for name in names:
        options: list[Path] = [root / name]
        if default_dir and len(name.parts) == 1:
            options.append(root / default_dir / name)
        for option in options:
            tried.append(str(option))
            candidate = _inside_root(root, option)
            if candidate.is_file():
                return candidate
    raise PackError(
        f"pack file not found: {entry!r}",
        detail={"path": entry, "tried": tried},
    )


def _resolve_optional(root: Path, entry: str) -> Path | None:
    """解析可选文件；不存在返回 None，越界仍报错。"""
    relative = Path(entry)
    if relative.is_absolute():
        raise PackError(f"pack path must be relative: {entry!r}", detail={"path": entry})
    candidate = _inside_root(root, root / relative)
    return candidate if candidate.is_file() else None


def _discover(root: Path, subdir: str, warnings: list[str] | None = None) -> list[Path]:
    directory = root / subdir
    if not directory.is_dir():
        return []
    files = sorted(path for path in directory.glob("*.json") if path.is_file())
    if warnings is None or subdir != AGENTS_DIR:
        return files
    # 发布目录可能同时有 <id>.json（指针）与 <id>@<ver>.json（历史版本），
    # 装载只取指针文件，避免同一个 id 被重复校验。
    available = {path.stem for path in files}
    selected: list[Path] = []
    for path in files:
        if "@" in path.stem:
            pointer = path.stem.split("@", 1)[0]
            if pointer in available:
                warnings.append(
                    f"skipped versioned subagent file {path.name!r}; "
                    f"using {pointer}.json instead"
                )
                continue
        selected.append(path)
    return selected


def _expand_entries(
    root: Path,
    entries: Sequence[str],
    default_dir: str,
    warnings: list[str] | None = None,
) -> list[Path]:
    if not entries:
        return _discover(root, default_dir, warnings)
    files: list[Path] = []
    seen: set[Path] = set()
    for entry in entries:
        if any(ch in entry for ch in "*?["):
            pattern = entry if ("/" in entry or "\\" in entry) else f"{default_dir}/{entry}"
            matches = sorted(path for path in root.glob(pattern) if path.is_file())
            if not matches:
                raise PackError(
                    f"pack pattern matched no files: {entry!r}",
                    detail={"pattern": entry},
                )
            candidates = matches
        else:
            candidates = [_resolve_file(root, entry, default_dir)]
        for candidate in candidates:
            resolved = _inside_root(root, candidate)
            if resolved not in seen:
                seen.add(resolved)
                files.append(resolved)
    if warnings is not None and default_dir == AGENTS_DIR:
        # manifest 登记了子体时 _discover 根本不会被调用，子目录里的文件于是"悄悄不生效"。
        # 扫一遍 agents/**，把没登记的列出来——2.0.3 的 agents/filter、agents/translate 会撞上这件事。
        agents_dir = root / AGENTS_DIR
        if agents_dir.is_dir():
            listed = {path.resolve() for path in files}
            extra = sorted(
                str(path.relative_to(root)).replace("\\", "/")
                for path in agents_dir.rglob("*.json")
                if path.is_file() and path.resolve() not in listed
            )
            if extra:
                head = "、".join(extra[:3]) + ("…" if len(extra) > 3 else "")
                warnings.append(
                    f"agents/ 下有 {len(extra)} 个未登记的子体文件（不会装载）：{head}；"
                    f"要在 manifest.agents 里写全路径（如 agents/filter/01_kind.json）"
                )
    return files


def agent_infer_params(
    agent: object,
    params: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """把子体的 ``spec.decode`` / ``guard`` 翻成引擎参数（**唯一出口**）。

    ``/api/infer`` 与 ``/api/run`` 以前各拼一套：前者带 ``decode.field`` 与
    ``guard.confidence_threshold``，后者只有 ``choices``/``max_tokens``。于是同一个
    子体走"问一句"和走"运行/批量"时，标签键名与弃权线不一样——批量会整批丢掉阈值。
    这里收成一处，两边都调它。
    """
    merged: dict[str, Any] = dict(params or {})
    try:
        spec = dict(getattr(agent, "spec", {}) or {})
    except (TypeError, ValueError):
        spec = {}
    decode_raw = spec.get("decode")
    decode = dict(decode_raw) if isinstance(decode_raw, Mapping) else {}
    choices = [str(item) for item in (decode.get("choices") or [])]
    if choices and not merged.get("choices"):
        merged["choices"] = choices
    field = str(decode.get("field") or "").strip()
    if field and not merged.get("field"):
        merged["field"] = field
    max_tokens = decode.get("max_tokens")
    if isinstance(max_tokens, int) and not isinstance(max_tokens, bool) and max_tokens > 0:
        merged.setdefault("max_tokens", max_tokens)
    guard_raw = getattr(agent, "guard", {})
    guard = dict(guard_raw) if isinstance(guard_raw, Mapping) else {}
    threshold = guard.get("confidence_threshold")
    if (
        isinstance(threshold, (int, float))
        and not isinstance(threshold, bool)
        and merged.get("confidence_threshold") is None
    ):
        merged["confidence_threshold"] = float(threshold)
    return merged


# --------------------------------------------------------------------- manifest

def _parse_manifest(raw: Any, path: Path) -> PackManifest:
    if not isinstance(raw, Mapping):
        raise PackError(
            f"manifest must be a JSON object: {path}",
            detail={"path": str(path)},
        )
    name = raw.get("name")
    version = raw.get("version")
    schema_version = raw.get("schema_version", CONTRACT_VERSION)
    if not isinstance(name, str) or not name.strip():
        raise PackError("manifest.name must be a non-empty string", detail={"path": str(path)})
    if not isinstance(version, str) or not version.strip():
        raise PackError("manifest.version must be a non-empty string", detail={"path": str(path)})

    check_schema_version(schema_version)

    ops_lock = raw.get("ops_lock", OPS_LOCK)
    if not isinstance(ops_lock, str) or not ops_lock.strip():
        raise PackError("manifest.ops_lock must be a non-empty string")

    return PackManifest(
        name=name.strip(),
        version=version.strip(),
        schema_version=schema_version.strip(),
        rules=_as_file_list(raw.get("rules"), "rules"),
        tables=_as_file_list(raw.get("tables"), "tables"),
        agents=_as_file_list(raw.get("agents"), "agents"),
        ops_lock=ops_lock.strip(),
    )


# --------------------------------------------------------------------- rules

def is_op_id(value: Any) -> bool:
    """看起来像算子 id（至少一个点，全小写命名空间）才当作算子引用。"""
    return isinstance(value, str) and bool(_OP_ID_RE.match(value))


def collect_op_refs(node: Any, acc: set[str] | None = None) -> set[str]:
    """递归扫出 IR 里引用的算子 id。

    兼容 ``{op_id}`` / ``{op}`` / ``{operator}`` 以及
    ``{"type": "CallOp", "id": ...}`` 几种常见写法；比较节点的 ``op``（``==`` 等）
    因为不含命名空间点，会被 ``is_op_id`` 排除。
    """
    if acc is None:
        acc = set()
    if isinstance(node, Mapping):
        node_type = node.get("type") or node.get("node") or node.get("kind")
        for key, value in node.items():
            if key in ("op_id", "op", "operator") and is_op_id(value):
                acc.add(value)
            elif (
                key in ("id", "name")
                and isinstance(node_type, str)
                and node_type in ("CallOp", "Op", "Call")
                and is_op_id(value)
            ):
                acc.add(value)
        for value in node.values():
            collect_op_refs(value, acc)
    elif isinstance(node, (list, tuple)):
        for item in node:
            collect_op_refs(item, acc)
    return acc


def _load_rules(root: Path, entries: Sequence[str], warnings: list[str]) -> tuple[list[dict[str, Any]], list[Path]]:
    if entries:
        files = _expand_entries(root, entries, RULES_DIR)
    else:
        files = _discover(root, RULES_DIR)
        if not files:
            warnings.append(f"no rule files found under {RULES_DIR}/")
    rules: list[dict[str, Any]] = []
    seen: dict[str, str] = {}
    for path in files:
        payload = _read_json(path)
        if isinstance(payload, list):
            items = payload
        elif isinstance(payload, Mapping) and isinstance(payload.get("rules"), list):
            items = payload["rules"]
        elif isinstance(payload, Mapping) and "id" in payload:
            items = [payload]
        else:
            raise PackError(
                f"rule file must contain a JSON array: {path}",
                detail={"path": str(path)},
            )
        for index, item in enumerate(items):
            if not isinstance(item, Mapping):
                raise PackError(
                    f"rule #{index} in {path} is not a JSON object",
                    detail={"path": str(path), "index": index},
                )
            rule = dict(item)
            rule_id = rule.get("id")
            if rule_id is not None:
                if not isinstance(rule_id, str) or not rule_id.strip():
                    raise PackError(
                        f"rule #{index} in {path} has an invalid id {rule_id!r}",
                        detail={"path": str(path), "index": index},
                    )
                if rule_id in seen:
                    raise PackError(
                        f"duplicate rule id {rule_id!r} in {path} and {seen[rule_id]}",
                        detail={"rule": rule_id},
                    )
                seen[rule_id] = str(path)
            rules.append(rule)
    return rules, files


# --------------------------------------------------------------------- agents


def _apply_labels(root: Path, payloads: list[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """把 ``packs/<pack>/labels.json`` 编译进子体：choices + 一句定义 + 边界例子。

    只对声明了 ``spec.decode.labels_from = "labels.json"`` 的子体生效；
    没有 labels.json 时原样返回（向后兼容，老包零改动）。
    """
    path = root / "labels.json"
    if not path.is_file():
        return payloads
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return payloads
    labels = [
        item for item in (data.get("labels") or [])
        if isinstance(item, Mapping) and str(item.get("name") or "").strip()
    ]
    if not labels:
        return payloads
    names = [str(item["name"]).strip() for item in labels]
    lines = []
    for item in labels:
        name = str(item["name"]).strip()
        definition = str(item.get("definition") or "").strip()
        examples = [str(x).strip() for x in (item.get("examples") or []) if str(x).strip()]
        line = f"- {name}：{definition}"
        if examples:
            line += "（例：" + "；".join(examples) + "）"
        lines.append(line)
    fragment = "\n标签定义（只能用这些标签，含义以定义为准）：\n" + "\n".join(lines)
    out: list[Mapping[str, Any]] = []
    for payload in payloads:
        if not isinstance(payload, Mapping):
            out.append(payload)
            continue
        spec = dict(payload.get("spec") or {})
        decode = dict(spec.get("decode") or {})
        if str(decode.get("labels_from") or "") == "labels.json":
            decode["choices"] = names
            decode.pop("labels_from", None)
            spec["decode"] = decode
            spec["system"] = (str(spec.get("system") or "") + fragment).strip()
            payload = dict(payload)
            payload["spec"] = spec
        out.append(payload)
    return out

def _load_agents(
    root: Path,
    entries: Sequence[str],
    warnings: list[str],
) -> tuple[tuple[SubAgent, ...], tuple[Path, ...]]:
    if entries:
        files = _expand_entries(root, entries, AGENTS_DIR, warnings)
    else:
        files = _discover(root, AGENTS_DIR, warnings)
    payloads: list[Mapping[str, Any]] = []
    for path in files:
        payload = _read_json(path)
        if isinstance(payload, list):
            items = payload
        elif isinstance(payload, Mapping) and isinstance(payload.get("agents"), list):
            items = payload["agents"]
        elif isinstance(payload, Mapping):
            items = [payload]
        else:
            raise PackError(
                f"agent file must contain a JSON object: {path}",
                detail={"path": str(path)},
            )
        for index, item in enumerate(items):
            if not isinstance(item, Mapping):
                raise PackError(
                    f"agent #{index} in {path} is not a JSON object",
                    detail={"path": str(path), "index": index},
                )
            payloads.append(item)
    payloads = _apply_labels(root, payloads)

    return validate_agents(payloads), tuple(files)


# --------------------------------------------------------------------- families

def _load_families(
    root: Path,
    agents: Sequence[SubAgent],
    warnings: list[str],
) -> dict[str, Family]:
    """读 ``families/*.json``（M6-B）；目录不存在或为空都算"没有门控族"。"""
    directory = root / FAMILIES_DIR
    if not directory.is_dir():
        return {}
    payloads: list[Mapping[str, Any]] = []
    files = [path for path in sorted(directory.iterdir()) if path.is_file() and path.suffix == ".json"]
    for path in files:
        try:
            payload = _read_json(path)
        except PackError:
            warnings.append(f"skipped unreadable family file {path.name}")
            continue
        if isinstance(payload, list):
            items = payload
        elif isinstance(payload, Mapping) and isinstance(payload.get("families"), list):
            items = payload["families"]
        elif isinstance(payload, Mapping):
            items = [payload]
        else:
            raise PackError(
                f"family file must contain a JSON object: {path}",
                detail={"path": str(path)},
            )
        for index, item in enumerate(items):
            if not isinstance(item, Mapping):
                raise PackError(
                    f"family #{index} in {path} is not a JSON object",
                    detail={"path": str(path), "index": index},
                )
            payloads.append(item)
    if not payloads:
        return {}
    families = validate_families(payloads, agents)
    return {family.id: family for family in families}


# --------------------------------------------------------------------- ops.lock

def _load_ops_lock(
    root: Path,
    manifest: PackManifest,
    warnings: list[str],
) -> tuple[tuple[OpRef, ...], Path | None]:
    path = _resolve_optional(root, manifest.ops_lock)
    if path is None:
        warnings.append(f"{manifest.ops_lock!r} not found; assuming no extension ops")
        return (), None
    payload = _read_json(path)
    if isinstance(payload, list):
        items = payload
    elif isinstance(payload, Mapping) and isinstance(payload.get("ops"), list):
        items = payload["ops"]
    else:
        raise PackError(
            f"ops.lock must contain a JSON array: {path}",
            detail={"path": str(path)},
        )
    entries: list[OpRef] = []
    seen: set[str] = set()
    for index, item in enumerate(items):
        if isinstance(item, str):
            op_id, version, digest = item, "", ""
        elif isinstance(item, Mapping):
            op_id = item.get("id")
            version = item.get("version", "")
            digest = item.get("hash", "")
        else:
            raise PackError(
                f"ops.lock entry #{index} must be an object",
                detail={"path": str(path), "index": index},
            )
        if not isinstance(op_id, str) or not op_id.strip():
            raise PackError(
                f"ops.lock entry #{index} is missing a string id",
                detail={"path": str(path), "index": index},
            )
        if not isinstance(version, str) or not isinstance(digest, str):
            raise PackError(
                f"ops.lock entry {op_id!r} version/hash must be strings",
                detail={"path": str(path), "op": op_id},
            )
        if op_id in seen:
            raise PackError(
                f"duplicate op id {op_id!r} in ops.lock",
                detail={"op": op_id, "path": str(path)},
            )
        seen.add(op_id)
        entries.append(OpRef(id=op_id, version=version, hash=digest))
    return tuple(entries), path


# --------------------------------------------------------------------- registry

def _registry_ids(registry: Any) -> frozenset[str] | None:
    """把注入的 registry 归一成 id 集合；``None`` 表示跳过校验。"""
    if registry is None:
        return None
    if isinstance(registry, Mapping):
        return frozenset(str(key) for key in registry)
    if isinstance(registry, (str, bytes, bytearray)):
        raise PackError(
            "registry must be a mapping / iterable of op ids / object with ids(), "
            "not a string"
        )
    ids_method = getattr(registry, "ids", None)
    if callable(ids_method):
        return frozenset(str(item) for item in ids_method())
    specs = getattr(registry, "specs", None)
    if isinstance(specs, Mapping):
        return frozenset(str(key) for key in specs)
    try:
        iterator: Iterable[Any] = iter(registry)
    except TypeError:
        raise PackError(
            "registry must be a mapping, an iterable of op ids, or expose ids()/specs",
            detail={"registry": type(registry).__name__},
        ) from None
    ids: set[str] = set()
    for item in iterator:
        if isinstance(item, str):
            ids.add(item)
        else:
            op_id = getattr(item, "id", None)
            if isinstance(op_id, str):
                ids.add(op_id)
            else:
                raise PackError(
                    f"cannot read op id from registry item {item!r}",
                    detail={"item": repr(item)},
                )
    return frozenset(ids)


def _registry_hashes(registry: Any) -> dict[str, str] | None:
    """把 registry 归一成 ``{op_id: 实现指纹}``；拿不到指纹时返回 ``None``（跳过校验）。"""
    if registry is None:
        return None
    lock = getattr(registry, "ops_lock", None)
    if callable(lock):
        try:
            items = lock()
        except Exception:  # pragma: no cover - 自定义 registry 出错就当拿不到
            return None
        out: dict[str, str] = {}
        for item in items:
            if isinstance(item, Mapping) and isinstance(item.get("id"), str):
                out[item["id"]] = str(item.get("hash", ""))
        return out or None
    if isinstance(registry, Mapping):
        out = {}
        for key, value in registry.items():
            digest = getattr(value, "impl_hash", None)
            if digest is None:
                spec = getattr(value, "spec", None)
                digest = getattr(spec, "hash", "") if spec is not None else ""
            if isinstance(digest, str):
                out[str(key)] = digest
        return out or None
    return None


# --------------------------------------------------------------------- 入口

def _schema_column_names(schema_sql: str) -> set[str]:
    """从 schema.sql 抽列名（只认 CREATE TABLE 的列定义行）。"""
    names: set[str] = set()
    for m in re.finditer(r"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?[\"\[]?(\w+)[\"\]]?\s*\((.*?)\);", schema_sql, re.S | re.I):
        body = re.sub(r"--[^\n]*", "", m.group(2))
        for line in body.split(","):
            line = line.strip()
            if not line or line.upper().startswith(("PRIMARY", "FOREIGN", "UNIQUE", "CHECK", "CONSTRAINT")):
                continue
            parts = line.split()
            if len(parts) >= 2:
                names.add(parts[0].strip('\"[]'))
    return names


def _walk_rule_fields(node, refs: set[str], produced: set[str]) -> None:
    if isinstance(node, dict):
        for key, value in node.items():
            if key in ("field", "exists", "missing") and isinstance(value, str):
                refs.add(value)
            elif key == "foreach" and isinstance(value, str):
                refs.add(value)
            elif key in ("set", "output", "out") and isinstance(value, str):
                produced.add(value)
            elif key == "as":
                pass
            else:
                _walk_rule_fields(value, refs, produced)
    elif isinstance(node, list):
        for item in node:
            _walk_rule_fields(item, refs, produced)


def unknown_rule_fields(rules, schema_sql: str, tables: tuple[str, ...] = ()) -> list[tuple[str, str]]:
    """规则里引用了「既不在 schema 列、也不是表名、也没有任何规则产出过」的字段。"""
    cols = _schema_column_names(schema_sql)
    if not cols:
        return []
    table_names = set(tables) | set(_CREATE_TABLE_RE.findall(schema_sql))
    produced: set[str] = set()
    for rule in rules:
        _walk_rule_fields(rule.get("do"), set(), produced)
    bad: list[tuple[str, str]] = []
    for rule in rules:
        refs: set[str] = set()
        _walk_rule_fields(rule.get("when"), refs, set())
        _walk_rule_fields(rule.get("do"), refs, set())
        rid = str(rule.get("id") or "?")
        for name in sorted(refs):
            if "." in name or name in table_names:
                continue
            if name not in cols and name not in produced:
                bad.append((rid, name))
    return bad


def load_pack(path: str | Path, registry: Any = None) -> LoadedPack:
    """装载一个 pack 目录。

    Parameters
    ----------
    path:
        pack 根目录（包含 ``manifest.json``）。
    registry:
        算子注册表。接受 ``{op_id: spec}`` 映射、op id 可迭代对象，或带
        ``ids()`` / ``specs`` 的注册表对象。``None`` 表示不校验算子是否存在。
        校验只记录 ``missing_ops``，不抛异常。

    Raises
    ------
    PackError
        ``code=VERSION_MISMATCH`` 版本主号不符；其余结构问题为 ``INVALID``。
    """
    root = Path(path)
    try:
        root = root.resolve()
    except OSError as exc:
        raise PackError(f"cannot resolve pack path {path!r}: {exc}") from exc
    if not root.is_dir():
        raise PackError(
            f"pack directory not found: {root}",
            detail={"path": str(root)},
        )

    manifest_path = root / MANIFEST_FILE
    if not manifest_path.is_file():
        raise PackError(
            f"pack manifest not found: {manifest_path}",
            detail={"path": str(manifest_path)},
        )

    warnings: list[str] = []
    manifest = _parse_manifest(_read_json(manifest_path), manifest_path)

    # schema.sql：契约要求随包，缺失只告警（M1 并行开发期允许先没有表结构）
    schema_sql = ""
    schema_path = root / SCHEMA_FILE
    if schema_path.is_file():
        schema_sql = _read_text(schema_path)
    else:
        warnings.append(f"{SCHEMA_FILE} not found in pack {manifest.name!r}")
    schema_tables = tuple(dict.fromkeys(_CREATE_TABLE_RE.findall(schema_sql)))
    tables = manifest.tables or schema_tables
    if schema_tables:
        declared_but_absent = [name for name in manifest.tables if name not in schema_tables]
        if declared_but_absent:
            warnings.append(
                "manifest tables not found in schema.sql: "
                + ", ".join(declared_but_absent)
            )

    rules, rule_files = _load_rules(root, manifest.rules, warnings)
    bad_fields = unknown_rule_fields(rules, schema_sql, tables)
    if bad_fields:
        head = ", ".join(f"{rid}->{name}" for rid, name in bad_fields[:6])
        raise PackError(
            "规则引用了未知字段（既不在 schema.sql，也没有任何规则 set 过）：" + head,
            code="INVALID",
            detail={"kind": "E_FIELD", "pack": manifest.name, "fields": [{"rule": r, "field": f} for r, f in bad_fields]},
        )

    agents, agent_files = _load_agents(root, manifest.agents, warnings)
    ops_lock, ops_lock_path = _load_ops_lock(root, manifest, warnings)

    ops_used = tuple(sorted(collect_op_refs(rules)))
    registry_ids = _registry_ids(registry)
    if registry_ids is None:
        missing_ops: tuple[str, ...] = ()
    else:
        missing_ops = tuple(sorted(op_id for op_id in ops_used if op_id not in registry_ids))
        if missing_ops:
            warnings.append(
                "rule-referenced ops missing from registry: " + ", ".join(missing_ops)
            )
        lock_missing = [
            entry.id for entry in ops_lock if entry.id not in registry_ids
        ]
        if lock_missing:
            warnings.append(
                "ops.lock entries missing from registry: " + ", ".join(lock_missing)
            )

        # 指纹校验：空/全零视为"没锁"（只提示）；非空且不等 = 实现被改过，拒绝装载。
        from ..ops.hashing import is_unset

        hashes = _registry_hashes(registry) or {}
        unset: list[str] = []
        mismatched: list[dict[str, str]] = []
        for entry in ops_lock:
            if entry.id in lock_missing:
                continue
            if is_unset(entry.hash):
                unset.append(entry.id)
                continue
            actual = hashes.get(entry.id)
            if actual and actual != entry.hash:
                mismatched.append({"id": entry.id, "locked": entry.hash, "actual": actual})
        if unset:
            warnings.append(
                "ops.lock entries without a pinned hash (treated as unlocked): "
                + ", ".join(sorted(unset))
            )
        if mismatched:
            names = ", ".join(item["id"] for item in mismatched)
            raise PackError(
                f"ops.lock mismatch: {names}",
                code="VERSION_MISMATCH",
                detail={"mismatched": mismatched, "path": str(ops_lock_path) if ops_lock_path else ""},
            )

    families = _load_families(root, agents, warnings)

    return LoadedPack(
        root=root,
        manifest=manifest,
        rules=tuple(rules),
        rule_files=tuple(rule_files),
        schema_sql=schema_sql,
        tables=tables,
        schema_tables=schema_tables,
        agents=agents,
        agent_files=agent_files,
        families=families,
        ops_lock=ops_lock,
        ops_lock_path=ops_lock_path,
        ops_used=ops_used,
        missing_ops=missing_ops,
        warnings=tuple(warnings),
    )
