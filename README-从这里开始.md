# 从这里开始（FCR2.0.2）

> 版本：core **2.2.0** / contract **1.0.3** / engine **0.2.3** / schema 1.0.0　built_at 2026-12-12
> 基线：FCR2.0.1（core 2.0.4）。这一版重做的是「核心逻辑与界面之间的壳」：双进程压成单进程，
> 并新增一个给**更大尺寸 Qwen** 预留的 **DLC 接口**。规则引擎、规则包、界面外观都没有大改，
> 具体见 `本次改动-FCR2.0.2.md`。

```
FCR2.0.2\
├─ 界面\              ← 工作台 HTML（index.html / css\ / js\ / assets\ / mock\）
├─ 规则工坊\          ← 两个单文件工坊：sci-camp.html、research-ml.html（双击即开）
├─ 支撑包体\          ← 程序与数据：src\ 后端、packs\ 规则包、dlc\ 模型扩展、runtime\ 内置 Python、
│                        models\ 0.8B、tools\、data\
├─ 教程\              ← 使用教程（main.pdf / main.tex / 截图）
└─ 启动 MixAI2.0.cmd  ← 唯一入口：双击起服务并打开浏览器（其余都不用点）
```

## 三者的关系

| 目录 | 作用 | 打开方式 |
|---|---|---|
| `界面\` | 工作台前端，由服务提供 | 不要双击 `index.html`（白屏）；统一从 `启动 MixAI2.0.cmd` 进 |
| `规则工坊\*.html` | 纯前端规则编辑/校验/导出 | 双击即开，不连服务、不需要 Python |
| `支撑包体\` | 后端 + 内置运行时 + 模型 + 数据 | 不直接双击；`启动 MixAI2.0.cmd` 会调它 |

**开机台（`launcher.html`）在 2.1.0 里删掉了。** 以前它存在的理由是"服务由另一个进程托管，需要一个页面去看它在不在"。
现在是单进程：页面打得开，服务就在；页面打不开，双击 `启动 MixAI2.0.cmd` 重开即可。

## 路径是怎么对上的

- 后端 `src\mixai\app.py` 的 `_web_dir()` 会依次找：`支撑包体\web` → `..\界面` → `..\ui`，命中 `index.html` 即用。
- `启动 MixAI2.0.cmd` 只做一件事：在当前目录里找带 `bootstrap.ps1` 的子目录，用它把服务拉起来（脚本里没有中文字面量，
  换语言环境也不会乱码）。`bootstrap.ps1` 负责建库、挑端口（8765 起，占用则顺延）、等健康检查、开浏览器。
- 界面里的接口都是相对路径，天然跟随当前服务。

## 常用

- 启动：双击 `启动 MixAI2.0.cmd`（约 3 秒），浏览器自动开 `http://127.0.0.1:8765/`
- 换包：工作台右上角下拉；改规则：规则工坊导出 zip → 覆盖 `支撑包体\packs\<包>\` → 重启
- 日志：`支撑包体\logs\bootstrap.log`、`支撑包体\models\engine.log`
- 模型是懒加载：第一次「问一句」时才把权重读进内存（5–30 秒，期间徽标显示加载中）

## 换更大的模型（DLC）

2.1.x 新增的 `支撑包体\dlc\` 就是给这个用的。一个 DLC 是一个纯数据目录：

```
支撑包体\dlc\
├─ README.md          ← 字段表、两个示例、错误码排错
├─ demo-upgrade\      ← 随包示例（仍用 0.8B，只是把输出预算和提示词改小，用来验证接口）
│   └─ dlc.json
└─ <你的模型>\dlc.json
```

- **本地 GGUF**：把 `qwen3.5-4b-Q4_K_M.gguf` 放进 `支撑包体\models\`，写一个 `dlc.json`（`kind: "llama_cpp"`，
  `model: "models/qwen3.5-4b-Q4_K_M.gguf"`，可按机器调 `context` / `threads` / `gpu_layers`）。
- **已有推理服务**：`kind: "openai_http"` + `base_url`，后端直接调它的 `/v1/chat/completions`；
  解析、挑标签、算置信度、按阈值弃权，仍然由本包统一做——换模型不会换掉"判断口径"。
- **怎么生效**：打开工作台 → 「能力面板」→ 模型提供者 → 点「重新扫描」→ 选目标 → 「切换」。
  失败会自动切回原来的提供者，并把原因显示出来。
- **约束与下载（2.1.1）**：`dlc.json` 可写 `grammar`（GBNF，最硬的结构约束）或 `json_schema`（走 `response_format`）；
  模型不在包内就写 `model_url`，然后用 `runtime\python\python.exe -m mixai.dlc.pull <id>` 下载（断点续传 + SHA-256）。
  服务端不认这些字段时会自动降级重试，不会把整个 DLC 判死。
- **DLC 只认 `dlc.json`**：目录里的 `.py` / `.ps1` 不会被执行；`requires` 写 `{"core":">=2.1.0"}` 这类版本约束，
  不满足会被标成 `incompatible` 而不是崩掉。

### 可选：4B 模型（qwen4b）

包里带了一份现成的 4B 清单 `dlc\qwen4b\dlc.json`（Qwen3.5-4B Q4_K_M，约 2.8GB），**默认不下载权重**：

```bat
runtime\python\python.exe -m mixai.dlc.pull dlc\qwen4b\dlc.json
```

下载完（断点续传 + SHA-256 校验）后，在「能力面板 → 模型提供者」里点「重新扫描」再「切换」，或调 POST /api/providers/activate，body 为 {"provider":"qwen4b"}。
代价：CPU 上加载约 12 秒、单条 1.7–2.1 秒（输出 20–40 token 时 3.2–5.5 秒）；不想用就切回 `builtin`（0.8B）。两者共用同一套子体、标签白名单与 grammar，**切模型不改包**。
## 2.1.1 改了什么（在 2.1.0 之上）

- **DLC 三件套补齐**：`limits.timeout_s` 同时管加载等待与单次生成；`grammar` / `json_schema` 让标签再也不会越界；
  `model_url` + `pull` 让 4B 这种大文件不必手工拷进包。
- **只动后端与文档**：界面七个面板的 DOM、`/api/ui/*` 形状都没动（A14/A16 复验通过）。
- **验收**：`过渡区\验收\verify.ps1`（A1–A16）+ `llama_degrade_test.py`（5 条）+ `dlc_e2e_test.py`（10 条）+ `pull_test.py`（6 条）。
## 2.1.x 改了什么（一句话版）

- **单进程**：没有 `MixAI-Engine.exe`、没有命名管道、没有"A 进程/B 进程"两套健康状态。HTTP 进程里一个
  `ProviderManager` 决定"现在用哪个模型"，`llama-server` 只是它的子进程。
- **DLC 接口**：`/api/providers`、`/api/providers/activate`、`/api/dlc`、`/api/dlc/scan`、`/api/dlc/validate`；
  `handshake` 多一个 `provider` 段。
- **界面只留一份**：删了开机台，七面板不变；能力面板新增「模型提供者 / DLC」两张卡。
- **语义只有一份**：提示词、解析、置信度、弃权口径全部在 `engine/llama.py`，本地与远端共用。
- **升级不破坏包**：`packs\` 的 manifest、规则 JSON、子体 JSON 一个字段都没改；`/api/ui/*` 的顶层键与 2.0.4 逐键相同。

## 已验证（本目录实测）

- 启动：`启动 MixAI2.0.cmd` → `GET /` 200；`/js/*.js`、`/css/*.css` 均 200；无 `launcher.html`（已删）。
- `/api/manifest`：87 条规则、4 张表（cases / checks / claims / evidence）。
- `/api/health`：`version=2.2.0`、`pack=sci-camp`、`engine=true`；`/api/check` 7 项全过（第 3 项查的是 sci-camp 87 条规则，不再是 demo）。
- 单进程：任务管理器里只有 `pythonw.exe` 与 `llama-server.exe`，**没有 `MixAI-Engine.exe`**。
- DLC：`/api/dlc` 能列出 `builtin` 与 `demo-upgrade`；`/api/providers/activate` 切换后 `current` 变化，切回 `builtin` 正常。
- 「问一句」：空/纯空白 → `abstain`（`reason=empty input`，不发请求）；正常句 → `ok` + `confidence_source=logprobs`；
  `extract_claim` 的 `detail.fields` 里有 `claim` 与 `kind`。
- 验收脚本：`过渡区\验收\verify.ps1`（A1–A16）与 `过渡区\验收\smoke-2.1.0.py`（24 条断言）。

> 一句实话：这一版换掉的是"壳"，不是"判断力"。`0.8B` 在五分类上的真实命中率仍然很低
> （见 `支撑包体\docs\known-issues.md` 的 KI-002），给科研方案下结论的仍然是那 87 条规则。
> DLC 接口的目的，就是让"换个更大的 Qwen 来把自然语言换成标签"这件事变成放一个 `dlc.json` 的事。
