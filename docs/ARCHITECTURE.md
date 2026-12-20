# 架构与机制说明（MixAI 2.0 / FCR 2.0）

> 读者：想基于本仓库写前端、写规则、或做二次开发的人。
> 目的：在不读全部源码的前提下，知道**后端保证什么、不保证什么、字段怎么读、什么情况下会空**。
> 版本：core / contract / schema / engine 见 `version.json`（单进程壳 + DLC 接口）。
> 位置：本仓库根目录（源码 `src/mixai`，内容包 `packs/`）。

---

## 0. 一句话

后端是一个**确定性规则引擎 + 可选的本地小模型**：规则按 priority 顺序跑，每条规则命中就改动一行记录里的字段；模型只负责“给标签/给摘要”，给不了就跳过（skip），不阻塞规则链。前端看到的 `state` 就是这行记录的最新 JSON。

---

## 1. 运行时结构

```
启动 MixAI2.0.cmd → 支撑包体\启动.cmd → bootstrap.ps1
  └─ runtime\python\pythonw.exe -m mixai --pack-name <包> [--port 8765] [--no-engine]
       ├─ HTTP 服务（默认 127.0.0.1:8765，端口被占会顺延）
       │    ├─ 静态：..\界面\index.html（7 个面板）+ /api/*
       │    └─ API：/api/*（全部在同一个进程里）
       ├─ SQLite：data\packs\<包>.db（每包一个库）
       └─ 引擎（可选，同进程内托管）：ProviderManager → tools\llama\llama-server.exe
```

2.1.0 起是**单进程壳**：没有 `MixAI-Engine.exe`、没有命名管道、没有 `launcher.html` 开机台。
HTTP 进程里直接持有 `ProviderManager`，由它决定"现在用哪个提供者"，并在第一次推理时把
`llama-server` 子进程拉起来（权重进内存约 5–30 秒，期间 `infer` 会等，不会报 `model not running`）。

- **静态资源与 API 同源**：前端所有 `fetch('/api/...')` 不需要跨域、不需要 token。
- **一个进程一个包**：`/api/pack/switch` 可以在进程内换包，但会重载规则与库（前端要重拉 manifest/tables/records）。
- **`--no-engine`**：只跑规则，`infer` 一律 `unavailable`；UI 上应显示为“规则可用、AI 不可用”，不要当成错误。
- **换模型**：改 `dlc\<id>\dlc.json` 或调 `/api/providers/activate`，规则与界面都不用改（见 §8.2）。

---

## 2. 包契约（pack = 一个目录）

```
packs\<name>\
  manifest.json     name / version / schema_version / rules[] / tables[] / agents[] / ops_lock
  schema.sql        只放业务表（CREATE TABLE / CREATE INDEX），列类型只允许 text|number|bool
  rules\*.json      规则数组（可拆多文件，manifest.rules 列顺序）
  agents\*.json     子体：spec（system/examples/template/decode）+ capability + bound_to + guard + lineage
  families\*.json   门控族（可选）
  ops.lock          算子指纹（装载时比对，不一致 → VERSION_MISMATCH）
```

装载链（服务启动 / 换包时）：

1. `load_pack()` 读 manifest、schema、rules、agents，校验 `ops.lock`；
2. `compile_rules_json()` 把规则编译成 **14 个 IR 节点**（条件 9 + 动作 5），编译失败 → `INVALID`，服务起不来；
3. `apply_pack_schema()` 执行 `schema.sql` 的建表语句，并把列登记进 `tables` 表（**这是我这次补的**：以前只建系统表，所以 medical/sci-camp 打开就没有业务表）；
4. `Runner` 持有 `repo`（SQLite）与 `pack`。

> 对前端的意义：**`/api/tables` 里出现的表，一定已经在库里建好**；没出现的表，`POST /api/records` 会返回 `TABLE_NOT_FOUND`。

---

## 3. 规则语义（前端不用实现，但要懂“为什么会这样”）

- 每条规则：`{id, priority, group, description, when, do}`。
- 解释器：**priority 升序**逐条尝试；**每轮只执行第一条命中**；命中后执行它的全部 `do`；字段写回是 **last-wins**（后写的覆盖先写的）。
- 一轮结束若没有任何字段变化 → 停止（`rounds=1, reason="no_change"` 是正常收敛，不是错误）。
- `when` 可用：`exists / missing / field(=,!=,<,<=,>,>=) / and / or / not / arith / calc(op)`；`do` 可用：`set / call / infer / if / foreach`。
- **null 语义**：写 `null` = “不落库”（等价于没写）；但 `""`（空串）是合法值，会和 `missing` 区分开——所以规则里判断“没填”通常写 `missing` 或 `eq null`，判断“填了空”才写 `eq ""`。
- 类型严格：`"<"` 不允许 text 与 number 混用，会抛 `EvalError: [INVALID] 比较 '<' 不允许 text 与 number 混用（不做隐式转换）`，整条记录 failed。**这是数据问题，不是引擎 bug**；UI 应把 `records[].error` 原样展示。

---

## 4. 数据层（UI 看到的一切都来自这四张表）

| 表 | 用途 | 关键列 |
|---|---|---|
| `tables` | 业务表登记 | `id, name, schema_json`（列名+类型） |
| `records` | 业务数据（宽表 JSON） | `id, table_id, data_json, updated_at` |
| `runs` | 一次运行 | `id, started_at, pack, status` |
| `steps` | 运行轨迹 | `run_id, seq, rule_id, action, detail_json, state_json` |

- 一条记录 = `records` 里一行，`data_json` 是“字段→值”的扁平 JSON；**没有列约束**，字段是否合法由规则/schema 决定。
- `steps.state_json` 是“执行完这条规则后的整行状态”，也就是 UI 的 `state_after`。
- 老底座 `/api/run` 返回里叫 `state`，新 UI 的 `js/run.js` 做了 `state_after` 别名——**这是唯一需要前端兼容的字段名差异**。

---

## 5. 运行生命周期

```
POST /api/run {table?: string, limit?: number}
  → 200 {run_id, table, status, elapsed, fired_rules[], records[], steps[]}
       records[]: {record_id, error, rounds, reason, state}
       steps[]:   {seq, rule_id, action, detail, state_after}   （steps 可能为空，见 §9）
GET /api/ui/steps → {run: {id, started_at, pack, status, records, rules, duration_ms} | null, steps: [...]}
```

- `status`: `completed` / `failed` / `running`。
- **`steps` 为空是数据决定的**：如果这行记录什么规则都没命中（比如字段已填满、且没有维护类规则），`steps=[]`、`rounds=1`、`reason="no_change"`。UI 不要显示成“运行失败”。
- `POST /api/run` 不传 `table` 时，后端会选“有记录最多的业务表”，而不是固定 `orders`（**这是我这次修的**）。

---

## 6. API 一览（实测响应样例）

| 方法 | 路径 | 返回（要点） |
|---|---|---|
| GET | `/api/health` | `{ok, engine, version, pack, port}`；`engine=false` 表示模型未连 |
| GET | `/api/manifest` | `{name, version, schema_version, rules[], tables[], agents[]}`（rules 是 id 列表） |
| GET | `/api/tables` | `[{id, schema:{columns:[{name,type}]}}]` |
| GET | `/api/records?table=` | `[{id, table_id, data:{...}}]` |
| POST | `/api/records` | body `{table, data}` → `{ok, table, id}`；表未登记 → `TABLE_NOT_FOUND` |
| POST | `/api/run` | 见 §5 |
| GET | `/api/ui/rules` | 编译后的 IR 列表（`when.type/args`、`do[].type`），给规则编辑器用 |
| GET | `/api/ui/agents` | 子体列表（capability、bound_to、lineage） |
| GET | `/api/ui/handshake` | 版本四方握手 + 引擎三态 + 降级说明 |
| GET | `/api/check` | `{ok, checks:[{n,name,ok,detail,hint,code}]}` 共 7 项 |
| GET | `/api/packs` | `{packs:[{name,version,path,tables,rules}], current}` |
| POST | `/api/pack/switch` | body `{"name":"medical"}` → `{ok, current}`；**字段名是 `name`，不是 `pack`** |
| POST | `/api/infer` | body `{capability, inputs:{...}}` → `{status:"ok", label, confidence, detail}`；弃权时 `{status:"abstain", label:null, detail:{reason,...}}`；引擎没起时 `{status:"unavailable", detail:{reason}}`（见 §8.1） |
| GET | `/api/models/status` | `{ok, stage, percent, message, provider, model:{status,...}}`（加载进度；`--no-engine` 时为 idle） |
| GET | `/api/providers` | **DLC 接口**：`{ok, current, providers:[{id,name,kind,builtin,status,live,model/base_url,description}]}` |
| GET | `/api/providers/status` | 当前提供者的实时状态：`{ok, current, status:{stage,percent,message,model_id}}` |
| POST | `/api/providers/warmup` | 预热引擎：后台拉起 llama-server 并加载母体，**立刻回包**（`{ok, current, engine:{stage,percent,message}}`）；进度看 `/api/models/status` |
| POST | `/api/providers/activate` | body `{"provider":"demo-upgrade"}` → `{ok, current, status}`；失败自动回滚并回 400 |
| GET | `/api/dlc` | DLC 扫描结果：`{ok, current, providers:[{id,status,reason,...}], dir}` |
| GET/POST | `/api/dlc/scan` | 重新扫描 `dlc\`（GET 也行，给面板刷新用） |
| POST | `/api/dlc/validate` | body `{"path":"dlc/demo-upgrade"}` 或 `{"manifest":{...}}` → 合格 200 `{ok:true,spec}`；不合格 **400** `{ok:false,error,message}` |
| POST | `/api/shutdown` | `{ok, stopping, port}`，随后进程退出 |

---

## 7. 错误语义

- 统一错误体：`{ok:false, error:"<CODE>", message:"..."}`；HTTP 400（参数/校验）、404（资源不存在）、500（内部异常）。
- 主要 code：`NOT_FOUND`、`INVALID`、`VERSION_MISMATCH`、`TABLE_NOT_FOUND`、`PACK_NOT_FOUND`、`UNAVAILABLE`。
- 单条记录失败不会让整个 run 崩：`records[].error` 带 `"EvalError: [INVALID] ..."`，其他记录照跑，`status` 仍是 `completed`。

---

## 8. 引擎与能力（infer）

- 能力由 `capabilities.json` 声明，当前三个：`classify`（输出 `label/confidence`）、`summarize`（输出 `text`）、`extract`（输出字段对象）。
- 三态：`ok` / `unavailable`（模型没起）/ `abstain`（模型自己说拿不准，`decode` 里配置）。
- 规则里 `infer` 遇到 `unavailable` → **skip 并记 trace**，不阻塞；遇到 `abstain` → 同上。
- 引擎握手在 `handshake.engine`，`status ∈ {ok, unavailable, degraded}`，`detail` 里有降级说明，UI 原样展示即可。

### 8.1 置信度与弃权（2.0.4 起，契约 1.0.2）

这条是给“问一句”和脚本用的，规则引擎不受影响。

- **置信度不再由模型自报**：2.0.3 及以前提示词里带一行 `{"label": ..., "confidence": 0.8}` 示例，0.8B 会照抄，于是“问一句”永远 0.9。现在提示词里没有 confidence，`label` 也不再把首选项当示例摆在最前（KI-001）。
- 置信度取 `logprobs`：请求带 `logprobs:true` + `top_logprobs`（默认 5），把输出 token 的概率按 JSON 键还原。优先算**候选内份额**（`confidence_basis="label_share"`，即“在候选里有多大的相对把握”）；候选里只冒出这一个标签（没有对照，份额恒为 1.0 是假满分）时退回标签 token 的联合概率（`label_tokens`），再退回整段输出的几何平均（`content_tokens`）。
- `detail` 里会带：`confidence_source`（`logprobs` / `self_report` / `none`）、`confidence_basis`（`label_share` / `label_tokens` / `content_tokens`）、`confidence_detail`（`label_prob`、`label_share`、`content_geom_mean`、`n_tokens`）、`confidence_threshold`。前端照常渲染 `confidence`，想解释来源就读 `detail`。
- 弃权（`abstain`）的四种原因，都能在 `detail.reason` 里看到：
  1. `empty input`——输入为空/纯空白，**不发请求**，也**没有 `elapsed_ms`**；
  2. `unparsable content`——模型没给出可解析的 JSON；
  3. `model abstained`——模型把 `label` 写成 `null`（新提示词允许它这么干）；
  4. `confidence X below threshold Y`——置信度低于阈值，`detail.candidate_label` 是它本来想给的那个标签。
- 阈值来源：`params.confidence_threshold`（服务端会从子体 `guard.confidence_threshold` 注入）> 默认 `0.45`。**低于阈值不再返回 `ok`**，因为 0.7 的 `confidence_threshold` 在 2.0.3 里形同虚设。
- 阈值为什么是 0.45：0.7 是给“模型自报数字”标定的；改成实测概率后，0.8B 的**绝对**标签概率只有 0.4~0.6（长 JSON 模板摊薄），套 0.7 会把正确答案全部弃权。0.45 约为五分类随机基线（0.2）的 2.25 倍，实测正例份额 0.53~0.96、负例 0.44~0.63。sci-camp 三个子体的 `guard.confidence_threshold` 已同步改为 0.45（内容层可调，不必改代码）。
- 服务端还顺手修了一处：老 `llama-server` 构建不认 `logprobs` 时自动降级重试一次（`logprobs_ok` 置 False），不会把整个 infer 打挂。
- `extract` 能力现在会把**全部字段**放进 `detail.fields`（例如 `{"claim": "...", "kind": "机制"}`），`label` 仍是 `decode.field` 指定的那个字段值（A7）。提示词对 `extract` 单独一段（键名与示例一致），不再把多字段子体压成单键输出（KI-004）。
- 空输入的短路在 HTTP 层也有一道（`AppState.infer`）：模型未加载或 `--no-engine` 时，空输入回 `abstain` 而不是 `unavailable`，也不会白触发一次模型加载。

### 8.2 单进程壳与 DLC 接口（2.1.0 起，契约 1.0.3）

**为什么改**：2.0.x 里"A 进程 + `MixAI-Engine.exe` + 命名管道"把一件小事——"现在用哪个模型"——
切成了三层壳：A 的健康状态、B 的引擎状态、管道的连接状态，任何一层掉了，界面只能显示一句
"engine unavailable"，而且 `adapter.py` 与 `web/mock/*.json` 两份形状会各自漂移。2.1.0 把这三层压成一个
`ProviderManager`，跑在 HTTP 进程里。

**结构**

```
app.AppState
  └─ ProviderManager（engine/manager.py）
       ├─ builtin    ── LlamaBackedProvider ── engine/llama.py ── llama-server 子进程
       ├─ dlc:<id>   ── DlcProvider(llama_cpp)  ── 同上，换 model/context/threads/提示词
       └─ dlc:<id>   ── DlcProvider(openai_http) ── 直接 HTTP 调 OpenAI 兼容端点
```

- **语义只有一份**：不管本地还是远端，解析 JSON、挑 label、算置信度、按阈值弃权，全部走
  `engine/llama.py` 的 `build_messages()` + `interpret_payload()`。换提供者只换"谁在翻译"，不换"怎么判"。
- **界面形状只有一份**：`ui_shapes.py`（旧 `adapter.py` 合并进来），`/api/ui/*` 的顶层键与 2.0.4 逐键相同。
  `handshake` 多一个 `provider` 段（`{id,kind,model,status}`），老前端忽略它即可。
- **旧的 A/B 壳已删**：`server.py`、`client.py`、`supervisor.py`、`rpc/`、`adapter.py` 现在是 700B 的"路标模块"，
  `import` 会立刻 `raise ImportError("…已在 FCR2.0.2 起删除，改用 …")`，并写明新位置。

**DLC = 一个纯数据目录**（`dlc\<id>\dlc.json`，格式见 `dlc\README.md`）

| 字段 | 必填 | 说明 |
|---|---|---|
| `dlc_version` | ✔ | 固定 `"1.0"`；未来加字段时升这个，不升 core |
| `id` / `name` | ✔ | id 允许 `[A-Za-z0-9][A-Za-z0-9_.-]*`，不能叫 `builtin` |
| `kind` | ✔ | `llama_cpp`（自带 GGUF）或 `openai_http`（兼容端点） |
| `model` | llama_cpp | 相对包根的 GGUF 路径；越界 / 不存在都会被拒 |
| `base_url` / `api_key` | openai_http | 端点是 http(s) 才认 |
| `context` / `sessions` / `threads` / `gpu_layers` | | 覆盖默认（4096 / 4 / 8 / 0） |
| `max_tokens` / `timeout_s` | | 单次输出预算与请求超时 |
| `capabilities` | | 这个包自认为会哪几种（classify/extract/...），只作展示 |
| `prompts` | | 按能力覆盖提示词（例如把 classify 换成更严的"判断不了写 null"） |
| `requires` | | `{"core":">=2.1.0","contract":">=1.0.3"}`，不满足则 `incompatible` |
| `sha256` | | 模型指纹，**激活时才校验**（扫描不读 800MB 字节） |
| `grammar` / `json_schema` | | 结构化输出约束：`grammar` 是 llama.cpp GBNF，`json_schema` 走 `response_format`；两者都写时 **grammar 优先**（实测 `response_format` 会盖掉 grammar） |
| `model_url` | | `llama_cpp` 的模型不在包内时，`python -m mixai.dlc.pull <id>` 按它下载：断点续传 + sha256 校验，默认不覆盖已有文件 |

- **扫描不读模型字节**：`/api/dlc/scan` 只做清单校验 + 文件存在性，925MB 的 GGUF 零 IO，可以随时调。
- **激活是"停旧→起新→失败回滚"**：`/api/providers/activate` 先停当前 `llama-server`，再用目标模型拉一个；
  新提供者起不来（权重坏、端口占用、端点 404）会自动切回原来的，并把原因回给前端。
  切换写进 `data\engine.json`，下次启动优先用它。
- **一次只能用一个**：没有"多模型同时在线"。要并行就跑两个服务（不同 `--port` + 不同 `--data-dir`）。
- **DLC 不许带代码**：只有 `dlc.json` 里的声明会被读；`dlc\` 下的 `.py` / `.ps1` 不会被执行。
- **约束不可用会降级，不会报错**：服务端拒 `grammar` / `json_schema` / `logprobs`（HTTP 400/422）时逐级丢掉重试，
  日志写 `llama-server 拒绝 X（HTTP 400），已降级重试`，这次推理照常返回（可能降为自报置信度或纯 json_object）。

**代价（写清楚，免得以后惊讶）**

- 母体进程和 HTTP 进程同生共死：HTTP 崩了，`llama-server` 跟着停（由 `atexit`/`shutdown` 兜）。
- 换提供者期间（5–30 秒）`infer` 会等 `_wait_ready`，`/api/health.engine` 会是 `false`，这是预期的。
- `extract` 仍然只保证 `detail.fields` 里有示例声明的字段；远端端点如果返回别的字段名，按原样透传。

---

## 9. 前端可以依赖 / 不要依赖

**可以依赖**

- 上述 API 的字段名与语义；`manifest` 的 `rules` 一定是“已编译通过”的规则 id。
- `records[].state` / `steps[].state_after` 是“执行后的完整字段集”，可能包含 schema 之外的键（规则写的）。
- `tables[].schema.columns` 与 `schema.sql` 一致（含 `quality` 这类后加的列）。
- `pack/switch` 之后 `health.pack` 立即变化。

**不要依赖**

- `steps` 一定非空（见 §5）。
- `run_id` 的格式/长度（当作不透明字符串）。
- 记录顺序（`records` 按插入序，但没有承诺）。
- `detail` 里 `state` 的旧字段名（新代码统一 `state_after`，老接口兼容层只在前端 `run.js` 里做了一次）。

---

## 10. 已知缺口（不用你修，但会看到）

1. 没有“写规则”的 API：规则只能改 `packs\*` 文件后重启/换包；新工坊走“导出 zip + 手工覆盖 + 重启”。
   —— 2.0.3 已补 `POST /api/rules`（见文末），这条只剩“改完要重载包”的半句。
2. `GET /api/run` 不是接口（404 正常），运行只能用 `POST /api/run`；历史回放走 `GET /api/ui/steps`。
3. 运行面板顶部 `pack —` 是前端取值问题（`health.pack` 有值）；`当前记录 state` 重复展示同一段文字也是前端拼装问题——这两处按“UI 交给审美 agent”的约定我没动。
   —— 2.0.3 已修：`run.js` 里 pack 名三级回退（`run.pack` → `health.pack` → manifest），`state`/`state_after` 也做了别名补齐。
4. 空串 `""` 与 `null` 语义不同（见 §3），规则作者容易混；前端展示时建议把 `""` 显示为“空”，把缺键显示为“未填”。

---

## 11. 我这两轮改过的后端点（供你判断兼容性）

1. `Runner.__init__` 里自动 `apply_pack_schema()`：以前 pack 的业务表不会建，导致 `TABLE_NOT_FOUND`；现在任何 pack 装载即建表。
2. `GET /api/health` 的 `pack` 改为“实际加载的包”，不再报 settings 默认包。
3. `POST /api/run` 无 `table` 时选“记录最多的业务表”，不再固定 `orders`。
4. `POST /api/records` 写入前按 schema 把 number/bool 列的 `""` 归一为 `null`（避免 `<` 比较 text/number 报错）。

---

## 12. 一句话给 UI

“你只管把 `state`/`state_after` 里的字段渲染出来；空数组、`unavailable`、单条 `EvalError` 都是正常态，不要当故障页。”

## POST /api/rules（2026-12-04 新增）

写回一个规则文件，给"工坊保存"用；后端不建草稿库，草稿仍在前端 localStorage。

```
POST /api/rules
{"file":"rules/02_red_flags.json","rules":[ ... ]}
→ {"ok":true,"file":"rules/02_red_flags.json","count":41,"backup":"rules\\_history\\20261204-225423-02_red_flags.json"}
```

四道闸：

1. `file` 必须是 `rules/<name>.json`，且出现在 `manifest.rules` 里（`NOT_IN_MANIFEST`）；
2. `rules` 必须是非空数组，先过 `compile_rules_json`（`COMPILE_ERROR`，带中文原因）；
3. 目标路径必须在包目录内（`FORBIDDEN`）；
4. 写前把旧文件复制到 `rules\_history\<时间戳>-<文件名>`，再临时文件 `replace` 原子替换。

不重启也能生效：`Robot` 每次 `POST /api/run` 用的是内存里已装载的规则，改完规则需要**重载包**（换包再换回，或重启服务）。

### 8.3 角色层与四档（2.2.0 起）

- **路由在角色层，不在引擎层**：`src/mixai/pipeline.py` 读 `packs/<pack>/modes.json`，把"档位 → 步骤（stage/agent/capability/provider）"装配成一次判断；`ProviderManager` 只认 provider id，不认识 stage。
- **多常驻**：`ProviderManager` 同时保有"默认提供者 + 若干常驻者"；`ensure_resident(id)` 只起不杀、`release(id)` 显式回收、`activate(id)` 只改默认者。常驻上限默认 2（0.8B + 4B 已 5.97 GB）。`engine.json` 为 `{schema:2, default, residents}`，旧 `{provider}` 自动迁移。
- **四档**：`fast`（0.8B filter）/ `quality`（4B translate）/ `mixed`（先筛后译）/ `cascade`（先筛、低分或"因果/机制"再升级）。**cascade 默认不启用**——20 条工程自检集上 fast 的错多带 0.8–0.96 高置信度，阈值抓不到；quality 的 acc_ok 0.714 vs fast 0.438。
- **批量**：`python -m mixai.cli.batch --in in.jsonl --out out.jsonl --mode quality`，按 id 对齐、`--resume` 断点、每行带 `mode/tier_used/steps/confidence_source`。
- **两条自愈**：`--idle-unload` 秒数到点释放非默认常驻者；提供者"stage=ready 但探活失败"时 infer 前重启一次。Job Object 保证父进程被强杀时子进程一并消失。
### 8.4 输出链与标签词典（2.3.0 起）

- **输出链**：`src/mixai/output.py` 只读 `runs/steps/last_report`，组装「判定记录 v1」；数据层只存 `verdict_code`，中文文案在视图层。三条红线：只整形不改义、同源、只增不改（幂等导出）。
- **三个出口**：`/api/ui/steps.record`、`python -m mixai.cli.record --format json|jsonl|md`、报告导出，共用同一份 record。
- **标签词典**：`packs/<pack>/labels.json` 声明标签含义与边界例子；`pack/loader.py` 对声明 `decode.labels_from` 的子体编译成 `choices` + 提示词片段，缺失时回退子体自带词表。
- **实测**：quality 档 `acc_ok` 0.714 → 0.800（20 条工程自检集），应弃权召回保持 1.0。
### 8.5 2.4.0 增补：词典 examples 与 bound_to 校验

- `labels.json` 的 `examples` 也编译进提示词（`- 性能：定义。（例：…；…）`）：140 条评测上 quality acc_ok 0.908 → 0.941。
- `pipeline._binding_mismatch()`：比对 `bound_to.base` 与提供者模型 id/文件名主干；默认 warning，`modes.json` 的 `strict_binding: true` 或 `MIXAI_STRICT_BINDING=1` 时错配 abstain（`binding_enforced`）。
- 评测集：`验收\标注集-140.jsonl`（20 旧 + 120 新），规范 `验收\标注规范-v1.md`。cascade 仍关闭（数据见 本次改动-FCR2.0.5.md）。
### 8.6 2.5.0 增补：文档入口（读文档）

- 接口层新增 `读文档` 面板（侧栏 02）与 5 个 `/api/docs/*` 端点；新增 `src/mixai/docs.py`。
- 链路：上传（base64）→ 本地解析（PDF: pypdf；DOCX: zip+XML；TXT/MD 直读）→ 分块（≤1100 字、≤8 块）→ `ProviderManager.infer(capability="extract")` 逐块抽 12 个字段候选 `{value, quote, page}`（quote 必须逐字出现在该块，否则丢弃）→ 人确认 → `POST /api/records` 写 `cases` → `POST /api/run` 走既有 87 条规则。
- 判定链未改：模型只出字段候选；verdict 只来自规则。未改 engine / pipeline / runner / rules / ui_shapes 的形状。
- 附带依赖：`runtime\python\Lib\site-packages\pypdf`（6.21.4，纯 Python，BSD 许可）。