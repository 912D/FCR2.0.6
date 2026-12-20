# sci-camp —— 科学训练营规则库（v0.1.0）

给「科学训练营」用的一张**案例级体检表**。它不训练模型，也不替研究者下结论；它只回答一个问题：

> 这个研究案例，值不值得进入基线比较？

判断依据是训练营的六问（目标 / 指标 / 用法 / 样本 / 模态 / 先验）加上第 07 讲的可信数据要求（数据来源、基准等级、证据链）。规则跑完会给出一张 `cases` 行：缺什么、有哪些红旗、该做什么检查、以及一个三选一的裁决。

## 一、这张表查什么

- **六问是否闭合**：`goal_type`（任务目标）、`metric`（指标）、`task_use`（用途）、`sample_unit`（样本单位）、`n_eff`（有效样本量）、`split_rule`（划分规则）、`modality`（模态）、`prior`（先验假设）。
  缺字段不是报错，而是写默认值并把字段名记进 `missing_inputs`；裁决会因此变成「信息不足」。
- **红旗**：样本量、划分方式、数据泄漏、基准等级、证据链、先验与模态不匹配。红旗必须同时进 `red_flags` 和 `required_checks`（铁律：只说问题不给动作的规则不许写）。
- **候选**：按 `goal_type + modality` 给出应该先试的模型族，避免「不管什么任务都上大模型」。
- **证据**：`evidence` 是否有行、每行是否有 `source + locator`、`claims` 是否条条有 `evidence_id`、`data_provenance` / `benchmark_level`（L0/L1/L2）是否交代。
- **裁决**：`信息不足` / `先处理红旗` / `可进基线`，三者互斥，只有一条会命中。
- **验收**：不管有没有红旗，都写清「必须交出哪三样东西」：划分协议、有效 N、证据链。

## 二、六组规则怎么分层

priority 小者先跑；解释器每轮只执行一条命中的规则，执行后进入下一轮，因此分层就是分阶段。

| 组 | priority | 文件 | 干什么 | 条数 |
|---|---|---|---|---|
| missing | 0–9 | `rules/01_missing.json` | 初始化台账；六问缺字段写默认值 + 记 `missing_inputs` | 10 |
| red_flags | 20–49 | `rules/02_red_flags.json` | 六类红旗，写 `red_flags` + `required_checks` | 7 |
| candidate | 50–69 | `rules/03_candidates.json` | 按 goal_type+modality 推荐模型族，只写一次 | 6 |
| evidence | 70–89 | `rules/04_evidence.json` | 数证据行、查 locator / 来源 / 基准等级，补 `required_checks` | 6 |
| verdict | 90–94 | `rules/05_verdict.json` | 三条互斥裁决，全部以 `{"missing":"verdict"}` 为前置 | 3 |
| acceptance | 95–99 | `rules/06_acceptance.json` | 写验收契约，并无条件追加三条最低检查项 | 1 |

合计 **33 条**。分层不是审美：missing 必须先跑，否则红旗规则读不到默认值；verdict 必须晚于红旗和候选，否则读不到 `red_flags`；acceptance 必须最后，因为它要追加检查项且不能覆盖前面的裁决。

## 三、字段字典

### cases（案例主表）

| 列 | 类型 | 含义 |
|---|---|---|
| `id` | INTEGER PK | 自增主键 |
| `title` | TEXT | 案例标题 |
| `goal_type` | TEXT | 任务目标：classification / regression / generation / ranking / forecast …，缺失填 `unknown` |
| `metric` | TEXT | 评价指标，缺失填 `unknown` |
| `task_use` | TEXT | 用途：科研结论 / 工程上线 / 教学演示 …，缺失填 `unknown` |
| `sample_unit` | TEXT | 独立样本单位：patient / session / subject / image …，缺失填 `unknown` |
| `n_eff` | NUMBER | 去重、去泄漏后的有效样本量 |
| `split_rule` | TEXT | 划分规则：按来源整组切分 / 时间切分 / 随机切分 … |
| `leakage` | TEXT | 泄漏标记：`none`/`no`/`false`/`clean`/`无` 视为干净；其余（含 `same_system`、`same_subject`）视为有泄漏风险 |
| `modality` | TEXT | 模态：table / image / sequence / text / graph / audio，缺失填 `unknown` |
| `prior` | TEXT | 先验：equivariance / monotonicity / causality / none … |
| `delivery` | TEXT | 交付形态：模型 / 报告 / 论文 / demo |
| `data_provenance` | TEXT | 数据来源、采集时间窗、纳排标准、清洗规则 |
| `benchmark_level` | TEXT | 基准等级：L0（无公开基准）/ L1（单数据集）/ L2（多数据集可比） |
| `evidence_required` | BOOL | 是否要求证据链 |
| `verdict` | TEXT | 裁决，见下表 |
| `red_flags` | TEXT | 红旗清单，全角「；」分隔 |
| `required_checks` | TEXT | 必查项清单，全角「；」分隔 |
| `acceptance` | TEXT | 验收契约：必须交出的三样东西 |
| `acceptance_done` | BOOL | 验收规则幂等栅栏（内部字段） |
| `candidate` | TEXT | 候选模型族建议 |
| `missing_inputs` | TEXT | 六问缺失字段名清单，「；」分隔 |
| `evidence_count` | NUMBER | `evidence` 行数（规则计数） |
| `claims_missing_evidence` | BOOL | 是否存在没有 `evidence_id` 的 claim |
| `evidence_unlocatable` | BOOL | 是否存在缺 `locator` 的 evidence |
| `comparable_claim` | BOOL | 输入位：案例是否声称「与公开基准可比」 |
| `equivariance_used` | BOOL | 输入位：是否真的用了等变结构 |
| `next_action` | TEXT | 下一步动作（人工填写） |
| `status` | TEXT | 状态：draft / reviewing / accepted / rejected |
| `reviewer` | TEXT | 审核人 |

### evidence / claims / checks

- `evidence(id, case_id, kind, source, locator, note)`：一条证据一行。`source` 指论文/数据集/实验记录，`locator` 必须是 DOI、URL、页码、表格号或 commit hash 之一——**没有 locator 的证据不算证据**。
- `claims(id, case_id, claim, evidence_id, confidence)`：一条论断一行。`evidence_id` 指向 `evidence.id`；为空即「证据链不完整」。
- `checks(id, case_id, check_item, done, note)`：人工复核清单。规则只把必查项写进 `cases.required_checks`，落表与否由使用者决定。

### verdict 取值（三选一，互斥）

| 裁决 | 触发条件 | 含义 |
|---|---|---|
| `信息不足` | `missing_inputs` 非空 | 六问没答全，先补字段，别谈模型 |
| `先处理红旗` | `missing_inputs` 为空且 `red_flags` 非空 | 有硬伤（样本量/划分/泄漏/证据/先验），先修再比 |
| `可进基线` | 前两条都不成立 | 可以进入基线对比；仍要按 `acceptance` 交三样东西 |

判定顺序固定：90 信息不足 → 91 先处理红旗 → 92 可进基线；三条都要求 `verdict` 尚不存在，所以互斥由执行顺序保证，而不是靠条件互斥。

## 四、怎么加一条新规则

1. **选组、定 priority**：先想清楚这条规则属于哪个阶段。缺字段进 0–9，红旗进 20–49，模型建议进 50–69，证据检查进 70–89，裁决 90–94，验收 95–99。同一组内留出间隔（20、21、22…），方便以后插队。
2. **一条规则只做一件事**：要么写台账，要么判红旗，不要「判红旗 + 顺手改裁决」。
3. **写最小条件**：能用 `{"missing":"x"}` 就不要写 `or` 链；**null 与空串要一起判**，例如
   `{"or":[{"missing":"x"},{"field":"x","eq":null},{"field":"x","eq":""}]}`
   ——解释器里 `null == null` 为真、`null != ""` 也为真，所以这两条缺一不可。
4. **触发就必须有写入**：解释器在「规则命中但零写入」时会直接停机（`stop_on_no_write`）。所以 append 文本前要有 init 规则把字段置 `""`；`set` 的值不能是 `null`。
5. **红旗双写**：`red_flags` 加一条、`required_checks` 加一条，两条文本都要能独立读懂。文本用全角「；」结尾。
6. **不要写第 4 条裁决**：证据缺口属于红旗（写进 `red_flags`），不是新裁决。
7. **加完自检**：
   ```powershell
   $py='C:\Users\asus\AppData\Local\Programs\DeepSeek Harness\resources\runtime\primary-runtime\dependencies\python\python.exe'
   $src='C:\Users\asus\Desktop\DSH工作区\长期项目与科学探索\人工智能\MixAI2.0\成品五改\gitee\fcr-mix-ai\src'
   & $py 'C:\Users\asus\Desktop\DSH工作区\其他用途\MixAI规则工坊\tests\validate_pack.py' $src '<本包路径>'
   ```
   输出 `[PASS] loader + compile 全部通过` 且 exit 0 才算完。
8. **更新 manifest**：若新增文件（例如 `07_x.json`），把路径加进 `manifest.json` 的 `rules` 数组；`tables` 不动。

### 反例（会被代码拒绝或静默停机的写法）

```json
// 错：裸字符串不是表达式
{"set": "verdict", "value": "先处理红旗"}
// 错：条件和动作混用 calc/call
{"when": {"call": {"op": "math.mul", "inputs": {}}}}
// 错：触发但零写入（解释器停机）
{"when": {"field": "n_eff", "lt": 100}, "do": [{"set": "red_flags", "value": null}]}
// 错：在 foreach 里写行字段
{"foreach": "evidence", "as": "row", "do": [{"set": "row.done", "value": {"const": true}}]}
```
