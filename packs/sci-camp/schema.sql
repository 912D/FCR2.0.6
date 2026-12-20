-- sci-camp schema v0.1.0
-- 四张业务表：案例主表 cases，证据 evidence，论断 claims，必查项 checks。
-- 列类型只用 text / number / bool；主键统一 INTEGER PRIMARY KEY AUTOINCREMENT。

CREATE TABLE IF NOT EXISTS cases (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  title TEXT,
  goal_type TEXT,
  metric TEXT,
  task_use TEXT,
  sample_unit TEXT,
  n_eff NUMBER,
  split_rule TEXT,
  leakage TEXT,
  modality TEXT,
  prior TEXT,
  quality TEXT,
  delivery TEXT,
  data_provenance TEXT,
  benchmark_level TEXT,
  evidence_required BOOL,
  verdict TEXT,
  red_flags TEXT,
  required_checks TEXT,
  acceptance TEXT,
  acceptance_done BOOL,
  candidate TEXT,
  missing_inputs TEXT,
  evidence_count NUMBER,
  claims_missing_evidence BOOL,
  evidence_unlocatable BOOL,
  comparable_claim BOOL,
  equivariance_used BOOL,
  next_action TEXT,
  status TEXT,
  reviewer TEXT
);

CREATE TABLE IF NOT EXISTS evidence (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  case_id NUMBER,
  kind TEXT,
  source TEXT,
  locator TEXT,
  note TEXT
);

CREATE TABLE IF NOT EXISTS claims (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  case_id NUMBER,
  claim TEXT,
  evidence_id NUMBER,
  confidence NUMBER
);

CREATE TABLE IF NOT EXISTS checks (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  case_id NUMBER,
  check_item TEXT,
  done BOOL,
  note TEXT
);
