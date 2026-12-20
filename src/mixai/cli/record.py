"""判定记录导出：与 ``/api/ui/steps`` 共用同一份记录契约。

    python -m mixai.cli.record --run-id <id> --format md
    python -m mixai.cli.record --format jsonl          # 缺省导出最近一次 run

只读：不跑规则、不写库、不触发推理。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def _root() -> Path:
    return Path(__file__).resolve().parents[3]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="mixai-record", description="导出判定记录 v1")
    ap.add_argument("--run-id", default="", help="缺省取最近一次 run")
    ap.add_argument("--format", default="json", choices=["json", "jsonl", "md"])
    ap.add_argument("--pack-name", default="sci-camp")
    ap.add_argument("--data-dir", default="")
    args = ap.parse_args(argv)

    root = _root()
    sys.path.insert(0, str(root / "src"))
    from ..app import AppState
    from ..packs import PackRegistry
    from ..output import collect, to_jsonl, to_markdown

    data_dir = Path(args.data_dir) if args.data_dir else root / "data"
    registry = PackRegistry(root / "packs", data_dir)
    runner = registry.switch(args.pack_name)
    state = AppState(runner, None, registry=registry)
    record = collect(state, args.run_id or None)
    if args.format == "jsonl":
        print(to_jsonl(record))
    elif args.format == "md":
        sys.stdout.write(to_markdown(record))
    else:
        print(json.dumps(record, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
