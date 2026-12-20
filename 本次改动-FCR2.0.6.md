# 本次改动（FCR2.0.6 / core 2.5.0）——读文档

> 基线：FCR2.0.5（core 2.4.0）。这一版只加一层“文档入口”：上传 PDF / Word → 本地解析 → 模型预填字段候选（带逐字引用）→ 人确认 → 写 `cases` → 走现有规则判定。**四层结构、三链、规则库/数据库分离、模型只翻译，一处未改。**

## 1 新面板「读文档」（侧栏 02，问一句 01 之后）

- 上传 `.docx / .pdf / .txt / .md`（≤ 20 MB；旧 `.doc` 请另存为 `.docx`）。
- 解析：PDF 用 `pypdf` 6.21.4（纯 Python，已随 `runtime\python\Lib\site-packages\pypdf` 打包，保留其 BSD 许可声明）；DOCX 用标准库 zip + `word/document.xml` 读段落；TXT/MD 直接读。**全程本地，不出本机。**
- 分块：每块 ≤ 1100 字、最多 8 块（超出在界面注明未处理块数）。块带页号（PDF 原文页码；DOCX 统一 1）。
- 模型预填：`ProviderManager.infer(capability="extract")`，子体 id 记 `doc_extract`（提示词在 `docs.EXTRACT_SYSTEM`，未占用内容包 agents 文件）。
  抽 **12 个字段**：goal_type、modality、metric、task_use、sample_unit、n_eff、prior、leakage、benchmark_level、split_rule、delivery、data_provenance。
- 每个候选必须是 `{value, quote, page}`；`quote` 去掉空白后必须逐字出现在该块文本里，否则丢弃（`dropped_unquoted` 计数）。
- 界面：一张一行的表——字段、候选值（可改）、「逐字引用 · 页」；多个候选给下拉。底部「写入 cases 并运行规则」→ `POST /api/records` → `POST /api/run` → 显示 verdict / missing_inputs / red_flags / required_checks / next_action。
- 模型只用来看“文档里说了什么”；**verdict 只来自 87 条规则**，未新增任何判定逻辑。

## 2 新 API（都在现有 `_Handler` 里，形状同 /api/records 那套）

| 方法 | 路径 | 作用 |
|---|---|---|
| POST | `/api/docs/upload` | `{name, data_b64}` → 本地解析，落 `<数据目录>/packs/documents/<doc_id>.json` |
| GET | `/api/docs` | 文档列表（不含全文） |
| GET | `/api/docs/<id>` | 一份文档（pages + extraction） |
| POST | `/api/docs/extract` | `{id, provider?}` → 同步跑 4B 抽取，返回 `extraction{}` 并写回文档 |
| POST | `/api/docs/delete` | `{id}` 删除 |

新模块 `src/mixai/docs.py`（解析/分块/抽取/存取），`app.py` 里 `AppState.doc_*` 五个方法与路由。**没碰 engine / pipeline / runner / rules / ui_shapes。**

## 3 实测（本机，qwen4b）

- `parse_document`：11 页架构 PDF → 9638 字、11 页、8 块（另有 7 块未处理，界面注明）；DOCX 样例 448 字 → 1 块。
- DOCX 样例《基于深度学习的工业表面缺陷检测研究方案》：
  - 抽取 12 字段全部命中（goal_type=classification、modality=image、n_eff=1200、leakage=none、benchmark_level=L1、split_rule=…、delivery=…、data_provenance=…），每条带逐字引用与页号；
  - 1 块，调用 1 次，46–58 秒（4B 生成）；dropped_unquoted=0。
  - 写入 cases（id 2）→ `/api/run` → **verdict=可进基线**，missing_inputs 空，red_flags 空（required_checks 2 条）。
  - 上一版若只抽 10 字段（缺 delivery/data_provenance）时，verdict=信息不足——补上 12 字段后通过。
- 无头 Edge 截图确认新面板渲染：侧栏 01 问一句 / 02 读文档 / 03 内容包 … / 08 诊断面板；上传卡、最近上传列表正常。

## 4 已知边界（v0）

- 扫描版 PDF（无文本层）不做 OCR，直接报 `NO_TEXT_LAYER`。
- 只处理前 8 块；长文需后续再扩（更多块/分步）。
- 只抽“字段候选”，不自动抽 claims/evidence（那是 v1）。
- 用的是**当前默认提供者**；想用 4B 先在能力面板切到 qwen4b（API 可传 `provider: "qwen4b"`）。
- 抽取是同步 HTTP 请求，最长几十秒~几分钟；不要中途关页面。
- 文档文件存在 `<数据目录>/packs/documents/`（v0 不做删除按钮，`/api/docs/delete` 可用）。