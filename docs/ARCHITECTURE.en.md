# Architecture and Mechanisms (MixAI 2.0 / FCR 2.0)
> English translation of [docs/ARCHITECTURE.md](ARCHITECTURE.md) (v2.5.0). The Chinese original prevails if wording differs.

> Audience: people who want to build a frontend, write rules, or do secondary development based on this repository.
> Purpose: know—without reading all the source code—**what the backend guarantees, what it does not guarantee, how to read each field, and when a value will be empty**.
> Version: see `version.json` for core / contract / schema / engine (single-process shell + DLC interface).
> Location: repository root (source in `src/mixai`, content packs in `packs/`).

---

## 0. In One Sentence

The backend is a **deterministic rule engine + an optional local small model**: rules run in priority order, and each matching rule modifies fields in a record; the model is responsible only for “providing labels/summaries”, and if it cannot, it skips (skip) without blocking the rule chain. The `state` the frontend sees is simply the latest JSON for this record.

---

## 1. Runtime Structure

```
启动 MixAI2.0.cmd → 支撑包体\启动.cmd → bootstrap.ps1
  └─ runtime\python\pythonw.exe -m mixai --pack-name <包> [--port 8765] [--no-engine]
       ├─ HTTP server (default 127.0.0.1:8765; if the port is occupied it advances to the next)
       │    ├─ Static files: ..\界面\index.html (7 panels) + /api/*
       │    └─ API: /api/* (all in the same process)
       ├─ SQLite: data\packs\<包>.db (one database per pack)
       └─ Engine (optional, hosted in the same process): ProviderManager → tools\llama\llama-server.exe
```

Since 2.1.0 this has been a **single-process shell**: there is no `MixAI-Engine.exe`, no named pipe, and no `launcher.html` launchpad.
The HTTP process directly holds `ProviderManager`, which decides “which provider is currently in use” and starts the
`llama-server` child process on the first inference (loading weights into memory takes about 5–30 seconds; during this time `infer` waits and does not report `model not running`).

- **Static assets and API are same-origin**: all frontend `fetch('/api/...')` calls require neither cross-origin access nor a token.
- **One process, one pack**: `/api/pack/switch` can switch packs within the process, but it reloads rules and the database (the frontend must refetch manifest/tables/records).
- **`--no-engine`**: rules only; `infer` is always `unavailable`; the UI should show this as “rules available, AI unavailable” and must not treat it as an error.
- **Switching models**: edit `dlc\<id>\dlc.json` or call `/api/providers/activate`; neither rules nor the UI need changes (see §8.2).

---

## 2. Pack Contract (pack = one directory)

```
packs\<name>\
  manifest.json     name / version / schema_version / rules[] / tables[] / agents[] / ops_lock
  schema.sql        business tables only (CREATE TABLE / CREATE INDEX); column types may only be text|number|bool
  rules\*.json      rule array (may be split across multiple files; manifest.rules sets the order)
  agents\*.json     sub-agents: spec (system/examples/template/decode) + capability + bound_to + guard + lineage
  families\*.json   gating families (optional)
  ops.lock          operator fingerprint (compared at load; mismatch → VERSION_MISMATCH)
```

Loading chain (on service startup / pack switch):

1. `load_pack()` reads the manifest, schema, rules, and agents, and validates `ops.lock`;
2. `compile_rules_json()` compiles the rules into **14 IR nodes** (9 condition nodes + 5 action nodes); compile failure → `INVALID`, and the service cannot start;
3. `apply_pack_schema()` executes the CREATE TABLE statements in `schema.sql` and registers the columns in the `tables` table (**this is one I added in this pass**: previously only system tables were created, so opening medical/sci-camp showed no business tables);
4. `Runner` holds `repo` (SQLite) and `pack`.

> Significance for the frontend: **every table that appears in `/api/tables` has already been created in the database**; for a table that does not appear there, `POST /api/records` returns `TABLE_NOT_FOUND`.

---

## 3. Rule Semantics (the frontend need not implement them, but should understand “why this happens”)

- Each rule: `{id, priority, group, description, when, do}`.
- Interpreter: tries rules one by one in **ascending priority**; **executes only the first matching rule per round**; once a rule matches, executes all its `do` actions; field writes are **last-wins** (later writes overwrite earlier ones).
- If a round ends with no field changes → stop (`rounds=1, reason="no_change"` is normal convergence, not an error).
- `when` supports: `exists / missing / field(=,!=,<,<=,>,>=) / and / or / not / arith / calc(op)`; `do` supports: `set / call / infer / if / foreach`.
- **null semantics**: writing `null` = “not persisted to the database” (equivalent to not writing); but `""` (empty string) is a valid value and is distinguished from `missing`—so, in rules, to test “not filled in” you usually write `missing` or `eq null`, and only to test “filled with an empty value” do you write `eq ""`.
- Types are strict: `"<"` does not allow mixing text and number and raises `EvalError: [INVALID] 比较 '<' 不允许 text 与 number 混用（不做隐式转换）`, failing the entire record. **This is a data problem, not an engine bug**; the UI should display `records[].error` verbatim.

---

## 4. Data Layer (everything the UI sees comes from these four tables)

| Table | Purpose | Key columns |
|---|---|---|
| `tables` | Business table registry | `id, name, schema_json` (column names + types) |
| `records` | Business data (wide-table JSON) | `id, table_id, data_json, updated_at` |
| `runs` | One run | `id, started_at, pack, status` |
| `steps` | Run trace | `run_id, seq, rule_id, action, detail_json, state_json` |

- A record = one row in `records`; `data_json` is a flat JSON object of “field → value”; **there is no column constraint**; whether a field is valid is determined by rules/schema.
- `steps.state_json` is “the entire row's state after executing this rule”, which is the UI's `state_after`.
- The legacy backend's `/api/run` response calls it `state`; the new UI's `js/run.js` provides a `state_after` alias—**this is the only field-name difference the frontend needs to accommodate**.

---

## 5. Run Lifecycle

```
POST /api/run {table?: string, limit?: number}
  → 200 {run_id, table, status, elapsed, fired_rules[], records[], steps[]}
       records[]: {record_id, error, rounds, reason, state}
       steps[]:   {seq, rule_id, action, detail, state_after}   (steps may be empty; see §9)
GET /api/ui/steps → {run: {id, started_at, pack, status, records, rules, duration_ms} | null, steps: [...]}
```

- `status`: `completed` / `failed` / `running`.
- **An empty `steps` is determined by the data**: if no rule matches this row at all (for example, the fields are already filled and there are no maintenance rules), then `steps=[]`, `rounds=1`, and `reason="no_change"`. The UI must not show this as “run failed”.
- When `POST /api/run` is called without `table`, the backend selects “the business table with the most records”, rather than a fixed `orders` (**this is one I fixed in this pass**).

---

## 6. API Overview (measured response examples)

| Method | Path | Response (key points) |
|---|---|---|
| GET | `/api/health` | `{ok, engine, version, pack, port}`; `engine=false` means the model is not connected |
| GET | `/api/manifest` | `{name, version, schema_version, rules[], tables[], agents[]}` (`rules` is a list of ids) |
| GET | `/api/tables` | `[{id, schema:{columns:[{name,type}]}}]` |
| GET | `/api/records?table=` | `[{id, table_id, data:{...}}]` |
| POST | `/api/records` | body `{table, data}` → `{ok, table, id}`; unregistered table → `TABLE_NOT_FOUND` |
| POST | `/api/run` | see §5 |
| GET | `/api/ui/rules` | compiled IR list (`when.type/args`, `do[].type`), for the rule editor |
| GET | `/api/ui/agents` | list of sub-agents (capability, bound_to, lineage) |
| GET | `/api/ui/handshake` | four-way version handshake + three engine states + degradation explanation |
| GET | `/api/check` | `{ok, checks:[{n,name,ok,detail,hint,code}]}`, 7 items in total |
| GET | `/api/packs` | `{packs:[{name,version,path,tables,rules}], current}` |
| POST | `/api/pack/switch` | body `{"name":"medical"}` → `{ok, current}`; **the field name is `name`, not `pack`** |
| POST | `/api/infer` | body `{capability, inputs:{...}}` → `{status:"ok", label, confidence, detail}`; on abstention `{status:"abstain", label:null, detail:{reason,...}}`; when the engine is not up, `{status:"unavailable", detail:{reason}}` (see §8.1) |
| GET | `/api/models/status` | `{ok, stage, percent, message, provider, model:{status,...}}` (loading progress; idle under `--no-engine`) |
| GET | `/api/providers` | **DLC interface**: `{ok, current, providers:[{id,name,kind,builtin,status,live,model/base_url,description}]}` |
| GET | `/api/providers/status` | real-time status of the current provider: `{ok, current, status:{stage,percent,message,model_id}}` |
| POST | `/api/providers/warmup` | warm up the engine: start `llama-server` in the background and load the base model, **returning immediately** (`{ok, current, engine:{stage,percent,message}}`); poll `/api/models/status` for progress |
| POST | `/api/providers/activate` | body `{"provider":"demo-upgrade"}` → `{ok, current, status}`; on failure, automatically rolls back and returns 400 |
| GET | `/api/dlc` | DLC scan result: `{ok, current, providers:[{id,status,reason,...}], dir}` |
| GET/POST | `/api/dlc/scan` | rescan `dlc\` (GET also works, for panel refresh) |
| POST | `/api/dlc/validate` | body `{"path":"dlc/demo-upgrade"}` or `{"manifest":{...}}` → valid: 200 `{ok:true,spec}`; invalid: **400** `{ok:false,error,message}` |
| POST | `/api/shutdown` | `{ok, stopping, port}`, after which the process exits |

---

## 7. Error Semantics

- Uniform error body: `{ok:false, error:"<CODE>", message:"..."}`; HTTP 400 (parameters/validation), 404 (resource not found), 500 (internal exception).
- Main codes: `NOT_FOUND`, `INVALID`, `VERSION_MISMATCH`, `TABLE_NOT_FOUND`, `PACK_NOT_FOUND`, `UNAVAILABLE`.
- A single record failure does not crash the entire run: `records[].error` contains `"EvalError: [INVALID] ..."`, the other records continue to run, and `status` remains `completed`.

---

## 8. Engine and Capabilities (infer)

- Capabilities are declared in `capabilities.json`; there are currently three: `classify` (outputs `label/confidence`), `summarize` (outputs `text`), and `extract` (outputs an object of fields).
- Three states: `ok` / `unavailable` (model not started) / `abstain` (the model itself says it is unsure; configured in `decode`).
- In a rule, when `infer` encounters `unavailable` → **skip and write a trace**, without blocking; the same applies when it encounters `abstain`.
- The engine handshake is at `handshake.engine`, with `status ∈ {ok, unavailable, degraded}`, and a degradation explanation in `detail`; the UI can display it as-is.

### 8.1 Confidence and Abstention (since 2.0.4, contract 1.0.2)

This section is for the “Ask” panel and scripts; the rule engine is unaffected.

- **Confidence is no longer self-reported by the model**: in 2.0.3 and earlier, the prompt included a line of example `{"label": ..., "confidence": 0.8}`, which 0.8B would copy verbatim, so “Ask” always returned 0.9. The prompt now contains no confidence, and `label` no longer puts the first option at the front as an example (KI-001).
- Confidence is taken from `logprobs`: requests carry `logprobs:true` + `top_logprobs` (default 5), and output-token probabilities are reconstructed per JSON key. Prefer the **share within candidates** (`confidence_basis="label_share"`, i.e. “how much relative certainty among the candidates”); when only this one label appears among the candidates (no comparison, so a constant share of 1.0 is a false perfect score), fall back to the joint probability of the label tokens (`label_tokens`), then to the geometric mean of the entire output (`content_tokens`).
- `detail` includes: `confidence_source` (`logprobs` / `self_report` / `none`), `confidence_basis` (`label_share` / `label_tokens` / `content_tokens`), `confidence_detail` (`label_prob`, `label_share`, `content_geom_mean`, `n_tokens`), and `confidence_threshold`. The frontend renders `confidence` as usual; to explain its source, read `detail`.
- The four reasons for abstention (`abstain`) are all visible in `detail.reason`:
  1. `empty input`—the input is empty/whitespace-only; **no request is sent**, and there is **no `elapsed_ms`**;
  2. `unparsable content`—the model did not produce parseable JSON;
  3. `model abstained`—the model wrote `label` as `null` (the new prompt allows it to do so);
  4. `confidence X below threshold Y`—confidence is below the threshold; `detail.candidate_label` is the label it originally intended to provide.
- Threshold source: `params.confidence_threshold` (the server injects it from the sub-agent's `guard.confidence_threshold`) > default `0.45`. **Below the threshold, it no longer returns `ok`**, because a `confidence_threshold` of 0.7 was effectively meaningless in 2.0.3.
- Why the threshold is 0.45: 0.7 was calibrated for “model self-reported numbers”; after switching to measured probabilities, the 0.8B model's **absolute** label probability is only 0.4–0.6 (diluted by long JSON templates), and applying 0.7 would abstain on all correct answers. 0.45 is about 2.25× the five-class random baseline (0.2); the measured label share is 0.53–0.96 for positive cases and 0.44–0.63 for negative cases. The `guard.confidence_threshold` of the three sci-camp sub-agents has been updated to 0.45 accordingly (adjustable at the content layer, with no code changes).
- The server also included one incidental fix: when an old `llama-server` build does not recognize `logprobs`, it automatically degrades and retries once (`logprobs_ok` is set to False), without bringing down the entire infer.
- The `extract` capability now puts **all fields** in `detail.fields` (for example, `{"claim": "...", "kind": "机制"}`); `label` is still the value of the field specified by `decode.field` (A7). The prompt has a dedicated paragraph for `extract` (key names match the examples), and no longer squeezes multi-field sub-agents into single-key output (KI-004).
- The empty-input short-circuit also exists once at the HTTP layer (`AppState.infer`): when the model is not loaded or `--no-engine` is set, empty input returns `abstain` rather than `unavailable`, and does not needlessly trigger a model load.

### 8.2 Single-Process Shell and DLC Interface (since 2.1.0, contract 1.0.3)

**Why it changed**: in 2.0.x, “process A + `MixAI-Engine.exe` + named pipe” split a small matter—“which model is in use now”—into three layers of shell: A's health state, B's engine state, and the pipe's connection state. If any layer dropped, the UI could only display “engine unavailable”, and the two shapes, `adapter.py` and `web/mock/*.json`, would drift from each other independently. 2.1.0 collapses these three layers into a single `ProviderManager` running inside the HTTP process.

**Structure**

```
app.AppState
  └─ ProviderManager (engine/manager.py)
       ├─ builtin    ── LlamaBackedProvider ── engine/llama.py ── llama-server child process
       ├─ dlc:<id>   ── DlcProvider(llama_cpp)  ── same as above, with a different model/context/threads/prompts
       └─ dlc:<id>   ── DlcProvider(openai_http) ── calls an OpenAI-compatible endpoint directly over HTTP
```

- **There is only one implementation of the semantics**: whether local or remote, JSON parsing, label selection, confidence calculation, and threshold-based abstention all go through `build_messages()` + `interpret_payload()` in `engine/llama.py`. Changing the provider changes only “who does the translating”, not “how judgment is made”.
- **There is only one set of interface shapes**: `ui_shapes.py` (the old `adapter.py` was merged into it); the top-level keys of `/api/ui/*` are identical key for key to 2.0.4. `handshake` gains one `provider` section (`{id,kind,model,status}`); older frontends can simply ignore it.
- **The old A/B shell has been removed**: `server.py`, `client.py`, `supervisor.py`, `rpc/`, and `adapter.py` are now 700B “signpost modules”; `import` immediately runs `raise ImportError("…已在 FCR2.0.2 起删除，改用 …")`, and states the new location.

**DLC = a pure-data directory** (`dlc\<id>\dlc.json`, format in `dlc\README.md`)

| Field | Required | Description |
|---|---|---|
| `dlc_version` | ✔ | fixed at `"1.0"`; bump this when adding fields in the future, not core |
| `id` / `name` | ✔ | id allows `[A-Za-z0-9][A-Za-z0-9_.-]*`; cannot be named `builtin` |
| `kind` | ✔ | `llama_cpp` (bundled GGUF) or `openai_http` (compatible endpoint) |
| `model` | llama_cpp | GGUF path relative to the pack root; escaping the root / not existing are both rejected |
| `base_url` / `api_key` | openai_http | the endpoint is accepted only if it is http(s) |
| `context` / `sessions` / `threads` / `gpu_layers` | | override defaults (4096 / 4 / 8 / 0) |
| `max_tokens` / `timeout_s` | | single-call output budget and request timeout |
| `capabilities` | | which capabilities this pack claims to support (classify/extract/...); display only |
| `prompts` | | per-capability prompt overrides (for example, make classify stricter: “write null if you cannot tell”) |
| `requires` | | `{"core":">=2.1.0","contract":">=1.0.3"}`; if unmet, `incompatible` |
| `sha256` | | model fingerprint, **verified only on activation** (scanning does not read 800MB of bytes) |
| `grammar` / `json_schema` | | structured-output constraints: `grammar` is llama.cpp GBNF, `json_schema` uses `response_format`; when both are specified, **grammar takes precedence** (measured: `response_format` overrides grammar) |
| `model_url` | | when a `llama_cpp` model is not in the pack, `python -m mixai.dlc.pull <id>` downloads it using this URL: resumable downloads + sha256 verification, and existing files are not overwritten by default |

- **Scanning does not read model bytes**: `/api/dlc/scan` only validates the manifest and checks file existence; a 925MB GGUF incurs zero IO, so it can be called at any time.
- **Activation is “stop old → start new → roll back on failure”**: `/api/providers/activate` first stops the current `llama-server`, then starts one with the target model; if the new provider fails to start (corrupt weights, occupied port, endpoint 404), it automatically switches back to the previous one and returns the reason to the frontend. The switch is written to `data\engine.json`, which is preferred at the next startup.
- **Only one can be used at a time**: there is no “multiple models online simultaneously”. For parallelism, run two services (different `--port` + different `--data-dir`).
- **DLC must not contain code**: only declarations in `dlc.json` are read; `.py` / `.ps1` files under `dlc\` will not be executed.
- **Unavailable constraints degrade rather than error**: when the server rejects `grammar` / `json_schema` / `logprobs` (HTTP 400/422), they are dropped one level at a time and retried; the log records `llama-server 拒绝 X（HTTP 400），已降级重试`, and this inference still returns normally (possibly downgraded to self-reported confidence or plain json_object).

**Costs (spelled out so no one is surprised later)**

- The base-model process and the HTTP process live and die together: if HTTP crashes, `llama-server` stops with it (handled by `atexit`/`shutdown`).
- During a provider switch (5–30 seconds), `infer` waits in `_wait_ready` and `/api/health.engine` is `false`; this is expected.
- `extract` still only guarantees the fields declared in the example within `detail.fields`; if a remote endpoint returns other field names, they are passed through as-is.

---

## 9. What the Frontend Can and Cannot Rely On

**Can rely on**

- The field names and semantics of the APIs above; `manifest`'s `rules` is always the ids of rules that have compiled successfully.
- `records[].state` / `steps[].state_after` is “the complete set of fields after execution”, and may include keys outside the schema (written by rules).
- `tables[].schema.columns` matches `schema.sql` (including columns added later such as `quality`).
- After `pack/switch`, `health.pack` changes immediately.

**Do not rely on**

- `steps` always being non-empty (see §5).
- The format/length of `run_id` (treat it as an opaque string).
- Record order (`records` follows insertion order, but this is not guaranteed).
- The old field name `state` in `detail` (new code consistently uses `state_after`; the legacy-interface compatibility layer only does this once, in the frontend `run.js`).

---

## 10. Known Gaps (you need not fix them, but you will see them)

1. There is no API for “writing rules”: rules can only be changed by editing `packs\*` files and then restarting/switching packs; the new workshop uses “export zip + manual overwrite + restart”.
   — 2.0.3 added `POST /api/rules` (see the end of this document), leaving only the half-sentence “the pack must be reloaded after editing”.
2. `GET /api/run` is not an endpoint (404 is normal); runs can only use `POST /api/run`; historical replay uses `GET /api/ui/steps`.
3. The `pack —` at the top of the run panel is a frontend value-retrieval issue (`health.pack` has a value); the repeated display of the same text in `current record state` is also a frontend assembly issue—I did not touch either of these, per the agreement that “UI goes to the aesthetics agent”.
   — 2.0.3 fixed it: `run.js` has a three-level fallback for the pack name (`run.pack` → `health.pack` → manifest), and also fills in alias handling for `state`/`state_after`.
4. The empty string `""` and `null` have different semantics (see §3), and rule authors easily confuse them; when displaying in the frontend, it is recommended to show `""` as “empty” and a missing key as “not filled in”.

---

## 11. Backend Endpoints I Changed in These Two Rounds (so you can judge compatibility)

1. `Runner.__init__` now automatically calls `apply_pack_schema()`: previously a pack's business tables were not created, causing `TABLE_NOT_FOUND`; now any pack creates its tables on load.
2. The `pack` returned by `GET /api/health` now means “the actually loaded pack”, instead of reporting the settings default pack.
3. When `POST /api/run` has no `table`, it selects “the business table with the most records”, instead of a fixed `orders`.
4. Before writing, `POST /api/records` normalizes `""` to `null` for number/bool columns according to the schema (to avoid text/number comparison errors with `<`).

---

## 12. One Sentence for the UI

“Just render the fields in `state`/`state_after`; empty arrays, `unavailable`, and a single-record `EvalError` are all normal states—do not treat them as an error page.”

## POST /api/rules (added 2026-12-04)

Writes back one rule file, for “workshop save”; the backend does not create a draft store—drafts remain in the frontend's localStorage.

```
POST /api/rules
{"file":"rules/02_red_flags.json","rules":[ ... ]}
→ {"ok":true,"file":"rules/02_red_flags.json","count":41,"backup":"rules\\_history\\20261204-225423-02_red_flags.json"}
```

Four gates:

1. `file` must be `rules/<name>.json`, and must appear in `manifest.rules` (`NOT_IN_MANIFEST`);
2. `rules` must be a non-empty array and must first pass `compile_rules_json` (`COMPILE_ERROR`, with a Chinese reason);
3. the target path must be inside the pack directory (`FORBIDDEN`);
4. before writing, copy the old file to `rules\_history\<时间戳>-<文件名>`, then atomically replace it with a temporary file via `replace`.

Changes can take effect without a full restart: `Robot` uses the rules already loaded in memory for every `POST /api/run`; after editing rules, the pack must be **reloaded** (switch to another pack and back, or restart the service).

### 8.3 Role Layer and the Four Modes (since 2.2.0)

- **Routing is at the role layer, not the engine layer**: `src/mixai/pipeline.py` reads `packs/<pack>/modes.json` and assembles “mode → steps (stage/agent/capability/provider)” into a single judgment; `ProviderManager` only recognizes provider ids and knows nothing about stage.
- **Multiple residents**: `ProviderManager` holds both “the default provider + several residents”; `ensure_resident(id)` only starts and never kills, `release(id)` explicitly reclaims, and `activate(id)` only changes the default. The resident limit defaults to 2 (0.8B + 4B already take 5.97 GB). `engine.json` is `{schema:2, default, residents}`; the old `{provider}` is migrated automatically.
- **The four modes**: `fast` (0.8B filter) / `quality` (4B translate) / `mixed` (filter first, then translate) / `cascade` (filter first, escalate on a low score or for “causal/mechanistic” content). **cascade is disabled by default**—on a 20-item engineering self-check set, fast's errors mostly carried high confidence of 0.8–0.96, which a threshold could not catch; quality has acc_ok 0.714 vs fast 0.438.
- **Batch**: `python -m mixai.cli.batch --in in.jsonl --out out.jsonl --mode quality`, aligned by id, with `--resume` checkpoints, and each line carrying `mode/tier_used/steps/confidence_source`.
- **Two self-healing mechanisms**: `--idle-unload` releases non-default residents when the specified number of seconds is reached; when a provider is “stage=ready but fails its liveness probe”, it restarts once before infer. The Job Object ensures child processes disappear together with the parent process if it is forcibly killed.

### 8.4 Output Chain and Label Dictionary (since 2.3.0)

- **Output chain**: `src/mixai/output.py` only reads `runs/steps/last_report` and assembles “verdict record v1”; the data layer stores only `verdict_code`, while the Chinese wording is in the view layer. Three red lines: shape only, never change meaning; a single source; additive only, never alter (idempotent export).
- **Three exits**: `/api/ui/steps.record`, `python -m mixai.cli.record --format json|jsonl|md`, and report export, all sharing the same record.
- **Label dictionary**: `packs/<pack>/labels.json` declares label meanings and boundary examples; `pack/loader.py` compiles sub-agents that declare `decode.labels_from` into `choices` + prompt fragments, and when missing, falls back to the sub-agent's own vocabulary.
- **Measured**: in `quality` mode, `acc_ok` went from 0.714 to 0.800 (20-item engineering self-check set), while should-abstain recall stayed at 1.0.

### 8.5 Additions in 2.4.0: Dictionary `examples` and `bound_to` Validation

- `labels.json`'s `examples` are also compiled into the prompt (`- 性能：定义。（例：…；…）`): on the 140-item evaluation, quality acc_ok went from 0.908 to 0.941.
- `pipeline._binding_mismatch()`: compares `bound_to.base` with the provider's model id/filename stem; the default is warning; when `modes.json` has `strict_binding: true` or `MIXAI_STRICT_BINDING=1`, a mismatch abstains (`binding_enforced`).
- Evaluation set: `验收\标注集-140.jsonl` (20 old + 120 new), specification `验收\标注规范-v1.md`. cascade remains off (data in 本次改动-FCR2.0.5.md).

### 8.6 Additions in 2.5.0: Document Entry (Read document)

- The interface layer adds the `Read document` panel (sidebar 02) and 5 `/api/docs/*` endpoints; adds `src/mixai/docs.py`.
- Flow: upload (base64) → local parsing (PDF: pypdf; DOCX: zip+XML; TXT/MD read directly) → chunking (≤1100 characters, ≤8 chunks) → `ProviderManager.infer(capability="extract")` extracts candidates for 12 fields from each chunk as `{value, quote, page}` (the quote must appear verbatim in that chunk, otherwise it is dropped) → human confirmation → `POST /api/records` writes to `cases` → `POST /api/run` runs the existing 87 rules.
- The decision chain is unchanged: the model only produces field candidates; verdicts come only from rules. The shapes of engine / pipeline / runner / rules / ui_shapes are unchanged.
- Bundled dependency: `runtime\python\Lib\site-packages\pypdf` (6.21.4, pure Python, BSD license).
