# Known issues

> English translation of [known-issues.md](known-issues.md); the Chinese original prevails if wording differs.

Listed in reverse order of discovery. Each entry gives "Symptom / Root cause / Impact / Fix / Status". Entries that have been fixed are marked as fixed with the version stated.

---

## KI-001　The "Ask" panel returns the same label + a constant 90% confidence for any input (**Fixed · core 2.0.4**)

**Discovered**: 2026-12-05　**Affected versions**: 2.0.2 / 2.0.3　**Status**: Fixed (2.0.4, contract 1.0.2)

### Symptom (original record before the fix)

The "Ask" panel returns the same label and the same confidence for **any input**, even an empty string. 10 probes (2026-12-05, service 8765, sub-agent `extract_claim`):

| Input | label | confidence |
|---|---|---|
| `""` (empty string) | 性能 | 0.9 |
| `"   \n  "` (whitespace only) | 性能 | 0.9 |
| 今天天气不错，适合出去走走。 | 性能 | 0.9 |
| 帮我写一个爬虫，抓取某网站的商品价格。 | 性能 | 0.9 |
| 1 2 3 4 5 6 7 | 性能 | 0.9 |
| We propose a transformer that improves MAE by 12% on three benchmarks. | 性能 | 0.9 |
| 这个结果挺好的。 | 性能 | 0.9 |
| 我们的方法更快，因为用了稀疏注意力，而且在跨域上也更稳，比 baseline 高 5 个点。 | 性能 | 0.9 |
| 患者发热三天，咳嗽加重，血象高，请判断是什么病。 | 比较 | 0.9 |
| 好 | 性能 | 0.9 |

*Probe inputs and label values are reproduced verbatim from the Chinese original (`性能` = performance, `比较` = comparison).*

**Even empty input gets "性能 90%" (performance 90%), which shows that the number is not computed by the model.**

### Root causes (three)

1. **The prompt itself carries a 0.9 example and puts the first label up front**: `_messages()` in `src/mixai/engine/llama.py` appends
   `'示例：{"label": "' + labels[0] + '", "confidence": 0.8}'`; the model copies the confidence (hence the constant 0.9),
   while `labels[0]` ("性能", performance) is reinforced repeatedly, creating a first-label bias.
2. **Fallback instead of abstention when parsing fails**: in `infer()` of the same file, `confidence` defaults to `1.0`, and the default branch is taken when `label` cannot be obtained,
   so empty input / chitchat does not `abstain`, and `confidence_threshold: 0.7` in `agents/*.json` is rendered meaningless.
3. **Insufficient model capability (real, cannot be eliminated by code)**: five-way classification relies on semantic judgment; 0.8B is unstable on such tasks and degenerates to the most frequent label.

### The 2.0.4 fix (engine only; pack, UI, and rule engine untouched)

- **Empty-input short circuit**: when `_payload_is_blank()` matches, `abstain` directly, reason=`empty input`, **no request is sent and there is no `elapsed_ms`**.
- **Self-reported confidence removed from the prompt**: the `confidence` example is deleted; `label` no longer uses the first option as a demonstration; the model is explicitly allowed to write `label` as `null`;
  all five `_CAPABILITY_HINTS` sections are changed to "return only label / write null for fields that cannot be extracted".
- **Confidence now uses logprobs**: the request carries `logprobs:true` + `top_logprobs` (default 5), and the **within-candidate share** is computed first:
  `share = P(被选标签) / ΣP(候选里出现的其它标签)` (`confidence_basis="label_share"`, i.e. "relative certainty");
  when only one label appears among the candidates (no comparison, and a share fixed at 1.0 would be a false perfect score), it falls back to the joint probability of the label tokens (`label_tokens`),
  then to the geometric mean over the whole output (`content_tokens`); `detail.confidence_source` is marked `logprobs` / `self_report` / `none`.
  An old `llama-server` that does not recognize `logprobs` automatically degrades and retries once (`logprobs_ok` set to False), without breaking infer.
- **Threshold abstention**: `confidence < threshold` → `abstain`, with a reason of the form `confidence 0.412 below threshold 0.45`,
  and `detail.candidate_label` keeps the label it originally wanted to give. The threshold is taken from `params.confidence_threshold`
  (injected by the server from the sub-agent's `guard.confidence_threshold`), else the default `0.45`.
- **Why the threshold moved from 0.7 to 0.45**: 0.7 was calibrated for "numbers the model reports about itself"; after switching to measured probabilities, the 0.8B's **absolute** label probabilities are only
  0.4~0.6 (diluted by the long JSON template), and applying 0.7 would abstain on every correct answer. 0.45 is about 2.25 times the five-way random baseline (0.2);
  measured positive-case shares are 0.53~0.96 and negative-case shares 0.44~0.63, which is currently the dividing line on these sub-agents between "not falsely rejecting" and "not letting through obvious wild guesses".
  The three sub-agents' `guard.confidence_threshold` values were changed to 0.45 accordingly (adjustable at the content layer, no code change needed).
- **No more fallback to 1.0**: when `confidence` is `None`, the result is `abstain` (reason=`confidence unavailable`), not `ok`.
- **extract returns all fields**: with `capability=extract`, `detail.fields` gives all fields in the JSON (`claim`, `kind`, etc.),
  and `label` is still the value of `decode.field` (under `extract_claim`, `label == fields.kind`).

### 2.0.4 acceptance criteria (`过渡区\验收\verify.ps1` A1–A12)

1. Empty string → `abstain`, with no `elapsed_ms` (or < 200ms);
2. Whitespace only → same as 1;
3. For the three cases empty input / chitchat / irrelevant instruction, `ok + 性能 + ≥0.9` must not appear;
4. The same input 3 times in a row → `confidence` is exactly identical (sampling temperature 0, reproducible);
5. Of the five standard class samples, at least 3 are `ok`, and `confidence` has at least 3 distinct values, `confidence_source == logprobs`;
6. Below the threshold it must `abstain` and the reason must contain `threshold` (the path was verified with a stub engine forcing a low score);
7. `detail.fields` of `extract_claim` contains `claim` and `kind`, and `label == fields.kind`.

### Remaining risks (recorded honestly)

- **The 0.8B semantic ceiling is unchanged**: label hit rate trades "not guessing hard" for stability — the policy is now "rather escape than give a wrong answer".
  To judge accurately for real, the only options are switching to 4B/9B or adding a `grammar` constraint (KI-002).
- **logprobs confidence is an approximation**: token boundaries and Chinese text are not all split by character; `label_prob` is the product over the covered span after the tokens are joined back into text;
  its magnitude is usable, but it should not be read as a probability.
- **`self_report` can still occur**: when an old build does not support logprobs, or the output has no label token, it falls back to the number the model reports and marks the source.
- **Off-topic input can still get a label**: chitchat / instructions can still be judged as "机制 / 比较" (mechanism / comparison) (share 0.8~0.9, because the model treats the candidates as its only exit).
  This is the KI-002 semantic ceiling; 2.0.4 does no keyword interception (that would be a new architecture and would violate "do not change the core architecture"); the correct use is as an entry for "recording a sentence",
  and to judge real flaws go to the 03 Data panel → 04 Run panel and look at `verdict` / `required_checks`.

---

## KI-004　The `extract` sub-agent is compressed into a single label; fields such as `claim` are lost (**Fixed · core 2.0.4**)

**Discovered**: 2026-12-10　**Affected versions**: 2.0.2 / 2.0.3　**Status**: Fixed

### Symptom

The `spec` of `extract_claim` requires the output `{"claim": ..., "kind": ...}`, but 2.0.3's `infer` picks only one `label` to return,
so fields such as `claim` and `usable` are lost entirely; neither the "Ask" panel nor `infer` in rules can get the original claim text.

### Root cause (two causes combined)

1. `LlamaModelPort.infer()` treats only `parsed[label_key]` as the result and does not carry the remaining fields in `detail`.
2. `_messages()` appends "the key name is fixed to label" to every request that has `choices`, pressing multi-field sub-agents into single-key output as well.

### The 2.0.4 fix

- `_messages()` uses a separate section for `capability=="extract"`: key names match the example (`kind` takes one of the candidate values), and the remaining fields are extracted following the example;
- `app._expand_agent()` passes `decode.field` down as `params.field`; `infer` takes `label` according to `params.field`,
  and puts every key except `confidence` into `detail.fields`;
- Acceptance A7: `detail.fields` must contain `claim` and `kind`, and `label == fields.kind`.

---

## KI-005　Self-check item 1 in the portable package always reports an error (**Fixed · core 2.0.4**)

**Affected versions**: 2.0.2 / 2.0.3　**Status**: Fixed

- **Symptom**: in the deliverable package, `/api/check` is consistently 6/7; the failing item is "Directory: missing directory web (found packs=packs, models=models)",
  and the hint also suggests "the release package directory is incomplete", which easily makes people think the package is broken.
- **Root cause**: the web candidates in `selfcheck._layout()` are only `shell/html`, `shell.parent/html`, `shell/web`, `root/web`,
  whereas the deliverable layout puts the interface in `界面\` **next to** `支撑包体`; `app._web_dir()` recognizes that location, but the self-check does not.
- **Fix**: add `shell.parent/"界面"` and `root.parent/"界面"` to the candidates, so the two places agree.

---

## KI-002　The semantic ceiling of 0.8B five-way classification (design constraint, not fixed)

**Status**: Known design constraint　**Affected versions**: All

- The active base model `qwen3.5-0.8b-Q8_0` is only 0.8B; `classify`-type tasks can only give a "rough judgment"; `claim` extraction in `extract` is likewise limited by model size.
- The 2.0.4 answer is "the model only perceives, abstains when unsure, and leaves the conclusion to the 87 rules", rather than letting the model guess as a fallback.
- If accuracy is to be improved in the future: switch to 4B/9B (only the file name/size/hash in `models\MODEL.lock` + `models_fetch.py` need to be changed),
  or add `json_schema`/`grammar` to `llama-server` to lock the output to the enumeration.

---

## KI-003　Single process, single pack, Windows scripts only (design boundary, not fixed)

**Status**: Design boundary　**Affected versions**: All (since 2.1.0, the HTTP process and the engine process are also merged into one; see KI-006)

- One service process hosts only one content pack; switching packs requires `POST /api/pack/switch` and rebuilding the runner state for the pack.
- The startup scripts are PowerShell (`支撑包体\*.ps1` / `*.cmd`); the core Python itself is cross-platform, but the deliverable has been verified only on Windows.
- No multi-user support, concurrent writes, or automatic training.

---

## KI-006　The boundary between the single-process shell and the DLC interface (**a new design constraint in 2.1.0**)

**Status**: Design constraint　**Affected versions**: core 2.1.0 onward

2.1.0 compresses "process A + `MixAI-Engine.exe` + named pipe" into one process (`ProviderManager` runs inside the HTTP process),
and adds the DLC interface. The following are the costs paid for "a single source of state"; they are intentional design, not defects:

1. **Only one provider can be online at a time.** Switching to another model stops the current `llama-server`; switching back reloads the weights
   (5–30 seconds). For parallelism, use two services: different `--port` + different `--data-dir`.
2. **`infer` waits during a switch.** `/api/health.engine` is `false` during the switch window, and `infer` is blocked by `_wait_ready` until ready
   (default 240 seconds, overridable with `params.wait_s`). Such requests ultimately return either `ok` or `unavailable`, never a half-finished state.
3. **DLC is pure data**: only `dlc\<id>\dlc.json` is read; `.py` / `.ps1` files in the directory are not executed.
4. **`sha256` is verified only on activation**: scanning does not read model bytes (otherwise a single scan would read 800MB). That is,
   "`dlc_ready` at scan time" only guarantees a valid manifest + existing files, not that the weights are intact.
5. **If the HTTP process crashes, `llama-server` stops with it** (`shutdown` closes the child process first); this is an inevitable consequence of the single process,
   and what it buys is the simple check "page is up = service is up".
6. **The `engine` section of `handshake` is kept** (for compatibility with old front ends), but it is now equivalent to the status summary of the `provider` section;
   new code should read `handshake.provider` or `/api/providers/status`.

**Related documents**: `docs\ARCHITECTURE.md` §8.2, `dlc\README.md`, `本次改动-FCR2.0.2.md`.
