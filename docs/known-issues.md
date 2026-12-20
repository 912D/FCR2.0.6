# 已知问题

按发现时间倒序。每条给“现象 / 根因 / 影响 / 修法 / 现状”。修完的条目标成已修并写清版本。

---

## KI-001　「问一句」对任意输入返回同一标签 + 恒定 90% 置信度（**已修 · core 2.0.4**）

**发现时间**：2026-12-05　**影响版本**：2.0.2 / 2.0.3　**状态**：已修（2.0.4，契约 1.0.2）

### 现象（修复前的原始记录）

「问一句」对**任意输入**都返回同一个标签与同一个置信度，连空字符串也不例外。10 条探针（2026-12-05，服务 8765，子体 `extract_claim`）：

| 输入 | label | confidence |
|---|---|---|
| `""`（空字符串） | 性能 | 0.9 |
| `"   \n  "`（纯空白） | 性能 | 0.9 |
| 今天天气不错，适合出去走走。 | 性能 | 0.9 |
| 帮我写一个爬虫，抓取某网站的商品价格。 | 性能 | 0.9 |
| 1 2 3 4 5 6 7 | 性能 | 0.9 |
| We propose a transformer that improves MAE by 12% on three benchmarks. | 性能 | 0.9 |
| 这个结果挺好的。 | 性能 | 0.9 |
| 我们的方法更快，因为用了稀疏注意力，而且在跨域上也更稳，比 baseline 高 5 个点。 | 性能 | 0.9 |
| 患者发热三天，咳嗽加重，血象高，请判断是什么病。 | 比较 | 0.9 |
| 好 | 性能 | 0.9 |

**空输入也能拿到“性能 90%”，说明该数字不是模型算出来的。**

### 根因（三处）

1. **提示词自带 0.9 的示例，且把首标签摆在最前**：`src/mixai/engine/llama.py` 的 `_messages()` 会追加
   `'示例：{"label": "' + labels[0] + '", "confidence": 0.8}'`；模型照抄置信度（于是恒定 0.9），
   同时 `labels[0]`（“性能”）被反复强化，形成首标签偏置。
2. **解析失败时兜底而非弃权**：同一文件 `infer()` 里 `confidence` 缺省取 `1.0`，`label` 取不到时走默认分支，
   于是空输入/闲聊不会 `abstain`，`agents/*.json` 的 `confidence_threshold: 0.7` 形同虚设。
3. **模型能力不足（真实存在、不能靠代码消除）**：五分类依赖语义判断，0.8B 在这类任务上不稳定，会退化为高频标签。

### 2.0.4 的修法（只动引擎，不动包、不动界面、不动规则引擎）

- **空输入短路**：`_payload_is_blank()` 命中直接 `abstain`，reason=`empty input`，**不发请求、没有 `elapsed_ms`**。
- **提示词去掉自报置信度**：删掉 `confidence` 示例；`label` 不再拿首选项当示范；明确允许模型把 `label` 写成 `null`；
  五段 `_CAPABILITY_HINTS` 一并改成“只回 label / 抽不到的字段写 null”。
- **置信度改用 logprobs**：请求带 `logprobs:true` + `top_logprobs`（默认 5），优先算**候选内份额**
  `share = P(被选标签) / ΣP(候选里出现的其它标签)`（`confidence_basis="label_share"`，即“相对把握”）；
  候选里只出现一个标签（没有对照，份额恒为 1.0 是假满分）时退回标签 token 的联合概率（`label_tokens`），
  再退回整段输出的几何平均（`content_tokens`）；`detail.confidence_source` 标 `logprobs` / `self_report` / `none`。
  老 `llama-server` 不认 `logprobs` 会自动降级重试一次（`logprobs_ok` 置 False），不会打挂 infer。
- **阈值弃权**：`confidence < threshold` → `abstain`，reason 形如 `confidence 0.412 below threshold 0.45`，
  `detail.candidate_label` 保留它本来想给的标签。阈值取 `params.confidence_threshold`
  （服务端从子体 `guard.confidence_threshold` 注入）> 默认 `0.45`。
- **阈值为什么从 0.7 调到 0.45**：0.7 是给“模型自报数字”标定的；改成实测概率后，0.8B 的**绝对**标签概率只有
  0.4~0.6（长 JSON 模板摊薄），套 0.7 会把正确答案全部弃权。0.45 约等于五分类随机基线（0.2）的 2.25 倍，
  实测正例份额 0.53~0.96、负例 0.44~0.63，是目前这批子体上“不误杀、也不放过明显瞎猜”的分界。
  三个子体的 `guard.confidence_threshold` 同步改为 0.45（内容层可调，不必改代码）。
- **不再兜底 1.0**：`confidence` 为 `None` 时是 `abstain`（reason=`confidence unavailable`），不是 `ok`。
- **extract 回全字段**：`capability=extract` 时 `detail.fields` 给出 JSON 里的全部字段（`claim`、`kind` 等），
  `label` 仍是 `decode.field` 那个值（`extract_claim` 下 `label == fields.kind`）。

### 2.0.4 的验收口径（`过渡区\验收\verify.ps1` A1–A12）

1. 空字符串 → `abstain`，且无 `elapsed_ms`（或 < 200ms）；
2. 纯空白 → 同 1；
3. 空输入 / 闲聊 / 无关指令三条，不得出现 `ok + 性能 + ≥0.9`；
4. 同一输入连续 3 次，`confidence` 完全一致（采样温度 0，可复现）；
5. 五类标准样例至少 3 条 `ok`，且 `confidence` 至少 3 个不同值，`confidence_source == logprobs`；
6. 低于阈值必须 `abstain` 且 reason 含 `threshold`（已用 stub 引擎强制低分验证路径）；
7. `extract_claim` 的 `detail.fields` 含 `claim` 与 `kind`，且 `label == fields.kind`。

### 仍然存在的风险（诚实记录）

- **0.8B 的语义上限没变**：标签命中率靠“不硬猜”换稳定——现在是“宁可逃，不乱给”。
  要真判得准，只能换 4B/9B 或加 `grammar` 约束（KI-002）。
- **logprobs 置信度是近似值**：token 边界和中文不全按字符切，`label_prob` 是“拼回文本后覆盖区间”的乘积，
  量级可用、不宜当概率读。
- **`self_report` 仍可能出现**：老构建不支持 logprobs、或输出里没有 label token 时，会退回模型自报数字并标注来源。
- **离题输入也可能拿到标签**：闲聊/指令目前仍可能被判成“机制 / 比较”（份额 0.8~0.9，因为模型把候选当成了唯一出口）。
  这是 KI-002 的语义上限，2.0.4 不做关键词拦截（那是新架构，违反“核心架构不改”）；正确用法是把它当“记录一句话”的入口，
  判断硬伤走 03 数据面板 → 04 运行面板看 `verdict` / `required_checks`。

---

## KI-004　`extract` 子体被压成单标签，`claim` 等字段丢失（**已修 · core 2.0.4**）

**发现时间**：2026-12-10　**影响版本**：2.0.2 / 2.0.3　**状态**：已修

### 现象

`extract_claim` 的 `spec` 要求输出 `{"claim": ..., "kind": ...}`，但 2.0.3 的 `infer` 只挑一个 `label` 返回，
`claim` 与 `usable` 之类的字段整体丢失；「问一句」与规则里的 `infer` 都拿不到论断原文。

### 根因（两处叠加）

1. `LlamaModelPort.infer()` 只把 `parsed[label_key]` 当结果，`detail` 里不带其余字段。
2. `_messages()` 对所有带 `choices` 的请求都追加“键名固定为 label”，把多字段子体也压成了单键输出。

### 2.0.4 的修法

- `_messages()` 对 `capability=="extract"` 单独一段：键名与示例一致（`kind` 取候选值），其余字段照示例抽取；
- `app._expand_agent()` 把 `decode.field` 作为 `params.field` 传下去，`infer` 按 `params.field` 取 `label`，
  并把除 `confidence` 外的全部键放进 `detail.fields`；
- 验收 A7：`detail.fields` 必须含 `claim` 与 `kind`，且 `label == fields.kind`。

---

## KI-005　便携包里自检第 1 项永远报错（**已修 · core 2.0.4**）

**影响版本**：2.0.2 / 2.0.3　**状态**：已修

- **现象**：成品包 `/api/check` 稳定 6/7，失败项为“目录：缺少目录 web（已找到 packs=packs, models=models）”，
  hint 还建议“发行包目录不完整”，容易让人误以为包坏了。
- **根因**：`selfcheck._layout()` 的 web 候选只有 `shell/html`、`shell.parent/html`、`shell/web`、`root/web`，
  而成品布局把界面放在 `支撑包体` **旁边**的 `界面\`；`app._web_dir()` 认这个位置，自检不认。
- **修法**：候选补 `shell.parent/"界面"`、`root.parent/"界面"`，两处口径对齐。

---

## KI-002　0.8B 五分类的语义上限（设计约束，不修）

**状态**：已知设计约束　**影响版本**：全部

- 现役母体 `qwen3.5-0.8b-Q8_0` 只有 0.8B，`classify` 类任务只能说“粗判”；`extract` 的 `claim` 抽取同样受限于模型规模。
- 2.0.4 的对策是“模型只做感知、拿不准就弃权、结论交给 87 条规则”，而不是让模型兜底猜。
- 若将来要提精度：换 4B/9B（改 `models\MODEL.lock` + `models_fetch.py` 的文件名/大小/哈希即可），
  或给 `llama-server` 加 `json_schema`/`grammar` 把输出锁在枚举内。

---

## KI-003　单进程单包、只支持 Windows 脚本（设计边界，不修）

**状态**：设计边界　**影响版本**：全部（2.1.0 起 HTTP 进程与引擎进程也合并为一个，见 KI-006）

- 一个服务进程只装一个内容包；换包要 `POST /api/pack/switch` 并按包重建运行器状态。
- 启动脚本是 PowerShell（`支撑包体\*.ps1` / `*.cmd`）；核心 Python 本身跨平台，但成品只在 Windows 上验证过。
- 不做多用户、并发写入、自动训练。

---

## KI-006　单进程壳与 DLC 接口的边界（**2.1.0 新增的设计约束**）

**状态**：设计约束　**影响版本**：core 2.1.0 起

2.1.0 把 "A 进程 + `MixAI-Engine.exe` + 命名管道" 压成一个进程（`ProviderManager` 跑在 HTTP 进程里），
并新增 DLC 接口。以下是为换来"一个状态源"付出的代价，属有意设计、不是缺陷：

1. **一次只能有一个提供者在线**。切到另一个模型要停掉当前的 `llama-server`，切回要重新加载权重
   （5–30 秒）。要并行就用两个服务：不同 `--port` + 不同 `--data-dir`。
2. **切换期间 `infer` 会等**。`/api/health.engine` 在切换窗口里会是 `false`，`infer` 由 `_wait_ready` 阻塞到就绪
   （默认 240 秒，可用 `params.wait_s` 覆盖）。这类请求最终要么 `ok`，要么 `unavailable`，不会返回半截状态。
3. **DLC 是纯数据**：只读 `dlc\<id>\dlc.json`，目录里的 `.py` / `.ps1` 不会被执行。
4. **`sha256` 只在激活时校验**：扫描阶段不读模型字节（否则扫一次要读 800MB）。也就是说，
   "扫描时 `dlc_ready`" 只保证清单合法 + 文件存在，不代表权重完好。
5. **HTTP 进程崩了，`llama-server` 跟着停**（`shutdown` 会先关子进程）；这是单进程的必然结果，
   换来的是"页面在=服务在"这个简单判断。
6. **`handshake` 的 `engine` 段保留**（老前端兼容），但它现在等价于 `provider` 段的状态摘要；
   新代码请读 `handshake.provider` 或 `/api/providers/status`。

**相关文档**：`docs\ARCHITECTURE.md` §8.2、`dlc\README.md`、`本次改动-FCR2.0.2.md`。
