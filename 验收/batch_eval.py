# -*- coding: utf-8 -*-
"""按档位跑标注集，出混淆矩阵与指标（可核验、可复跑）。

    python -X utf8 batch_eval.py --set 验收\标注集-20.jsonl --mode fast    --out 报告-fast.json
    python -X utf8 batch_eval.py --set 验收\标注集-20.jsonl --mode quality --out 报告-quality.json

指标口径（都写进报告，不含糊）：
- ``ok`` / ``abstain``：引擎状态；
- ``acc_ok``：只统计 ok 的条目里 label == gold 的比例；
- ``acc_all``：把"应弃权却给了标签"也算错；``abstain_recall``：该弃权的条目里真弃权的比例。
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

LABELS = ["性能", "泛化", "机制", "比较", "因果"]


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--set", required=True)
    ap.add_argument("--mode", required=True)
    ap.add_argument("--pack-name", default="sci-camp")
    ap.add_argument("--data-dir", default="")
    ap.add_argument("--out", default="")
    args = ap.parse_args(argv)

    root = Path(__file__).resolve().parents[1] / "FCR2.0.5" / "支撑包体"
    sys.path.insert(0, str(root / "src"))
    from mixai.app import AppState
    from mixai.engine.manager import ProviderManager
    from mixai.packs import PackRegistry
    from mixai.pipeline import Pipeline

    data_dir = Path(args.data_dir) if args.data_dir else root / "data"
    ver = json.loads((root / "version.json").read_text(encoding="utf-8"))
    providers = ProviderManager(root, data_dir=data_dir,
                                core_version=ver.get("core", ""),
                                contract_version=ver.get("contract", ""))
    registry = PackRegistry(root / "packs", data_dir, model=providers)
    state = AppState(registry.switch(args.pack_name), providers, registry=registry)
    pipe = Pipeline(state)
    spec = (pipe.public().get("modes") or {}).get(args.mode)
    if not isinstance(spec, dict):
        print(f"没有这个档位：{args.mode}", file=sys.stderr)
        return 2
    for step in list(spec.get("steps") or []) + ([spec["escalate"]] if spec.get("escalate") else []):
        if isinstance(step, dict) and step.get("provider"):
            providers.ensure_resident(str(step["provider"]))

    rows = []
    for line in Path(args.set).read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line:
            continue
        item = json.loads(line)
        text = str(item.get("text") or "")
        if not text.strip():
            got, status, conf = None, "abstain", None
        else:
            res = pipe.run({"mode": args.mode, "inputs": {"text": text}})
            status = str(res.get("status") or "")
            got = res.get("label") if status == "ok" else None
            conf = res.get("confidence")
        gold = item.get("label")
        rows.append({"id": item.get("id"), "gold": gold, "got": got, "status": status,
                     "should_abstain": bool(item.get("abstain")), "confidence": conf})

    total = len(rows)
    ok_rows = [r for r in rows if r["status"] == "ok"]
    correct = [r for r in ok_rows if r["got"] == r["gold"]]
    abstain_rows = [r for r in rows if r["status"] == "abstain"]
    should = [r for r in rows if r["should_abstain"]]
    wrong_but_ok = [r for r in ok_rows if r["should_abstain"] or r["got"] != r["gold"]]
    conf = Counter((r["gold"] or "应弃权") for r in rows)
    matrix = {g: Counter((r["got"] or "弃权") for r in rows if r["gold"] == g) for g in LABELS + [None]}

    report = {
        "mode": args.mode, "n": total,
        "ok": len(ok_rows), "abstain": len(abstain_rows),
        "acc_ok": round(len(correct) / len(ok_rows), 3) if ok_rows else None,
        "acc_all": round((len(rows) - len(wrong_but_ok) - len([r for r in ok_rows if r["got"] != r["gold"] and not r["should_abstain"]])) / total, 3) if total else None,
        "abstain_recall": round(len([r for r in should if r["status"] == "abstain"]) / len(should), 3) if should else None,
        "wrong_but_confident": [
            {"id": r["id"], "gold": r["gold"], "got": r["got"], "conf": round(r["confidence"] or 0, 3)}
            for r in ok_rows if (r["should_abstain"] or r["got"] != r["gold"])
        ],
        "gold_counts": dict(conf),
        "matrix": {str(k): dict(v) for k, v in matrix.items()},
        "rows": rows,
    }
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
