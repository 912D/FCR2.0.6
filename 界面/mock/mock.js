/* 自动生成：由 mock/*.json 内联，供 file:// 直接打开使用。不要手改。 */
window.MX_MOCK = {
  "manifest": {
  "name": "demo",
  "version": "1.0.0",
  "schema_version": "1.0.0",
  "rules": [
    "rules/deals.json"
  ],
  "tables": [
    "deals",
    "orders"
  ],
  "agents": [
    "judge_medical_v1",
    "scorer_risk_v1",
    "extractor_addr_v1",
    "gate_region_v1"
  ],
  "ops_lock": "ops.lock"
},
  "rules": [
  {
    "id": "r001_amount_grade",
    "priority": 10,
    "when": {
      "type": "Cmp",
      "op": ">=",
      "left": { "type": "Field", "name": "amount" },
      "right": { "type": "Const", "value": { "kind": "number", "data": 10000 } }
    },
    "do": [
      {
        "type": "If",
        "cond": {
          "type": "Cmp",
          "op": ">=",
          "left": { "type": "Field", "name": "amount" },
          "right": { "type": "Const", "value": { "kind": "number", "data": 50000 } }
        },
        "then": [
          {
            "type": "Set",
            "field": "grade",
            "value": { "type": "Const", "value": { "kind": "text", "data": "S" } }
          }
        ],
        "otherwise": [
          {
            "type": "If",
            "cond": {
              "type": "Cmp",
              "op": ">=",
              "left": { "type": "Field", "name": "amount" },
              "right": { "type": "Const", "value": { "kind": "number", "data": 10000 } }
            },
            "then": [
              {
                "type": "Set",
                "field": "grade",
                "value": { "type": "Const", "value": { "kind": "text", "data": "A" } }
              }
            ],
            "otherwise": [
              {
                "type": "Set",
                "field": "grade",
                "value": { "type": "Const", "value": { "kind": "text", "data": "B" } }
              }
            ]
          }
        ]
      }
    ],
    "description": "按金额分档：≥5 万 S，≥1 万 A，其余 B",
    "gate": null,
    "group": "default"
  },
  {
    "id": "r002_region_risk",
    "priority": 20,
    "when": {
      "type": "Or",
      "args": [
        {
          "type": "Cmp",
          "op": "==",
          "left": { "type": "Field", "name": "region" },
          "right": { "type": "Const", "value": { "kind": "text", "data": "华东" } }
        },
        {
          "type": "Cmp",
          "op": "==",
          "left": { "type": "Field", "name": "region" },
          "right": { "type": "Const", "value": { "kind": "text", "data": "华南" } }
        }
      ]
    },
    "do": [
      {
        "type": "Set",
        "field": "risk_score",
        "value": {
          "type": "Arith",
          "op": "+",
          "args": [
            { "type": "Field", "name": "risk_score" },
            { "type": "Const", "value": { "kind": "number", "data": 5 } }
          ]
        }
      }
    ],
    "description": "华东/华南订单风险分 +5",
    "gate": "gate_region_v1",
    "group": "risk"
  },
  {
    "id": "r003_vip_boost",
    "priority": 30,
    "when": {
      "type": "And",
      "args": [
        {
          "type": "Cmp",
          "op": "==",
          "left": { "type": "Field", "name": "vip" },
          "right": { "type": "Const", "value": { "kind": "bool", "data": true } }
        },
        {
          "type": "Cmp",
          "op": ">=",
          "left": { "type": "Field", "name": "amount" },
          "right": { "type": "Const", "value": { "kind": "number", "data": 5000 } }
        }
      ]
    },
    "do": [
      {
        "type": "Set",
        "field": "level",
        "value": { "type": "Const", "value": { "kind": "text", "data": "优先" } }
      }
    ],
    "description": "VIP 且金额 ≥5000 → 等级「优先」",
    "gate": null,
    "group": "default"
  },
  {
    "id": "r004_new_customer",
    "priority": 40,
    "when": {
      "type": "Cmp",
      "op": "<=",
      "left": { "type": "Field", "name": "visits" },
      "right": { "type": "Const", "value": { "kind": "number", "data": 1 } }
    },
    "do": [
      {
        "type": "Set",
        "field": "level",
        "value": { "type": "Const", "value": { "kind": "text", "data": "新客" } }
      }
    ],
    "description": "到访 ≤1 次标记新客",
    "gate": null,
    "group": "default"
  },
  {
    "id": "r005_high_risk",
    "priority": 50,
    "when": {
      "type": "Or",
      "args": [
        {
          "type": "Cmp",
          "op": ">=",
          "left": { "type": "Field", "name": "risk_score" },
          "right": { "type": "Const", "value": { "kind": "number", "data": 80 } }
        },
        {
          "type": "Cmp",
          "op": ">=",
          "left": { "type": "Field", "name": "amount" },
          "right": { "type": "Const", "value": { "kind": "number", "data": 50000 } }
        }
      ]
    },
    "do": [
      {
        "type": "Set",
        "field": "note",
        "value": { "type": "Const", "value": { "kind": "text", "data": "人工复核" } }
      }
    ],
    "description": "风险分 ≥80 或金额 ≥5 万 → 人工复核",
    "gate": null,
    "group": "risk"
  },
  {
    "id": "r006_refund_scan",
    "priority": 60,
    "when": {
      "type": "Cmp",
      "op": ">",
      "left": { "type": "Field", "name": "visits" },
      "right": { "type": "Const", "value": { "kind": "number", "data": 0 } }
    },
    "do": [
      {
        "type": "Foreach",
        "table": "orders",
        "item": "o",
        "limit": 20,
        "do": [
          {
            "type": "If",
            "cond": {
              "type": "Cmp",
              "op": "==",
              "left": { "type": "Field", "name": "o.status" },
              "right": { "type": "Const", "value": { "kind": "text", "data": "退款" } }
            },
            "then": [
              {
                "type": "Set",
                "field": "risk_score",
                "value": {
                  "type": "Arith",
                  "op": "+",
                  "args": [
                    { "type": "Field", "name": "risk_score" },
                    { "type": "Const", "value": { "kind": "number", "data": 10 } }
                  ]
                }
              }
            ],
            "otherwise": []
          }
        ]
      }
    ],
    "description": "遍历明细：退款单条风险分 +10",
    "gate": null,
    "group": "risk"
  },
  {
    "id": "r007_medical_classify",
    "priority": 70,
    "when": {
      "type": "Exists",
      "field": "note"
    },
    "do": [
      {
        "type": "Infer",
        "capability": "classify",
        "persona": "judge_medical_v1",
        "inputs": { "text": { "type": "Field", "name": "note" } },
        "output": "label",
        "params": { "temperature": 0.0 }
      }
    ],
    "description": "有备注时调用子体分类（引擎不可用则 skip）",
    "gate": "judge_medical_v1",
    "group": "model"
  },
  {
    "id": "r008_fill_level",
    "priority": 80,
    "when": {
      "type": "Not",
      "arg": { "type": "Exists", "field": "level" }
    },
    "do": [
      {
        "type": "Set",
        "field": "level",
        "value": { "type": "Const", "value": { "kind": "text", "data": "未定" } }
      }
    ],
    "description": "等级为空 → 补「未定」",
    "gate": null,
    "group": "default"
  },
  {
    "id": "r009_score_bump",
    "priority": 90,
    "when": {
      "type": "Cmp",
      "op": ">",
      "left": { "type": "Field", "name": "amount" },
      "right": { "type": "Const", "value": { "kind": "number", "data": 0 } }
    },
    "do": [
      {
        "type": "Set",
        "field": "risk_score",
        "value": {
          "type": "CallOp",
          "op_id": "math.add",
          "inputs": {
            "a": { "type": "Field", "name": "risk_score" },
            "b": { "type": "Const", "value": { "kind": "number", "data": 1 } }
          },
          "params": {}
        }
      }
    ],
    "description": "风险分 +1（走纯算子 math.add）",
    "gate": null,
    "group": "default"
  },
  {
    "id": "r010_age_segment",
    "priority": 100,
    "when": {
      "type": "Cmp",
      "op": ">=",
      "left": { "type": "Field", "name": "age" },
      "right": { "type": "Const", "value": { "kind": "number", "data": 60 } }
    },
    "do": [
      {
        "type": "Set",
        "field": "grade",
        "value": { "type": "Const", "value": { "kind": "text", "data": "长者" } }
      }
    ],
    "description": "年龄 ≥60 单独标档",
    "gate": null,
    "group": "default"
  },
  {
    "id": "r011_double_amount",
    "priority": 110,
    "when": {
      "type": "Cmp",
      "op": ">",
      "left": {
        "type": "Arith",
        "op": "*",
        "args": [
          { "type": "Field", "name": "amount" },
          { "type": "Const", "value": { "kind": "number", "data": 2 } }
        ]
      },
      "right": { "type": "Const", "value": { "kind": "number", "data": 100000 } }
    },
    "do": [
      {
        "type": "Set",
        "field": "note",
        "value": { "type": "Const", "value": { "kind": "text", "data": "大额双倍" } }
      }
    ],
    "description": "条件里用算术：amount×2 > 10 万",
    "gate": null,
    "group": "risk"
  },
  {
    "id": "r012_silent_customer",
    "priority": 120,
    "when": {
      "type": "And",
      "args": [
        {
          "type": "Cmp",
          "op": "<",
          "left": { "type": "Field", "name": "visits" },
          "right": { "type": "Const", "value": { "kind": "number", "data": 3 } }
        },
        {
          "type": "Not",
          "arg": { "type": "Exists", "field": "note" }
        }
      ]
    },
    "do": [
      {
        "type": "Set",
        "field": "note",
        "value": { "type": "Const", "value": { "kind": "text", "data": "待唤醒" } }
      }
    ],
    "description": "低到访且无备注 → 待唤醒",
    "gate": null,
    "group": "default"
  }
],
  "tables": [
  {
    "id": "deals",
    "name": "订单",
    "schema": [
      { "key": "name", "label": "客户", "type": "text" },
      { "key": "amount", "label": "金额(元)", "type": "number" },
      { "key": "region", "label": "区域", "type": "text" },
      { "key": "vip", "label": "VIP", "type": "bool" },
      { "key": "age", "label": "年龄", "type": "number" },
      { "key": "visits", "label": "到访", "type": "number" },
      { "key": "level", "label": "等级", "type": "text" },
      { "key": "risk_score", "label": "风险分", "type": "number" },
      { "key": "grade", "label": "档位", "type": "text" },
      { "key": "note", "label": "备注", "type": "text" },
      { "key": "label", "label": "标签", "type": "text" }
    ]
  },
  {
    "id": "orders",
    "name": "明细",
    "schema": [
      { "key": "deal_id", "label": "订单", "type": "number" },
      { "key": "status", "label": "状态", "type": "text" },
      { "key": "qty", "label": "数量", "type": "number" },
      { "key": "refunded", "label": "已退", "type": "bool" }
    ]
  }
],
  "records": [
  { "id": 1, "table_id": "deals", "data": { "name": "陈曦", "amount": 12800, "region": "华东", "vip": true, "age": 34, "visits": 6, "level": null, "risk_score": 12, "grade": null, "note": null, "label": null } },
  { "id": 2, "table_id": "deals", "data": { "name": "李慕白", "amount": 52000, "region": "华东", "vip": false, "age": 41, "visits": 12, "level": null, "risk_score": 35, "grade": null, "note": "胸痛三天，既往高血压", "label": null } },
  { "id": 3, "table_id": "deals", "data": { "name": "王砚秋", "amount": 3200, "region": "西南", "vip": false, "age": 27, "visits": 1, "level": null, "risk_score": 5, "grade": null, "note": null, "label": null } },
  { "id": 4, "table_id": "deals", "data": { "name": "赵一鸣", "amount": 76000, "region": "华南", "vip": true, "age": 63, "visits": 21, "level": null, "risk_score": 48, "grade": null, "note": null, "label": null } },
  { "id": 5, "table_id": "deals", "data": { "name": "周惠", "amount": 8900, "region": "华北", "vip": true, "age": 38, "visits": 4, "level": "银卡", "risk_score": 18, "grade": null, "note": null, "label": null } },
  { "id": 6, "table_id": "deals", "data": { "name": "吴桐", "amount": 1500, "region": "华东", "vip": false, "age": 22, "visits": 0, "level": null, "risk_score": 3, "grade": null, "note": null, "label": null } },
  { "id": 7, "table_id": "deals", "data": { "name": "郑观", "amount": 43000, "region": "华南", "vip": false, "age": 55, "visits": 9, "level": null, "risk_score": 82, "grade": null, "note": null, "label": null } },
  { "id": 8, "table_id": "deals", "data": { "name": "孙可", "amount": 990, "region": "西北", "vip": false, "age": 31, "visits": 2, "level": null, "risk_score": 7, "grade": null, "note": null, "label": null } },
  { "id": 9, "table_id": "deals", "data": { "name": "何雨", "amount": 23800, "region": "华中", "vip": true, "age": 29, "visits": 15, "level": null, "risk_score": 26, "grade": null, "note": "客户回访：试用反馈良好", "label": null } },
  { "id": 10, "table_id": "deals", "data": { "name": "冯北辰", "amount": 120000, "region": "华东", "vip": true, "age": 47, "visits": 33, "level": null, "risk_score": 91, "grade": null, "note": null, "label": null } },
  { "id": 11, "table_id": "deals", "data": { "name": "许静", "amount": 6700, "region": "东北", "vip": false, "age": 68, "visits": 7, "level": null, "risk_score": 14, "grade": null, "note": null, "label": null } },
  { "id": 12, "table_id": "deals", "data": { "name": "邓文", "amount": 30500, "region": "华南", "vip": false, "age": 36, "visits": 2, "level": null, "risk_score": 41, "grade": null, "note": null, "label": null } },
  { "id": 13, "table_id": "deals", "data": { "name": "罗青", "amount": 0, "region": "西南", "vip": false, "age": 25, "visits": 0, "level": null, "risk_score": 0, "grade": null, "note": null, "label": null } },
  { "id": 14, "table_id": "deals", "data": { "name": "高岑", "amount": 128000, "region": "华北", "vip": true, "age": 59, "visits": 18, "level": "金卡", "risk_score": 73, "grade": null, "note": null, "label": null } },

  { "id": 101, "table_id": "orders", "data": { "deal_id": 1, "status": "已发货", "qty": 2, "refunded": false } },
  { "id": 102, "table_id": "orders", "data": { "deal_id": 2, "status": "退款", "qty": 1, "refunded": true } },
  { "id": 103, "table_id": "orders", "data": { "deal_id": 4, "status": "已完成", "qty": 5, "refunded": false } },
  { "id": 104, "table_id": "orders", "data": { "deal_id": 4, "status": "退款", "qty": 1, "refunded": true } },
  { "id": 105, "table_id": "orders", "data": { "deal_id": 10, "status": "部分退款", "qty": 3, "refunded": true } },
  { "id": 106, "table_id": "orders", "data": { "deal_id": 14, "status": "已完成", "qty": 8, "refunded": false } }
],
  "agents": {
  "base": {
    "model": "qwen3.5-0.8b",
    "quant": "Q8_0",
    "ctx": 4096,
    "kv_type": "q8_0",
    "sessions_max": 4,
    "engine_status": "unavailable"
  },
  "agents": [
    {
      "id": "judge_medical_v1",
      "scope": "base:qwen3.5-0.8b",
      "type": "prompt",
      "spec": {
        "system": "你是分诊判断题执行器，只输出 label 与 confidence。",
        "examples": [],
        "template": "备注：{text}\nlabel:",
        "decode": { "temperature": 0.0 }
      },
      "capability": {
        "kind": "classify",
        "inputs": { "text": "text" },
        "output": { "label": "text" },
        "confidence": true,
        "abstain": true
      },
      "bound_to": { "base": "qwen3.5-0.8b", "version": "1.0.0", "hash": "7c1f9a2b3d4e5f60" },
      "guard": { "max_delta": 0.15, "cooldown_steps": 50, "confidence_threshold": 0.7 },
      "lineage": { "created": "2026-11-30", "eval": { "acc": 0.82, "n": 120 } },
      "g": 0.62
    },
    {
      "id": "scorer_risk_v1",
      "scope": "base:qwen3.5-0.8b",
      "type": "hybrid",
      "spec": {
        "system": "对订单风险打分，0–100。",
        "examples": [],
        "template": "金额={amount} 区域={region}\nscore:",
        "decode": { "temperature": 0.0 }
      },
      "capability": {
        "kind": "score",
        "inputs": { "text": "text" },
        "output": { "score": "number" },
        "confidence": true,
        "abstain": true
      },
      "bound_to": { "base": "qwen3.5-0.8b", "version": "1.0.0", "hash": "a90c5d1e2f7b4836" },
      "guard": { "max_delta": 0.2, "cooldown_steps": 30, "confidence_threshold": 0.6 },
      "lineage": { "created": "2026-11-28", "eval": { "acc": 0.74, "n": 300 } },
      "g": 0.48
    },
    {
      "id": "extractor_addr_v1",
      "scope": "base:qwen3.5-0.8b",
      "type": "prompt",
      "spec": {
        "system": "从备注抽取地址，缺失则 abstain。",
        "examples": [],
        "template": "备注：{text}\naddr:",
        "decode": { "temperature": 0.0 }
      },
      "capability": {
        "kind": "extract",
        "inputs": { "text": "text" },
        "output": { "addr": "text" },
        "confidence": true,
        "abstain": true
      },
      "bound_to": { "base": "qwen3.5-0.8b", "version": "1.0.0", "hash": "3e8d4a6c9b0f1725" },
      "guard": { "max_delta": 0.1, "cooldown_steps": 50, "confidence_threshold": 0.75 },
      "lineage": { "created": "2026-11-29", "eval": { "acc": 0.69, "n": 64 } },
      "g": 0.31
    },
    {
      "id": "gate_region_v1",
      "scope": "base:qwen3.5-0.8b",
      "type": "gate",
      "spec": {
        "system": "区域门控：判断是否走区域专用提示。",
        "examples": [],
        "template": "区域：{region}\ngate:",
        "decode": { "temperature": 0.0 }
      },
      "capability": {
        "kind": "classify",
        "inputs": { "text": "text" },
        "output": { "label": "text" },
        "confidence": true,
        "abstain": true
      },
      "bound_to": { "base": "qwen3.5-0.8b", "version": "1.0.0", "hash": "c4b2f8e1a6d30957" },
      "guard": { "max_delta": 0.1, "cooldown_steps": 100, "confidence_threshold": 0.8 },
      "lineage": { "created": "2026-11-27", "eval": { "acc": 0.88, "n": 210 } },
      "g": 0.55
    }
  ],
  "g_curve": {
    "label": "门控权重 g（mock，按步采样）",
    "unit": "g",
    "points": [
      { "step": 0, "g": 0.12 },
      { "step": 1, "g": 0.18 },
      { "step": 2, "g": 0.27 },
      { "step": 3, "g": 0.35 },
      { "step": 4, "g": 0.41 },
      { "step": 5, "g": 0.44 },
      { "step": 6, "g": 0.52 },
      { "step": 7, "g": 0.58 },
      { "step": 8, "g": 0.55 },
      { "step": 9, "g": 0.61 },
      { "step": 10, "g": 0.66 },
      { "step": 11, "g": 0.63 },
      { "step": 12, "g": 0.69 },
      { "step": 13, "g": 0.72 },
      { "step": 14, "g": 0.68 },
      { "step": 15, "g": 0.7 },
      { "step": 16, "g": 0.74 },
      { "step": 17, "g": 0.71 },
      { "step": 18, "g": 0.76 },
      { "step": 19, "g": 0.79 },
      { "step": 20, "g": 0.77 },
      { "step": 21, "g": 0.81 },
      { "step": 22, "g": 0.8 },
      { "step": 23, "g": 0.83 }
    ]
  }
},
  "steps": {
  "run": {
    "id": "run_7f3a91c2",
    "started_at": 1764514860.0,
    "pack": "demo@1.0.0",
    "status": "completed",
    "records": 100,
    "rules": 12,
    "duration_ms": 3600
  },
  "steps": [
    {
      "seq": 1,
      "rule_id": "r001_amount_grade",
      "action": "set",
      "detail": { "record_id": 2, "field": "grade", "value": "S", "branch": "amount >= 50000" },
      "state_after": { "grade": "S", "risk_score": 35, "level": null, "note": "胸痛三天，既往高血压", "label": null }
    },
    {
      "seq": 2,
      "rule_id": "r002_region_risk",
      "action": "set",
      "detail": { "record_id": 2, "field": "risk_score", "value": 40, "via": "Arith(risk_score + 5)" },
      "state_after": { "grade": "S", "risk_score": 40, "level": null, "note": "胸痛三天，既往高血压", "label": null }
    },
    {
      "seq": 3,
      "rule_id": "r005_high_risk",
      "action": "set",
      "detail": { "record_id": 2, "field": "note", "value": "人工复核", "via": "Cmp(amount >= 50000)" },
      "state_after": { "grade": "S", "risk_score": 40, "level": null, "note": "人工复核", "label": null }
    },
    {
      "seq": 4,
      "rule_id": "r006_refund_scan",
      "action": "foreach.begin",
      "detail": { "record_id": 2, "table": "orders", "item": "o", "limit": 20, "scanned": 6 },
      "state_after": { "grade": "S", "risk_score": 40, "level": null, "note": "人工复核", "label": null }
    },
    {
      "seq": 5,
      "rule_id": "r006_refund_scan",
      "action": "set",
      "detail": { "record_id": 2, "field": "risk_score", "value": 50, "via": "o.status == 退款 → +10" },
      "state_after": { "grade": "S", "risk_score": 50, "level": null, "note": "人工复核", "label": null }
    },
    {
      "seq": 6,
      "rule_id": "r006_refund_scan",
      "action": "foreach.end",
      "detail": { "record_id": 2, "scanned": 6, "hit": 1 },
      "state_after": { "grade": "S", "risk_score": 50, "level": null, "note": "人工复核", "label": null }
    },
    {
      "seq": 7,
      "rule_id": "r007_medical_classify",
      "action": "skip",
      "detail": {
        "record_id": 2,
        "persona": "judge_medical_v1",
        "capability": "classify",
        "reason": "UNAVAILABLE",
        "fallback": "skip",
        "note": "引擎未连接，infer 降级为 skip 并记录"
      },
      "state_after": { "grade": "S", "risk_score": 50, "level": null, "note": "人工复核", "label": null, "infer": "skipped" }
    },
    {
      "seq": 8,
      "rule_id": "r008_fill_level",
      "action": "set",
      "detail": { "record_id": 2, "field": "level", "value": "未定", "via": "Not(Exists(level))" },
      "state_after": { "grade": "S", "risk_score": 50, "level": "未定", "note": "人工复核", "label": null, "infer": "skipped" }
    },
    {
      "seq": 9,
      "rule_id": "r009_score_bump",
      "action": "set",
      "detail": { "record_id": 2, "field": "risk_score", "value": 51, "op_id": "math.add", "op_version": "1.0.0" },
      "state_after": { "grade": "S", "risk_score": 51, "level": "未定", "note": "人工复核", "label": null, "infer": "skipped" }
    },
    {
      "seq": 10,
      "rule_id": "r011_double_amount",
      "action": "set",
      "detail": { "record_id": 2, "field": "note", "value": "大额双倍", "via": "Arith(amount * 2) > 100000" },
      "state_after": { "grade": "S", "risk_score": 51, "level": "未定", "note": "大额双倍", "label": null, "infer": "skipped" }
    },
    {
      "seq": 11,
      "rule_id": null,
      "action": "stop",
      "detail": { "record_id": 2, "reason": "no_change", "message": "一轮内没有字段被写 → 停止" },
      "state_after": { "grade": "S", "risk_score": 51, "level": "未定", "note": "大额双倍", "label": null, "infer": "skipped" }
    },
    {
      "seq": 12,
      "rule_id": null,
      "action": "finish",
      "detail": { "status": "completed", "wrote": ["grade", "risk_score", "level", "note"], "rule_hits": 8 },
      "state_after": { "grade": "S", "risk_score": 51, "level": "未定", "note": "大额双倍", "label": null, "infer": "skipped" }
    }
  ]
},
  "handshake": {
  "protocol_version": "1.0.0",
  "schema_version": "1.0.0",
  "pack_version": "1.0.0",
  "core_version": "0.1.0-m1",
  "contract_version": "1.0.0",
  "engine": {
    "status": "unavailable",
    "code": "UNAVAILABLE",
    "detail": "命名管道未连接：未找到 MixAI-Engine.exe（mock 数据，不发起真实连接）",
    "checked_at": "2026-11-30T22:30:00+08:00",
    "retries": 3,
    "backoff": "0.5s / 1s / 2s",
    "degraded": "pure 路径照常；infer 降级为 skip 并记入 trace"
  },
  "version_checks": [
    { "name": "protocol_version", "local": "1.0.0", "remote": "1.0.0", "rule": "主版本必须相等", "ok": true },
    { "name": "schema_version", "local": "1.0.0", "remote": "1.0.0", "rule": "等于 CONTRACT_VERSION 主版本", "ok": true },
    { "name": "pack_version", "local": "1.0.0", "remote": "1.0.0", "rule": "与 schema 匹配", "ok": true }
  ],
  "ops_lock": {
    "count": 18,
    "pure": 14,
    "weighted": 4,
    "hash": "9f2c4b7e1a8d3056"
  },
  "model": {
    "file": "qwen3.5-0.8b-Q8_0.gguf",
    "sha256": "e3b0c44298fc1c14…9b8f",
    "quant": "Q8_0",
    "ctx": 4096,
    "kv_type": "q8_0",
    "sampling": { "temperature": 0.0, "top_p": 1.0, "seed": 42 },
    "llama_cpp": "b4821"
  },
  "rpc_methods": [
    { "method": "handshake", "desc": "返回协议/schema/ops/引擎版本", "owner": "A4" },
    { "method": "session.open", "desc": "开会话（含上限判定）", "owner": "A4" },
    { "method": "session.close", "desc": "关会话并释放 KV", "owner": "A4" },
    { "method": "session.snapshot", "desc": "导出会话快照", "owner": "A4" },
    { "method": "session.restore", "desc": "凭快照重建会话", "owner": "A4" },
    { "method": "op.call", "desc": "调算子（pure 本地，weighted 走 B）", "owner": "A4 stub" },
    { "method": "infer", "desc": "判断题入口，返回 label/confidence/abstain 或 unavailable", "owner": "A4 stub" },
    { "method": "ping", "desc": "保活", "owner": "A4" }
  ],
  "error_codes": ["NOT_FOUND", "INVALID", "VERSION_MISMATCH", "UNAVAILABLE", "BUSY", "INTERNAL"],
  "frame": "Content-Length: N\\r\\n\\r\\n<utf8 json>（示例：\\r\\n 为 CRLF 转义）"
}
};
