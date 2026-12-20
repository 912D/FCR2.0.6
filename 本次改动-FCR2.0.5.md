# 本次改动（FCR2.0.5 / core 2.4.0）

> 基线：FCR2.0.4（core 2.3.0 / engine 0.2.4）。这一版不加大层，只做三件：**把证据做实、把词典用足、把绑定可校**。

## 1 标注集：20 → 140 条

- 新增 `验收\标注集-扩-120.jsonl`（五类各 20 + 应弃权 20），与原有 `标注集-20.jsonl` 合并为 `标注集-140.jsonl`（查重 0 重叠）。
- 标注前先写统一口径 `验收\标注规范-v1.md`：五类定义与 `labels.json` 逐字一致、**仲裁优先级**（有"比 X"→比较；解释"为什么"→机制；"A 导致 B"→因果；换域/长尾→泛化；只报自己数字→性能；拿不准删掉）、应弃权定义、输出 JSONL 格式。
- 120 条由三个子代理按同一份规范并行写（各 40 条，互不重叠），主代理合并校验：字段齐全、id/text 唯一、abstain 与 label 一致。

## 2 评测（140 条，同一份）

| 配置 | acc_ok | 应弃权召回 | 错但给标签 |
|---|---|---|---|
| fast（0.8B） | 0.426（55/129） | 0.16 | 74 |
| quality（4B，词典仅定义） | 0.908（108/119） | 0.80 | 11 |
| **quality（4B，词典定义 + examples）** | **0.941（111/118）** | **0.84** | **7** |

**cascade 判决：继续关闭。** 用 fast 置信度模拟升级：阈值 0.7+因果/机制必升 → 升 57% / 正确率 0.607；阈值 0.7 → 0.586；阈值 0.55 → 0.500，远低于 quality 单档 0.941。fast 的应弃权召回 0.16（闲聊/指令大半被判成标签），不适合当漏斗。

## 3 词典 examples 编译进提示词

`pack/loader.py` 的 `_apply_labels`：词典行从 `- 性能：定义` 变成 `- 性能：定义。（例：…；…）`。已实测 acc 0.908 → 0.941、错 11 → 7；原先最顽固的机制/因果互串（p4/p5/p8）消失。

## 4 bound_to 可开关硬校验

`pipeline._binding_mismatch()`：比对子体 `bound_to.base` 与提供者 `model_info()` 的 id 或模型文件名主干（lowercase）。默认只记 warning；`modes.json` 的 `"strict_binding": true` 或环境变量 `MIXAI_STRICT_BINDING=1` 时，错配直接 `abstain`（reason 以 `provider_mismatch` 开头，`detail.binding_enforced=true`）。
实测：filter_kind@builtin ✅、translate_claim@qwen4b ✅；filter_kind@qwen4b / translate_claim@builtin 判错配。

## 5 验收脚本与标注集入库

Gitee 仓库新增 `验收/`（verify.ps1、smoke-2.1.1.py、batch_eval.py、标注规范、标注集-20/140、评测报告）；README 顶部加版本谱系表。仓库为源码 demo（无权重/运行时），verify.ps1 需 `-App <支撑包体路径>` 指向一份解包后的成品。

## 6 验收

- `verify.ps1` A1–A16：**16 PASS / 0 FAIL**
- smoke 24 条：**24 PASS**
- `--check --pack-name sci-camp`：**7/7**

## 7 回滚

`bound_to` 严格模式默认关；词典 examples 只是 `_apply_labels` 的拼串变化，删 examples 即回旧提示词。
## 8. 界面微调（2.4.0 同版）

- 侧栏顺序：问一句升为 01（其后 内容包 02、规则编辑器 03、数据面板 04、运行面板 05、能力面板 06、诊断面板 07）；默认落地路由仍是内容包。
- 问一句的示例从医学改成 ML：占位符「例如：我们的模型在测试集上比基线高 4 个点」；两个示例按钮改为「我们的模型在测试集上比基线高 4 个点」「在跨域测试集上，模型的准确率下降了 15 个点」；mock 记录里的一条临床备注同步换成中性文字。
- 未改任何规则、子体、接口形状。
