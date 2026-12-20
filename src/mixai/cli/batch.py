"""批处理入口：jsonl 文件进、jsonl 文件出，可断点、错误行不中断。

用法::

    python -m mixai.cli.batch --in in.jsonl --out out.jsonl --mode quality
    python -m mixai.cli.batch --in in.jsonl --out out.jsonl --mode cascade --resume

设计约束（与核心架构一致）：
- 只做"自然语言 → 标签/字段"的翻译；判定与落库仍走规则引擎/HTTP 侧。
- 输出按 ``id`` 对齐，已有 id 跳过（断点续跑）；坏行写 ``error`` 而不是中断整批。
- 每行都带 ``mode/tier_used/steps``，事后可回放"为什么是这个答案"。
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path


def _root() -> Path:
    # src/mixai/cli/batch.py → 支撑包体
    return Path(__file__).resolve().parents[3]


def _rows(path: Path):
    with path.open("r", encoding="utf-8-sig") as handle:
        for number, line in enumerate(handle, 1):
            line = line.strip()
            if not line:
                continue
            try:
                yield number, json.loads(line)
            except json.JSONDecodeError as exc:
                yield number, {"_bad": f"{type(exc).__name__}: {exc}", "_raw": line[:200]}


def _existing_ids(path: Path) -> set[str]:
    ids: set[str] = set()
    if not path.is_file():
        return ids
    with path.open("r", encoding="utf-8-sig") as handle:
        for line in handle:
            try:
                ids.add(str(json.loads(line).get("id") or ""))
            except json.JSONDecodeError:
                continue
    return ids


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="mixai-batch", description="jsonl 批量翻译（不起 HTTP）")
    parser.add_argument("--in", dest="inp", required=True, help="输入 jsonl：每行 {id,text}")
    parser.add_argument("--out", dest="out", required=True, help="输出 jsonl（按 id 对齐）")
    parser.add_argument("--mode", default="", help="档位（fast/quality/mixed/cascade）；缺省读 modes.json")
    parser.add_argument("--pack-name", default="sci-camp")
    parser.add_argument("--data-dir", default="", help="独立数据目录（默认 支撑包体\\data）")
    parser.add_argument("--limit", type=int, default=0, help="只跑前 N 条（0=全部）")
    parser.add_argument("--resume", action="store_true", help="跳过输出里已有的 id")
    parser.add_argument("--flush-every", type=int, default=50)
    args = parser.parse_args(argv)

    root = _root()
    sys.path.insert(0, str(root / "src"))

    from ..app import AppState
    from ..engine.manager import ProviderManager
    from ..packs import PackRegistry
    from ..pipeline import Pipeline

    data_dir = Path(args.data_dir) if args.data_dir else root / "data"
    providers = ProviderManager(
        root,
        data_dir=data_dir,
        core_version=_core_version(root),
        contract_version=_contract_version(root),
    )
    registry = PackRegistry(root / "packs", data_dir, model=providers)
    runner = registry.switch(args.pack_name)
    state = AppState(runner, providers, registry=registry)
    pipeline = Pipeline(state)

    mode = str(args.mode or pipeline.default_mode() or "").strip()
    spec = (pipeline.public().get("modes") or {}).get(mode)
    if not isinstance(spec, dict):
        print(f"[错误] 没有这个档位：{mode!r}；可用：{sorted((pipeline.public().get('modes') or {}))}", file=sys.stderr)
        return 2

    # 先把这一档要用到的提供者拉起来（只起需要的，不多占内存）
    resident: list[str] = []
    for step in list(spec.get("steps") or []) + ([spec.get("escalate")] if spec.get("escalate") else []):
        if not isinstance(step, dict):
            continue
        pid = str(step.get("provider") or "")
        if pid and pid not in resident:
            resident.append(pid)
    try:
        for pid in resident:
            providers.ensure_resident(pid)
    except ValueError as exc:
        print(f"[错误] {exc}", file=sys.stderr)
        return 3

    out_path = Path(args.out)
    done = _existing_ids(out_path) if args.resume else set()
    total = 0
    errors = 0
    started = time.perf_counter()
    with out_path.open("a" if args.resume else "w", encoding="utf-8") as out:
        for number, row in _rows(Path(args.inp)):
            if args.limit and total >= args.limit:
                break
            if "_bad" in row:
                out.write(json.dumps({"id": f"line{number}", "error": row["_bad"], "raw": row["_raw"]},
                                     ensure_ascii=False) + "\n")
                errors += 1
                continue
            rid = str(row.get("id") or f"line{number}")
            if rid in done:
                continue
            text = str(row.get("text") or "")
            if not text.strip():
                out.write(json.dumps({"id": rid, "mode": mode, "status": "abstain",
                                      "detail": {"reason": "empty input"}}, ensure_ascii=False) + "\n")
                done.add(rid)
                total += 1
                continue
            t0 = time.perf_counter()
            try:
                result = pipeline.run({"mode": mode, "inputs": {"text": text},
                                       "params": row.get("params") or {}})
            except Exception as exc:  # noqa: BLE001 - 单条失败不中断整批
                out.write(json.dumps({"id": rid, "mode": mode, "error": f"{type(exc).__name__}: {exc}"},
                                     ensure_ascii=False) + "\n")
                errors += 1
                done.add(rid)
                total += 1
                continue
            detail = dict(result.get("detail") or {})
            record = {
                "id": rid,
                "mode": mode,
                "tier_used": detail.get("tier_used"),
                "status": result.get("status"),
                "label": result.get("label"),
                "confidence": result.get("confidence"),
                "fields": detail.get("fields"),
                "confidence_source": detail.get("confidence_source"),
                "steps": detail.get("steps"),
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
            }
            out.write(json.dumps(record, ensure_ascii=False) + "\n")
            done.add(rid)
            total += 1
            if total % max(1, args.flush_every) == 0:
                out.flush()
    spent = time.perf_counter() - started
    avg = f"{spent / total * 1000:.0f}ms/条" if total else "—"
    print(f"[done] mode={mode} 条数={total} 错误={errors} 用时={spent:.1f}s "
          f"均摊={avg} → {out_path}")
    return 0 if errors == 0 else 1


def _core_version(root: Path) -> str:
    try:
        return str(json.loads((root / "version.json").read_text(encoding="utf-8")).get("core") or "")
    except (OSError, json.JSONDecodeError):
        return ""


def _contract_version(root: Path) -> str:
    try:
        from ..contracts import CONTRACT_VERSION

        return CONTRACT_VERSION
    except Exception:  # noqa: BLE001
        return ""


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
