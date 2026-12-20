# DLC 怎么写（v1.0）

DLC 是给**更大尺寸 Qwen 模型**（或外部 OpenAI 兼容服务）预留的升级位：它不改内核契约，
只替换「把自然语言翻译成标签语言」的那一环。一个 DLC 就是**一个文件夹 + 一份 `dlc.json`**，
**纯数据、不含任何可执行代码**。

```
支撑包体\
  dlc\
    README.md              ← 本文件（给人看，不会被当成 DLC）
    demo-upgrade\
      dlc.json             ← 清单，唯一的必需文件
  models\
    qwen3.5-0.8b-Q8_0.gguf ← DLC 自带或复用主模型的 GGUF
```

- 目录名建议与 `id` 一致；以 `.` 开头的目录会被扫描忽略。
- 没有 `dlc.json` 的子目录会被静默跳过（可以放说明、放权重）。
- 扫描只读清单、只看文件是否存在，**不读模型内容、不算哈希**。

---

## 最小示例（自带 GGUF）

`dlc\demo-upgrade\dlc.json`：

```json
{
  "dlc_version": "1.0",
  "id": "demo-upgrade",
  "name": "示例升级包（占位）",
  "description": "演示 DLC 机制：复用主模型权重，只缩小输出预算并替换 classify 提示词。",
  "kind": "llama_cpp",
  "model": "models/qwen3.5-0.8b-Q8_0.gguf",
  "context": 16384,
  "sessions": 4,
  "threads": 8,
  "gpu_layers": 0,
  "limits": {"max_tokens": 256, "timeout_s": 180, "max_input_chars": 20000},
  "capabilities": ["classify", "extract"],
  "prompts": {
    "classify": "你是科研论断分类器。只输出一个 JSON 对象，键名固定为 label。"
  },
  "requires": {"core": ">=2.1.0", "contract": ">=1.0.3"}
}
```

换成真正的 4B / 9B 包，只需要把 `model` 指到自己的 GGUF，按显存调 `context` / `gpu_layers`。

## 外部服务示例（不占本地显存）
<!-- 下面字段与拉取说明见文末 -->

```json
{
  "dlc_version": "1.0",
  "id": "qwen-api",
  "name": "Qwen（本地 Ollama）",
  "kind": "openai_http",
  "base_url": "http://127.0.0.1:11434/v1",
  "api_key": "ollama",
  "capabilities": ["classify", "extract", "score"],
  "limits": {"max_tokens": 512, "timeout_s": 120}
}
```

---

## 现成例子：`qwen4b`（4B 模型）

本包带了一份可直接用的 4B 清单 `dlc\qwen4b\dlc.json`（Qwen3.5-4B Q4_K_M，约 2.8GB，`sha256 217002fa…`）：

```bat
runtime\python\python.exe -m mixai.dlc.pull dlc\qwen4b\dlc.json --root .
```

- 权重不随包发；下完即校验，`.part` 中途保留，断点续传；
- 读超时 / 连接重置 / 5xx 会自动重试（最多 8 次，退避 2–20 秒），每次从 `.part` 续传；
- 下完在「诊断 → 模型提供者」切到 `qwen4b`，或 `POST /api/providers/activate {"provider":"qwen4b"}`；
- 不想用就切回 `builtin`（0.8B）。两者共用同一套子体 / 标签白名单 / grammar，**切模型不改包**。
## 字段表

| 字段 | 必填 | 类型 | 默认 | 说明 |
|---|---|---|---|---|
| `dlc_version` | ✅ | 字符串 | — | 只认 `"1.0"`；写 `2.0`/`1`/缺失都会拒绝 |
| `id` | ✅ | 字符串 | — | `^[a-z0-9][a-z0-9_.-]*$`；不能叫 `builtin` |
| `name` | ✅ | 字符串 | — | 给用户看的名称 |
| `description` |  | 字符串 | `""` | 一句话说明，显示在提供者列表里 |
| `kind` | ✅ | 字符串 | — | `llama_cpp` 或 `openai_http` |
| `model` | kind=`llama_cpp` 时✅ | 字符串 | — | GGUF 路径，**相对支撑包体**；必须落在支撑包体内且文件存在。绝对路径也可以，但同样不能越界 |
| `base_url` | kind=`openai_http` 时✅ | 字符串 | — | 必须以 `http://` 或 `https://` 开头，如 `http://127.0.0.1:11434/v1` |
| `api_key` |  | 字符串 | `null` | 需要鉴权的服务才填；会原样随清单保存 |
| `context` |  | 整数 | `16384` | 上下文长度，必须 ≥ 1 |
| `sessions` |  | 整数 | `4` | 并行会话槽位，必须 ≥ 1 |
| `threads` |  | 整数 | `8` | CPU 线程数，必须 ≥ 1 |
| `gpu_layers` |  | 整数 | `0` | 卸载到 GPU 的层数，`0` = 纯 CPU，必须 ≥ 0 |
| `limits.max_tokens` |  | 整数 | `1024` | 单次输出预算，必须 ≥ 1 |
| `limits.timeout_s` |  | 数字 | `180` | 单次推理超时（秒），必须 > 0 |
| `limits.max_input_chars` |  | 整数 | `20000` | 输入字符上限，必须 ≥ 1 |
| `capabilities` |  | 字符串数组 | 五能力全集 | `classify` / `extract` / `score` / `rank` / `generate` 的子集，重复项自动去重 |
| `prompts` |  | 对象 | `{}` | 按能力名覆盖系统提示词文本；键必须是上面五个能力之一，值必须非空 |
| `requires` |  | 对象 | `{}` | 只允许键 `core` / `contract`，值形如 `">=2.1.0"` |
| `sha256` |  | 字符串 | `null` | 模型文件的 64 位十六进制摘要；扫描时**只存不校验**，由装载/激活流程核对 |
| `grammar` |  | 字符串 | `null` | llama.cpp GBNF 文法，最硬的结构约束；与 `json_schema` 同写时 grammar 优先 |
| `json_schema` |  | 对象 | `null` | 结构化输出用的 JSON Schema（走 `response_format`），服务端不认时降级成 `json_object` |
| `model_url` |  | 字符串 | `null` | `llama_cpp` 的模型不在包内时，`pull` 按它下载；http(s) 才认 |

- 未知字段会被忽略（向前兼容），但拼错的字段不会报错——写完对着上表核一遍。
- `kind=llama_cpp` 时即使写了 `base_url` 也会被忽略（本地进程由壳自己拉起）。
- `limits` 里没写的键各自取默认值，不会整块被丢弃。

---

## 模型获取（可选：`model_url` + pull）

大模型不随包发时，在清单里写 `model_url`，然后：

```bat
runtime\python\python.exe -m mixai.dlc.pull demo-upgrade
```

- 目标已存在且大小对得上：直接跳过（`--force` 才覆盖）；
- 半截文件（`.part`）按 Range 续传，服务端不支持 Range 就整段重下；
- 有 `sha256` 就逐块校验，对不上会删掉 `.part` 并报 `SHA256_MISMATCH`；
- 只认 `http://` / `https://`，不跟随到别的协议的跳转。
## 错误码与常见改法

清单不合格时不会静默失败：`/api/providers` 会把该条目标成 `failed`，
`reason` 就是下面这些中文说明；`status=incompatible` 表示清单本身没问题、只是当前版本不满足 `requires`。

| code | 含义 | 常见原因 | 怎么改 |
|---|---|---|---|
| `BAD_JSON` | 读不了/不是 JSON | 少逗号、尾逗号、注释、中文引号、UTF-16 编码 | 用严格 JSON；本文件不能写 `//` 注释 |
| `BAD_VERSION` | 版本不对 | 写成了 `"2.0"`、数字 `1.0`、或整个字段漏了 | 改成字符串 `"1.0"` |
| `BAD_FIELD` | 某字段不合法 | id 有大写/空格、kind 拼错、数字给了字符串或 0、`capabilities` 含 `vision`、`prompts` 键不对、`model` 越界 | 看 `reason` 里点名的字段与实际值 |
| `MODEL_MISSING` | 模型文件不存在 | `model` 路径写错，或权重没拷进 `models\` | 按 `reason` 里的绝对路径放文件 |
| `NO_BASE_URL` | 外部服务没地址 | `kind=openai_http` 但没写 `base_url` | 补 `http://` 开头的地址 |
| `INCOMPATIBLE` | 版本要求不满足 | `requires.core` 高于当前核心版本 | 升级程序，或下调 `requires` |

补充规则：

- 数字必须是真整数：`"8"`、`8.5`、`true` 都不行（`timeout_s` 允许小数）。
- `model` 解析后必须仍在支撑包体内；`..\..\some.gguf` 这类越界路径会被拒绝。
- `sha256` 只接受 64 位十六进制；大小写不敏感，统一存小写。**校验发生在激活阶段，扫描时不做**（不读 925MB 文件）。

---

## `requires` 的版本比较

- 只做 `>=` 比较：`">=2.1.0"`；也接受裸版本 `"2.1.0"`（等价于 `>=2.1.0`）。
- 分段按数字比较，右侧补 0：`2.1` 与 `2.1.0` 相等。
- `~>`、`==`、`>`、`^` 等写法**一律算解析失败 → 视为不满足**。
- 不满足时 DLC 仍会被列出（`status=incompatible`），只是不能激活；原因写进 `reason`。

---

## 安全边界

DLC 是纯数据，壳不 import、不 eval 任何 DLC 内容：

- 没有 `hooks`、没有自定义 Python、没有第三方依赖；
- `prompts` 只覆盖系统提示词文本，输出仍走内核既有的解析 / 白名单 / 置信度 / 阈值链路；
- `api_key` 会随清单以明文保存，别把不该落盘的密钥写进来。

---

## 自检

在支撑包体根目录执行（把 `runtime\python\python.exe` 换成实际路径）：

```powershell
.\runtime\python\python.exe -B -c "import sys, json; sys.path.insert(0, 'src'); from mixai.dlc import scan; print(json.dumps(scan('.', core_version='2.1.0', contract_version='1.0.3'), ensure_ascii=False, indent=2))"
```

看到自己那条 `status` 为 `dlc_ready` 就说明清单合法；否则照 `reason` 改。
`demo-upgrade` 是占位示例（复用主模型、只改输出预算和提示词），可以整目录删掉。
