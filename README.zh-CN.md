**English** | [简体中文](README.zh-CN.md)

# FCR2.0.6（MixAI 2.0.6）· 源码运行版 / Demo

> 本地优先的「规则引擎 + 小模型子体」工作台。**模型只做自然语言 → 标签/字段的翻译，判定由 87 条刚性规则执行。**
> 版本：core **2.5.0** / contract 1.0.3 / engine 0.2.5 / schema 1.0.0 · 2026-12-20

## 架构总览（先看这个）

📄 **[MixAI-2.0.6-架构总览.pdf](架构/MixAI-2.0.6-架构总览.pdf)** —— 12 页：四层结构、母体/子体绑定、三链（感知 / 判定 / 输出）、双母体与四档、输出链与判定记录 v1、标签词典、**2.5.0 读文档入口（上传 PDF/Word → 预填 12 字段 → 人确认 → 现有规则）**、接口与评测口径。

配套文档：

- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)：机制层说明（字段、状态、接口形状、失败语义）
- [docs/known-issues.md](docs/known-issues.md)：已知问题
- [本次改动-FCR2.0.6.md](本次改动-FCR2.0.6.md)：这一版改了什么（读文档）、怎么回滚
- [验收/README.md](验收/README.md)：验收脚本、标注规范、140 条标注集与评测报告（可复跑）

## 2.5.0 新增：读文档

工作台侧栏 **02 读文档**：上传 PDF / DOCX / TXT / MD → 本地解析（PDF: pypdf；DOCX: zip+XML）→ 4B 逐块预填 12 个字段候选（每个候选带**逐字引用 + 页号**，quote 必须逐字出现在文本里，否则丢弃）→ 你确认 → 写入 `cases` → 现有 87 条规则判定。

新 API：`POST /api/docs/upload`、`GET /api/docs`、`GET /api/docs/<id>`、`POST /api/docs/extract`、`POST /api/docs/delete`；新模块 `src/mixai/docs.py`。**没有改** engine / pipeline / runner / rules / ui_shapes；模型只抽字段，verdict 只来自规则。

## 这个 demo 有什么

| 目录 | 内容 |
|---|---|
| `src/mixai/` | 后端：`app` · `pipeline` · `runner` · `docs`（读文档）· `engine/` · `rules/` · `ops/` · `db/` · `dlc/` · `pack/` · `cli/` |
| `packs/sci-camp/` | 内容包：87 条规则、4 张业务表、5 个子体、`modes.json`（四档）、`labels.json`、`ops.lock` |
| `界面/` | 八个面板（问一句 / 读文档 / 内容包 / 规则编辑器 / 数据 / 运行 / 能力 / 诊断） |
| `规则工坊/` | 两个单文件编辑器 + `标签词典.html` |
| `dlc/qwen4b/` | 4B 升级包**清单**（不含权重） |
| `models/MODEL.lock` | 母体指纹（**不含 gguf**） |
| `样例文档/` | 一份 ML 实验设计方案（DOCX），上传测试用 |
| `验收/` | verify.ps1（A1–A16）、smoke、batch_eval.py、标注规范、标注集-20/140、评测报告 |

## 这个 demo 没有什么（有意）

- **不含模型权重**（0.8B 833 MB、4B 3.03 GB）、**不含内置 Python 运行时**、**不含 llama-server 二进制**；
- 因此本仓库**不能双击就跑**。要跑起来请用成品包，或自行准备 Python 3.12 + `llama-server`（build 12864），把权重放到 `models/`。

## 设计不变量

1. **母体/子体分离**：母体是只读的 gguf + 推理契约；子体是提示词/解码/门控/绑定，不占权重。
2. **规则库与数据库分离**：规则是 `rules/*.json` 文本（可 diff、可评审）；SQLite 只存记录与运行轨迹。
3. **数据不出本机**：推理走本地 `llama-server`，无远程 API 调用路径。
4. **可核验、可审计**：每条判定带 `verdict_code / steps / confidence_source / mode / tier_used`，`runs`+`steps` 可回放。
5. **分层只通过 HTTP 与文件通信**：接口层 / 角色层 / 引擎层 / 内容层。

## 关键数字（本机实测）

| 项 | 值 |
|---|---|
| 0.8B 单条 / 内存 | 0.52 s / 1.25 GB |
| 4B 单条 / 内存 | 1.7–2.1 s（长输出 3.2–5.5 s）/ 4.72 GB |
| 双常驻 | 5.97 GB |
| 140 条评测 acc_ok | fast 0.426；quality 0.908；词典+examples **0.941** |
| 读文档（4B） | 448 字 DOCX：1 块、约 46–58 s、12 字段全中 |

## 版本谱系

| 版本 | 仓库 / tag | 说明 |
|---|---|---|
| FCR 1.0 / 1.1 | `shuntian-deng/fcr` | 规则包格式 + JS 参考引擎 + 领域规则包 |
| 2.0.0-beta / 2.0.0 | `shuntian-deng/fcr-mix-ai` | Python 重写；规则 / 算子 / 小模型三层 |
| 2.0.2 / 2.0.3 | `shuntian-deng/mixai` | 产品化、0.8B 子体、规则工坊 |
| 2.0.4 / 2.1.x / 2.2.0 | 内部迭代（无独立 tag） | 置信度实测、单进程 + DLC、四层四档 |
| **2.3.0** / FCR2.0.4 | 本仓库 tag `v2.3.0` | 输出链（判定记录 v1）、标签词典、verdict_code |
| **2.4.0** / FCR2.0.5 | 本仓库 tag `v2.4.0` | 标注集 140、词典 examples 进提示词、bound_to 可开关校验 |
| **2.5.0** / FCR2.0.6 | 本仓库 tag `v2.5.0` | 读文档入口：PDF/Word → 12 字段候选（带引用）→ 人确认 → 现有规则 |

## 许可

MIT，版权与再分发条件见 [LICENSE](LICENSE)；第三方组件（Qwen 模型、llama.cpp、pypdf 等）来源与许可见 [NOTICE.md](NOTICE.md)。