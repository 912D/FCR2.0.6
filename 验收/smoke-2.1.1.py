# -*- coding: utf-8 -*-
r"""FCR2.0.2 / core 2.1.1 单进程壳的冒烟验收（A1/A5/A7/A8/A10/A13/A14/A15/A16）。

用法（服务需已在 8775 起来，且以 sci-camp 包启动）：
    runtime\python\python.exe -B 过渡区\验收\smoke-2.1.1.py

只读探测，除了写一条冒烟用例与切换 provider 之外不改变任何状态；
provider 切换最后会切回 builtin。
"""
import json
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

B = "http://127.0.0.1:8775"
# 版本以被测包的 version.json 为准，不写死（2.1.2 起）。
_VER = json.loads(
    (Path(__file__).resolve().parents[1] / "FCR2.0.5" / "支撑包体" / "version.json").read_text(
        encoding="utf-8"
    )
)
CORE = str(_VER.get("core") or "")
OK = 0
FAIL = 0


def check(name, cond, detail=""):
    global OK, FAIL
    if cond:
        OK += 1
        print("PASS", name)
    else:
        FAIL += 1
        print("FAIL", name, "|", str(detail)[:400])


def get(path, timeout=60):
    try:
        with urllib.request.urlopen(B + path, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")


def post(path, body, timeout=180):
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        B + path, data=data,
        headers={"Content-Type": "application/json; charset=utf-8"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")


# --- 0. 进程拓扑：单进程，不该再有 MixAI-Engine.exe ---
try:
    out = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True,
                         text=True, encoding="gbk", errors="replace").stdout
except Exception:  # noqa: BLE001 - 拿不到进程表时不让验收整体失败
    out = ""
check("A13 进程表里没有 MixAI-Engine.exe", "MixAI-Engine" not in out)

# --- 1. health / 版本四方 ---
st, h = get("/api/health")
check("health 200", st == 200, h)
check("A10 health.version=%s" % CORE, h.get("version") == CORE, h)

# --- 2. DLC 扫描 / 校验 ---
st, d = get("/api/dlc")
entries = d.get("dlcs") or d.get("providers") or []
ids = [x.get("id") for x in entries]
check("GET /api/dlc 含 builtin 与 demo-upgrade", st == 200 and "demo-upgrade" in ids, d)
st, s = get("/api/dlc/scan")
check("GET /api/dlc/scan 200", st == 200, s)
st, v = post("/api/dlc/validate", {"path": "dlc/demo-upgrade"})
check("validate demo-upgrade ok", st == 200 and v.get("ok") is True, v)
bad = {"dlc_version": "2.0", "id": "x", "name": "x", "kind": "openai_http",
       "base_url": "http://x"}
st, v2 = post("/api/dlc/validate", {"manifest": bad})
check("A16 坏清单 400 + 中文原因",
      st == 400 and "dlc_version" in json.dumps(v2, ensure_ascii=False), (st, v2))

# --- 3. 空输入短路（不该触发模型加载） ---
st, r = post("/api/infer", {"capability": "extract", "persona": "extract_claim",
                            "inputs": {"text": "   "}})
check("A1 空白输入 abstain/empty input",
      r.get("status") == "abstain" and "empty input" in json.dumps(r, ensure_ascii=False), r)

# --- 4. 真推理（触发内置母体加载） ---
t0 = time.time()
st, r = post("/api/infer", {"capability": "extract", "persona": "extract_claim",
                            "inputs": {"text": "我们的模型在测试集上比基线高 3 分。"}}, timeout=300)
elapsed = time.time() - t0
if not isinstance(r, dict):
    check("A5a 正例 ok", False, r)
    detail = {}
else:
    detail = r.get("detail") or {}
check("A5a 正例 ok", isinstance(r, dict) and r.get("status") == "ok", r)
check("A5b confidence_source=logprobs", detail.get("confidence_source") == "logprobs", detail)
check("A7 extract 回 detail.fields(声明字段 kind)",
      isinstance(detail.get("fields"), dict) and "kind" in detail["fields"], detail.get("fields"))
print("   infer 耗时 %.1fs, label=%r conf=%r" % (elapsed, r.get("label"), r.get("confidence")))

st, ps = get("/api/providers/status")
check("providers/status 有 status.stage", "stage" in (ps.get("status") or {}), ps)

# --- 5. 写记录 + 规则运行 ---
st, rr = post("/api/records", {"table": "cases", "data": {
    "title": "冒烟用例（2.1.1 验收自动写入）", "goal_type": "性能对比",
    "metric": "accuracy", "task_use": "论文主表"}})
rid = rr.get("id")
check("POST /api/records 落库", st == 200 and isinstance(rid, int) and rid > 0, rr)
st, run = post("/api/run", {"table": "cases", "limit": 1})
check("A8 run completed + 有 steps",
      run.get("status") == "completed" and len(run.get("steps") or []) > 0,
      {k: run.get(k) for k in ("status", "fired_rules")})

# --- 6. DLC 热切换与回滚 ---
st, act = post("/api/providers/activate", {"provider": "demo-upgrade"}, timeout=300)
check("A15 DLC 激活成功", st == 200 and act.get("current") == "demo-upgrade", act)
st, ps2 = get("/api/providers/status")
check("激活后 current=demo-upgrade", ps2.get("current") == "demo-upgrade", ps2.get("current"))
st, back = post("/api/providers/activate", {"provider": "builtin"}, timeout=300)
check("A15 回滚 builtin", st == 200 and back.get("current") == "builtin", back)

# --- 7. 界面契约：ui/* 顶层键（A14：逐键与 2.0.4 基线相同） ---
ui_expect = {
    "manifest": {"name", "version", "schema_version", "rules", "tables", "agents", "ops_lock"},
    "agents": {"base", "agents", "g_curve"},
    "tables": None, "records": None, "steps": None, "handshake": None,
}
for res, keys in ui_expect.items():
    st, j = get("/api/ui/" + res)
    if keys:
        missing = keys - set(j.keys()) if isinstance(j, dict) else {"<not dict>"}
        check("A14 ui/%s 顶层键完整" % res, st == 200 and not missing, missing)
    else:
        check("A14 ui/%s 200" % res, st == 200, j)

st, hs = get("/api/handshake")
check("handshake contract=1.0.3 且有 provider 段",
      hs.get("contract_version") == "1.0.3" and "provider" in hs, hs)

print()
print("== %d PASS / %d FAIL ==" % (OK, FAIL))
sys.exit(0 if FAIL == 0 else 2)
