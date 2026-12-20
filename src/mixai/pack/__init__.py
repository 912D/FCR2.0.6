"""pack 装载与校验（A4）。

对外入口::

    from mixai.pack import load_pack, LoadedPack, PackError, OpRef

    pack = load_pack("packs/demo", registry={"math.add": ...})
    if pack.missing_ops:
        ...
"""
from __future__ import annotations

from .errors import PackError, VersionMismatch
from .loader import (
    AGENTS_DIR,
    MANIFEST_FILE,
    OPS_LOCK,
    RULES_DIR,
    SCHEMA_FILE,
    LoadedPack,
    OpRef,
    agent_infer_params,
    collect_op_refs,
    is_op_id,
    load_pack,
)
from .validate import (
    BOUND_TO_FIELDS,
    CAPABILITY_KINDS,
    SUBAGENT_TYPES,
    check_schema_version,
    schema_major,
    validate_agent,
    validate_agents,
    validate_subagent,
)

__all__ = [
    "AGENTS_DIR",
    "BOUND_TO_FIELDS",
    "CAPABILITY_KINDS",
    "MANIFEST_FILE",
    "OPS_LOCK",
    "RULES_DIR",
    "SCHEMA_FILE",
    "SUBAGENT_TYPES",
    "LoadedPack",
    "OpRef",
    "PackError",
    "VersionMismatch",
    "agent_infer_params",
    "check_schema_version",
    "collect_op_refs",
    "is_op_id",
    "load_pack",
    "schema_major",
    "validate_agent",
    "validate_agents",
    "validate_subagent",
]
