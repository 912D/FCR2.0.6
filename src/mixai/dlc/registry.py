"""扫描 ``支撑包体\\dlc\\`` 下的全部 DLC 清单，产出 /api/providers 需要的行。

一条坏 DLC 只影响它自己：读不了、字段错、模型缺失、版本不兼容，
分别落到 status=``failed`` / ``incompatible``，绝不让整次扫描抛异常。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .spec import (
    CAPABILITIES,
    DlcSpec,
    DlcSpecError,
    _compat_message,
    _read_spec,
    load_spec,
    validate_requirements,
)

STATUS_READY = "dlc_ready"
STATUS_INCOMPATIBLE = "incompatible"
STATUS_FAILED = "failed"


def scan(root: Path | str, *, core_version: str, contract_version: str) -> list[dict]:
    """列出 root/dlc 下每个带 dlc.json 的子目录。

    返回 [{id,name,kind,builtin,model,base_url,description,capabilities,
           status,reason,path}]；status ∈ dlc_ready / incompatible / failed。
    """
    root_path = Path(root).resolve()
    base = root_path / "dlc"
    if not base.is_dir():
        return []
    try:
        entries = sorted(base.iterdir(), key=lambda item: item.name.lower())
    except OSError:
        return []

    rows: list[dict] = []
    for entry in entries:
        if not entry.is_dir() or entry.name.startswith("."):
            continue
        if not (entry / "dlc.json").is_file():
            # 没有清单的文件夹（放说明、放模型）不是 DLC，静默跳过。
            continue
        try:
            spec = load_spec(
                entry,
                root=root_path,
                core_version=core_version,
                contract_version=contract_version,
            )
        except DlcSpecError as exc:
            if exc.code == "INCOMPATIBLE":
                try:
                    parsed = _read_spec(entry, root=root_path)
                except DlcSpecError:
                    rows.append(_failed_row(entry, root_path, exc))
                    continue
                problems = validate_requirements(parsed, core_version, contract_version)
                rows.append(
                    _row(
                        parsed,
                        entry=entry,
                        status=STATUS_INCOMPATIBLE,
                        reason=_compat_message(problems) if problems else exc.message,
                    )
                )
            else:
                rows.append(_failed_row(entry, root_path, exc))
            continue
        except Exception as exc:  # noqa: BLE001 - 单条坏 DLC 不该毁掉整次扫描
            rows.append(
                _failed_row(
                    entry,
                    root_path,
                    DlcSpecError("BAD_FIELD", f"读取 DLC 时发生意外错误：{exc}"),
                )
            )
            continue
        rows.append(_row(spec, entry=entry, status=STATUS_READY, reason=None))
    return rows


# ------------------------------------------------------------------ 内部实现


def _row(spec: DlcSpec, *, entry: Path, status: str, reason: str | None) -> dict:
    return {
        "id": spec.id,
        "name": spec.name,
        "kind": spec.kind,
        "builtin": False,
        "model": str(spec.model) if spec.model is not None else None,
        "base_url": spec.base_url,
        "description": spec.description,
        "capabilities": list(spec.capabilities),
        "status": status,
        "reason": reason,
        "path": str(entry.resolve()),
    }


def _failed_row(entry: Path, root: Path, exc: DlcSpecError) -> dict:
    """清单不合格时也尽量填出可展示字段（id 至少回退到目录名）。"""
    peek = _peek(entry)
    raw_id = peek.get("id")
    ident = raw_id.strip() if isinstance(raw_id, str) and raw_id.strip() else entry.name

    raw_name = peek.get("name")
    name = raw_name.strip() if isinstance(raw_name, str) and raw_name.strip() else ident

    raw_kind = peek.get("kind")
    kind = raw_kind.strip() if isinstance(raw_kind, str) and raw_kind.strip() else None

    model: str | None = None
    raw_model = peek.get("model")
    if isinstance(raw_model, str) and raw_model.strip():
        candidate = Path(raw_model.strip())
        model = str((candidate if candidate.is_absolute() else root / candidate).resolve())

    raw_base_url = peek.get("base_url")
    base_url = raw_base_url.strip() if isinstance(raw_base_url, str) and raw_base_url.strip() else None

    raw_description = peek.get("description")
    description = raw_description.strip() if isinstance(raw_description, str) else ""

    raw_caps = peek.get("capabilities")
    caps = {
        item.strip()
        for item in raw_caps
        if isinstance(item, str) and item.strip() in CAPABILITIES
    } if isinstance(raw_caps, (list, tuple)) else set()

    return {
        "id": ident,
        "name": name,
        "kind": kind,
        "builtin": False,
        "model": model,
        "base_url": base_url,
        "description": description,
        "capabilities": [cap for cap in CAPABILITIES if cap in caps],
        "status": STATUS_FAILED,
        "reason": exc.message,
        "path": str(entry.resolve()),
    }


def _peek(entry: Path) -> dict[str, Any]:
    """宽松地读一眼清单，只为给 failed 行补 id/name 之类的展示信息。"""
    try:
        raw = json.loads((entry / "dlc.json").read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return raw if isinstance(raw, dict) else {}
