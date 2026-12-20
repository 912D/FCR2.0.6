# 本次改动（FCR2.0.4 / core 2.3.0）

> 基线：FCR2.0.3（core 2.2.0）。这一版只做两件事：**输出链**与**标签词典**。
> 母体/子体分离、规则库/数据库分离、四层结构、既有契约语义，一处未动。

## 1 输出链（判定记录 v1）

- 新增 `src/mixai/output.py`：`build_record()` 组装判定记录，字段顺序固定（幂等）；`verdict_code()` 把规则写出的中文判定收敛成 code；`to_jsonl / to_view / to_markdown` 三种序列化共用同一份 record。
- `/api/ui/steps` 增加 `record` 键（老键 `run`/`steps` 原样保留）。
- 新增 `python -m mixai.cli.record --format json|jsonl|md`：与 API 共用 `collect()`，只读 `runs/steps/last_report`，不写库、不推理。
- 数据层只出 `verdict_code`（`insufficient_evidence` / `red_flags_present` / `baseline_eligible`）；中文文案由视图层渲染，改文案不触发数据迁移。
- 人工修订用 `revision_of` 新增记录，不覆盖原记录。

## 2 标签词典（labels.json）

- 新增 `packs/sci-camp/labels.json`：5 条标签，含 `id/name/definition/examples`（与 `规则工坊/标签词典.html` 导出一致）。
- `pack/loader.py` 新增 `_apply_labels()`：对声明 `decode.labels_from = "labels.json"` 的子体，编译成 `decode.choices` + 提示词里的“标签定义”片段；文件缺失时回退子体自带的 `choices`（老包零改动）。
- `filter_kind`、`translate_claim` 改为“`labels_from` + `choices` 双写”。

## 3 评测（20 条工程自检集，quality 档）

| 指标 | 无词典（2.0.3） | 有词典（2.0.4） |
|---|---|---|
| `acc_ok` | 0.714（10/14） | **0.800（12/15）** |
| 应弃权召回 | 1.0 | 1.0 |
| 错但给了标签 | 4 | 3 |

残留错误集中在“机制/因果”互串，说明定义还不够判别性，下一步应补**对比例子**而不是更长的定义。

## 4 验收

- `verify.ps1` A1–A16：**16 PASS / 0 FAIL**
- smoke 24 条：**24 PASS**
- `--check --pack-name sci-camp`：**7/7**
- 记录导出：`cli.record --format md/jsonl` 与 `/api/ui/steps` 同源、只读、幂等

## 5 回滚

删 `labels.json` 即回到子体自带词表；删 `output.py` 的两处接线即回到 2.2.0 的接口形状（`record` 是新增键，老前端本就不读）。