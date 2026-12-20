/* rules.js —— 02 规则编辑器
 *
 * 作者层（表单）→ 编译层（IR）→ 预览。8 种作者操作只是写法，产物固定为 14 节点 IR。
 * 规则库是纯前端：mock/rules.json + localStorage 覆盖 + 墓碑，「保存」不写后端。
 *
 * 交互约定：
 *   1. chip 是可逆开关：点亮向表单加入一组节点并打上 __chip 标记；点灭只撤销自己加的那一组，
 *      作者原有的同类节点一律不动（此时显示 ◐）。
 *   2. 编辑内容先落 sessionStorage 草稿，切面板 / 刷新回来能恢复。
 *   3. 存储键与旧版保持一致，旧草稿不会丢。
 */
(function (global) {
  'use strict';

  var MX = global.MX;
  var U = MX.util;
  var ir = MX.ir;
  var h = U.h, clear = U.clear, badge = U.badge, pageHead = U.pageHead, card = U.card;

  var ARITH_OPS = ['+', '-', '*', '/', '//', '%', '**'];
  var CMP_OPS = ['==', '!=', '<', '<=', '>', '>='];
  var VALUE_LABEL = { number: '数', text: '文', bool: '真值', null: 'null' };
  var TYPE_LABEL = { Const: '常量', Field: '字段', Arith: '算术', CallOp: '调算子' };
  var ACT_LABEL = { Set: '赋值', If: '如果…就…', Foreach: '遍历数据库', Grade: '分等级' };

  var K_SAVED = 'mx.rules.saved.v1';
  var K_DELETED = 'mx.rules.deleted.v1';
  var K_DRAFT = 'mx.rules.draft.v1:';
  var K_LAST = 'mx.rules.last.v1';

  /* ============================================================ 存储
     隐私模式或配额可能让 Storage 抛错：不吞异常，内存副本兜底；写入失败返回 false，
     由调用方在界面上给出可见错误。 */

  var memory = Object.create(null);

  function area(kind) {
    return kind === 'session' ? global.sessionStorage : global.localStorage;
  }

  function readStore(kind, key) {
    try {
      var a = area(kind);
      if (!a) throw new Error(kind + 'Storage 不可用');
      var v = a.getItem(key);
      if (v != null) return v;
    } catch (err) {
      console.warn('[rules] ' + kind + 'Storage 读取失败，改用内存副本：' + (err && err.message ? err.message : err));
    }
    return Object.prototype.hasOwnProperty.call(memory, key) ? memory[key] : null;
  }

  function writeStore(kind, key, value) {
    memory[key] = value;
    try {
      var a = area(kind);
      if (!a) throw new Error(kind + 'Storage 不可用');
      a.setItem(key, value);
      return true;
    } catch (err) {
      console.warn('[rules] ' + kind + 'Storage 写入失败：' + (err && err.message ? err.message : err));
      return false;
    }
  }

  function removeStore(kind, key) {
    delete memory[key];
    try {
      var a = area(kind);
      if (a) a.removeItem(key);
    } catch (err) {
      console.warn('[rules] ' + kind + 'Storage 删除失败：' + (err && err.message ? err.message : err));
    }
  }

  function readJSON(kind, key, dflt) {
    var raw = readStore(kind, key);
    if (raw == null) return dflt;
    try {
      return JSON.parse(raw);
    } catch (err) {
      console.warn('[rules] 本地数据损坏，已忽略 ' + key + '：' + (err && err.message ? err.message : err));
      removeStore(kind, key);
      return dflt;
    }
  }

  /* ============================================================ 小构造器 */

  function num(v) { return { type: 'Const', value: { kind: 'number', data: v } }; }
  function txt(v) { return { type: 'Const', value: { kind: 'text', data: v } }; }
  function field(n) { return { type: 'Field', name: n }; }

  function defaultConst(kind) {
    if (kind === 'text') return { kind: 'text', data: '' };
    if (kind === 'bool') return { kind: 'bool', data: true };
    if (kind === 'null') return { kind: 'null', data: null };
    return { kind: 'number', data: 0 };
  }

  function blankValue(type) {
    if (type === 'Field') return field('amount');
    if (type === 'Arith') return { type: 'Arith', op: '+', args: [num(0), num(0)] };
    if (type === 'CallOp') return { type: 'CallOp', op_id: 'math.add', inputs: { a: num(0), b: num(0) }, params: {} };
    return { type: 'Const', value: { kind: 'number', data: 0 } };
  }

  function blankCond(kind) {
    if (kind === 'Exists') return { type: 'Exists', field: 'region' };
    if (kind === 'None') return { type: 'Not', arg: { type: 'Exists', field: 'grade' } };
    if (kind === 'And') return { type: 'And', args: [] };
    if (kind === 'Or') return { type: 'Or', args: [] };
    return { type: 'Cmp', op: '>=', left: field('amount'), right: num(10000) };
  }

  function blankAct(kind) {
    if (kind === 'If') {
      return {
        type: 'If',
        cond: { type: 'Cmp', op: '>=', left: field('amount'), right: num(50000) },
        then: [{ type: 'Set', field: 'grade', value: txt('S') }],
        otherwise: []
      };
    }
    if (kind === 'Foreach') {
      // 契约：Foreach 内深度 1，且内层只开放「赋值」，模板里也只放 Set
      return {
        type: 'Foreach', table: 'orders', item: 'o', limit: 20,
        do: [{
          type: 'Set', field: 'risk_score',
          value: { type: 'Arith', op: '+', args: [field('risk_score'), num(10)] }
        }]
      };
    }
    if (kind === 'Grade') {
      return {
        type: 'Grade', source: 'amount', target: 'grade',
        levels: [{ min: 10000, label: 'A' }, { min: 50000, label: 'S' }],
        fallback: 'B'
      };
    }
    return { type: 'Set', field: 'level', value: txt('优先') };
  }

  /* ============================================================ 深拷贝 / 归一化 */

  function clone(v) { return JSON.parse(JSON.stringify(v)); }

  // __chip / __chipMeta 是 chip 自己的内部标记，绝不写进 IR 与规则库
  function cleanRuleValue(v) {
    if (Array.isArray(v)) return v.map(cleanRuleValue);
    if (v && typeof v === 'object') {
      var out = {};
      Object.keys(v).forEach(function (k) {
        if (k.indexOf('__chip') === 0) return;
        out[k] = cleanRuleValue(v[k]);
      });
      return out;
    }
    return v;
  }

  // 与键顺序无关的稳定序列化：脏判定只认内容，不认字段书写顺序
  function stable(v) {
    if (Array.isArray(v)) return '[' + v.map(stable).join(',') + ']';
    if (v && typeof v === 'object') {
      var keys = Object.keys(v).filter(function (k) { return v[k] !== undefined; }).sort();
      return '{' + keys.map(function (k) { return JSON.stringify(k) + ':' + stable(v[k]); }).join(',') + '}';
    }
    return JSON.stringify(v === undefined ? null : v);
  }

  /* ============================================================ 状态 */

  var MOCK = [];        // mock/rules.json 原始副本
  var RULES = [];       // mock + 本机覆盖 − 墓碑
  var S = null;         // 当前编辑状态（作者层，节点上可能带 __chip）
  var BASE = null;      // 当前规则已保存版本
  var BASE_JSON = '';   // BASE 的稳定序列化
  var CUR = '';
  var dirty = false;
  var refs = {};
  var draftTimer = null;
  var copyTimer = null;
  var lastJson = '';
  var disposed = false;
  var renderSeq = 0;
  var openModals = [];
  var openToasts = [];

  function makeState(id, priority) {
    return {
      id: id || 'r013_new_rule',
      priority: priority == null ? 130 : priority,
      description: '金额 ≥1 万 → 等级「优先」',
      gate: null,
      group: 'default',
      combine: 'And',
      conds: [{ type: 'Cmp', op: '>=', left: field('amount'), right: num(10000) }],
      acts: [{ type: 'Set', field: 'level', value: txt('优先') }]
    };
  }

  function stateFromRule(rule) {
    var r = clone(rule || {});
    var conds = [];
    var combine = 'And';
    var when = r.when;
    if (when && (when.type === 'And' || when.type === 'Or')) {
      combine = when.type;
      conds = (when.args || []).slice();
    } else if (when && !(when.type === 'Const' && when.value && when.value.kind === 'bool' && when.value.data === true)) {
      conds = [when];
    }
    return {
      id: r.id == null ? '' : String(r.id),
      priority: r.priority == null ? 0 : Number(r.priority) || 0,
      description: r.description == null ? '' : String(r.description),
      gate: r.gate == null || r.gate === '' ? null : String(r.gate),
      group: r.group || 'default',
      combine: combine,
      conds: conds,
      acts: (r.do || []).slice()
    };
  }

  /* ============================================================ 编译 */

  function gradeChain(g) {
    var levels = (g.levels || []).slice()
      .filter(function (l) { return String(l.label || '').trim() !== ''; })
      .sort(function (a, b) { return Number(a.min) - Number(b.min); });
    var fallbackTxt = String(g.fallback == null ? '' : g.fallback);
    var acc = [{ type: 'Set', field: g.target || 'grade', value: txt(fallbackTxt) }];
    levels.forEach(function (l) {
      acc = [{
        type: 'If',
        cond: { type: 'Cmp', op: '>=', left: field(g.source || 'amount'), right: num(Number(l.min) || 0) },
        then: [{ type: 'Set', field: g.target || 'grade', value: txt(l.label) }],
        otherwise: acc
      }];
    });
    return acc;
  }

  function compileActs(list) {
    var out = [];
    (list || []).forEach(function (a) {
      if (!a) return;
      if (a.type === 'Grade') {
        gradeChain(a).forEach(function (x) { out.push(cleanRuleValue(x)); });
      } else if (a.type === 'Set') {
        out.push({ type: 'Set', field: a.field, value: cleanRuleValue(a.value) });
      } else if (a.type === 'If') {
        out.push({
          type: 'If',
          cond: a.cond ? cleanRuleValue(a.cond) : { type: 'Const', value: { kind: 'bool', data: true } },
          then: compileActs(a.then),
          otherwise: compileActs(a.otherwise)
        });
      } else if (a.type === 'Foreach') {
        out.push({
          type: 'Foreach', table: a.table, item: a.item,
          do: compileActs(a.do),
          limit: a.limit === '' || a.limit == null ? null : Number(a.limit)
        });
      } else {
        // 表单不覆盖的动作（Call / Infer 等）原样保留，不能悄悄丢
        out.push(cleanRuleValue(a));
      }
    });
    return out;
  }

  function compileRule(st) {
    var conds = (st.conds || []).filter(Boolean).map(cleanRuleValue);
    var when = conds.length === 0
      ? { type: 'Const', value: { kind: 'bool', data: true } }
      : conds.length === 1 ? conds[0] : { type: st.combine === 'Or' ? 'Or' : 'And', args: conds };
    return {
      id: String(st.id || '').trim(),
      priority: Number(st.priority) || 0,
      when: when,
      do: compileActs(st.acts),
      description: st.description || '',
      gate: st.gate == null || st.gate === '' ? null : String(st.gate),
      group: st.group || 'default'
    };
  }

  function collectKinds() {
    var kinds = new Set();
    function walkNode(n) {
      if (!n || typeof n !== 'object') return;
      kinds.add(n.type);
      if (n.type === 'Cmp') { walkNode(n.left); walkNode(n.right); }
      else if (n.type === 'Arith') (n.args || []).forEach(walkNode);
      else if (n.type === 'And' || n.type === 'Or') (n.args || []).forEach(walkNode);
      else if (n.type === 'Not') walkNode(n.arg);
      else if (n.type === 'CallOp') Object.keys(n.inputs || {}).forEach(function (k) { walkNode(n.inputs[k]); });
    }
    function walkActs(list) {
      (list || []).forEach(function (a) {
        if (!a) return;
        kinds.add(a.type);
        if (a.type === 'Set') walkNode(a.value);
        else if (a.type === 'If') { walkNode(a.cond); walkActs(a.then); walkActs(a.otherwise); }
        else if (a.type === 'Foreach') walkActs(a.do);
      });
    }
    (S.conds || []).forEach(walkNode);
    walkActs(S.acts);
    // 多条顶层条件会被编译成 And(args) / Or(args)，chip 必须跟着亮，否则和 IR 对不上
    if ((S.conds || []).filter(Boolean).length >= 2) kinds.add(S.combine === 'Or' ? 'Or' : 'And');
    return kinds;
  }

  function countGrades() {
    var n = 0;
    (function walk(list) {
      (list || []).forEach(function (a) {
        if (!a) return;
        if (a.type === 'Grade') { n++; return; }
        if (a.type === 'If') { walk(a.then); walk(a.otherwise); }
        else if (a.type === 'Foreach') walk(a.do);
      });
    })(S.acts);
    return n;
  }

  /* ============================================================ 值编辑器 */

  function valueEditor(node, onChange, opts) {
    opts = opts || {};
    var types = opts.types || ['Const', 'Field', 'Arith', 'CallOp'];
    var box = h('span', { class: 've' });
    var cur = node;

    function emit() { onChange(cur); }

    function draw() {
      clear(box);

      var typeSel = h('select', {
        class: 'select ve-type',
        title: '值节点类型',
        on: { change: function () { cur = blankValue(typeSel.value); emit(); draw(); } }
      }, types.map(function (t) {
        return h('option', { value: t, selected: cur.type === t, text: TYPE_LABEL[t] || t });
      }));
      box.appendChild(typeSel);

      if (cur.type === 'Const') {
        var v = cur.value || (cur.value = defaultConst('number'));
        var kindSel = h('select', {
          class: 'select ve-kind',
          title: '值类型（6 种 + null）',
          on: { change: function () { cur.value = defaultConst(kindSel.value); emit(); draw(); } }
        }, ['number', 'text', 'bool', 'null'].map(function (k) {
          return h('option', { value: k, selected: v.kind === k, text: VALUE_LABEL[k] });
        }));
        box.appendChild(kindSel);

        if (v.kind === 'number') {
          var numIn = h('input', {
            class: 'input mono ve-num', type: 'number', step: 'any', value: v.data,
            on: { input: function () { var n = Number(numIn.value); v.data = isFinite(n) ? n : 0; emit(); } }
          });
          box.appendChild(numIn);
        } else if (v.kind === 'text') {
          var txtIn = h('input', {
            class: 'input', value: v.data, placeholder: '文本',
            on: { input: function () { v.data = txtIn.value; emit(); } }
          });
          box.appendChild(txtIn);
        } else if (v.kind === 'bool') {
          var boolSel = h('select', {
            class: 'select',
            on: { change: function () { v.data = boolSel.value === 'true'; emit(); } }
          }, h('option', { value: 'true', selected: v.data === true, text: 'true' }),
            h('option', { value: 'false', selected: v.data === false, text: 'false' }));
          box.appendChild(boolSel);
        } else {
          box.appendChild(h('span', { class: 'hint', text: 'null（由算子的 null_policy 决定）' }));
        }
      } else if (cur.type === 'Field') {
        var nameIn = h('input', {
          class: 'input mono', value: cur.name, placeholder: '字段名',
          on: { input: function () { cur.name = nameIn.value; emit(); } }
        });
        box.appendChild(nameIn);
      } else if (cur.type === 'Arith') {
        if (!cur.args || cur.args.length < 2) cur.args = [num(0), num(0)];
        var opSel = h('select', {
          class: 'select',
          on: { change: function () { cur.op = opSel.value; emit(); } }
        }, ARITH_OPS.map(function (o) {
          return h('option', { value: o, selected: cur.op === o, text: o });
        }));
        box.appendChild(opSel);
        box.appendChild(valueEditor(cur.args[0], function (nv) { cur.args[0] = nv; emit(); }, { types: ['Const', 'Field'] }));
        box.appendChild(valueEditor(cur.args[1], function (nv) { cur.args[1] = nv; emit(); }, { types: ['Const', 'Field'] }));
      } else {
        cur.inputs = cur.inputs || {};
        var opIdIn = h('input', {
          class: 'input mono ve-opid', value: cur.op_id, placeholder: 'math.add',
          on: { input: function () { cur.op_id = opIdIn.value; emit(); } }
        });
        box.appendChild(opIdIn);
        ['a', 'b'].forEach(function (k) {
          box.appendChild(h('span', { class: 'hint', text: k + '=' }));
          box.appendChild(valueEditor(cur.inputs[k] || (cur.inputs[k] = num(0)),
            function (nv) { cur.inputs[k] = nv; emit(); }, { types: ['Const', 'Field'] }));
        });
      }
    }

    draw();
    return box;
  }

  /* ============================================================ 条件编辑器 */

  function conditionEditor(node, onChange, depth) {
    depth = depth || 0;
    var box = h('div', { class: 'rules-cond' });
    var head = h('div', { class: 'rules-cond-head' });
    var body = h('div', { class: 'rules-cond-body' });
    box.appendChild(head);
    box.appendChild(body);
    var cur = node;

    // Not(Exists) 在作者层叫「无」；未知类型原样显示，避免被误当成 Cmp 改坏
    function kindOf(n) { return n.type === 'Not' ? 'None' : n.type; }

    function drawHead() {
      clear(head);
      var kind = kindOf(cur);
      var kinds = [['Cmp', '比较'], ['Exists', '有'], ['None', '无']];
      if (depth < 2) kinds.push(['And', '分组 · 且'], ['Or', '分组 · 或']);
      if (!kinds.some(function (k) { return k[0] === kind; })) kinds.push([kind, kind]);

      var sel = h('select', {
        class: 'select',
        on: {
          change: function () {
            cur = blankCond(sel.value);
            onChange(cur);
            drawHead();
            drawBody();
          }
        }
      }, kinds.map(function (k) {
        return h('option', { value: k[0], selected: kind === k[0], text: k[1] });
      }));
      head.appendChild(sel);
      if (cur.type === 'Not') head.appendChild(h('span', { class: 'hint', text: 'IR: Not(arg) · 无 = Not(Exists)' }));
      if (cur.type === 'And' || cur.type === 'Or') head.appendChild(badge(depth + 1 + ' 层', 'mono'));
    }

    function drawBody() {
      clear(body);
      var hint = h('div', { class: 'hint' });

      function touch() {
        onChange(cur);
        hint.textContent = '当前：' + ir.condText(cur);
      }

      if (cur.type === 'Cmp') {
        var opSel = h('select', {
          class: 'select ve-cmp', title: '比较运算符',
          on: { change: function () { cur.op = opSel.value; touch(); } }
        }, CMP_OPS.map(function (o) {
          return h('option', { value: o, selected: cur.op === o, text: o });
        }));
        body.appendChild(h('div', { class: 'rules-inline' },
          valueEditor(cur.left, function (v) { cur.left = v; touch(); }),
          opSel,
          valueEditor(cur.right, function (v) { cur.right = v; touch(); })));
        body.appendChild(hint);
        hint.textContent = '当前：' + ir.condText(cur);
      } else if (cur.type === 'Exists') {
        var fIn = h('input', {
          class: 'input mono', value: cur.field, placeholder: '字段名',
          on: { input: function () { cur.field = fIn.value; touch(); } }
        });
        body.appendChild(h('div', { class: 'rules-inline' },
          h('span', { class: 'hint', text: '字段' }), fIn,
          h('span', { class: 'hint', text: '只看存在性，不看值' })));
        body.appendChild(hint);
        hint.textContent = '当前：' + ir.condText(cur);
      } else if (cur.type === 'Not') {
        body.appendChild(h('div', { class: 'hint', text: '取反节点由「无」生成：Not(Exists(field))' }));
      } else if (cur.type === 'And' || cur.type === 'Or') {
        cur.args = cur.args || [];
        body.appendChild(h('div', { class: 'rules-group' },
          h('div', { class: 'rules-inline' },
            h('span', { class: 'badge badge-mono', text: cur.type }),
            h('span', { class: 'hint', text: '可嵌套，深度上限 2' })),
          condListEditor(cur.args, depth + 1)));
      } else {
        body.appendChild(h('div', { class: 'hint', text: '条件节点「' + cur.type + '」不在表单覆盖范围，保存时原样保留' }));
        body.appendChild(hint);
        hint.textContent = '当前：' + ir.condText(cur);
      }
    }

    drawHead();
    drawBody();
    return box;
  }

  function condListEditor(list, depth) {
    var wrap = h('div', { class: 'rules-cond-list' });

    function refresh() {
      clear(wrap);
      list.forEach(function (n, i) {
        wrap.appendChild(h('div', { class: 'rules-row' },
          conditionEditor(n, function (nn) {
            list[i] = carryMark(list[i], nn);
            updatePreview();
          }, depth),
          h('button', {
            class: 'icon-btn', type: 'button', title: '删除该条件',
            on: { click: function () { list.splice(i, 1); refresh(); updatePreview(); } }
          }, '×')));
      });
      if (list.length === 0) {
        wrap.appendChild(U.empty('还没有条件', '空条件会编译成 Const(true)'));
      }

      var add = h('div', { class: 'rules-inline' },
        ['Cmp', 'Exists', 'None'].map(function (k) {
          return h('button', {
            class: 'btn btn-sm', type: 'button',
            on: { click: function () { list.push(blankCond(k)); refresh(); updatePreview(); } }
          }, '+ ' + (k === 'Cmp' ? '比较' : k === 'Exists' ? '有' : '无'));
        }));
      if (depth < 2) {
        add.appendChild(h('button', {
          class: 'btn btn-sm', type: 'button',
          on: { click: function () { list.push(blankCond('And')); refresh(); updatePreview(); } }
        }, '+ 分组(且)'));
      }
      wrap.appendChild(add);
    }

    refresh();
    return wrap;
  }

  /* ============================================================ 动作编辑器 */

  // 内层动作列表（If.then / Foreach.do）只开放「赋值」
  function setListEditor(list) {
    var wrap = h('div', { class: 'stack tight' });

    function refresh() {
      clear(wrap);
      list.forEach(function (a, i) {
        var del = h('button', {
          class: 'icon-btn', type: 'button', title: '删除',
          on: { click: function () { list.splice(i, 1); refresh(); updatePreview(); } }
        }, '×');

        if (!a || a.type !== 'Set') {
          // 遇到别的节点不崩，给出提示让作者自己删
          wrap.appendChild(h('div', { class: 'rules-inline' },
            h('span', { class: 'hint', text: '内层仅允许「赋值」，当前是 ' + (a ? a.type : '?') }),
            del));
          return;
        }

        wrap.appendChild(h('div', { class: 'rules-inline' },
          h('span', { class: 'hint', text: '赋值' }),
          h('input', {
            class: 'input mono rules-set-field', value: a.field, placeholder: '字段',
            on: { input: function (ev) { a.field = ev.target.value; updatePreview(); } }
          }),
          h('span', { class: 'hint', text: '=' }),
          valueEditor(a.value || (a.value = num(0)), function (v) { a.value = v; updatePreview(); }),
          del));
      });
      wrap.appendChild(h('button', {
        class: 'btn btn-sm', type: 'button',
        on: { click: function () { list.push({ type: 'Set', field: 'note', value: txt('') }); refresh(); updatePreview(); } }
      }, '+ 赋值'));
    }

    refresh();
    return wrap;
  }

  function actionEditor(node, onChange, depth) {
    var box = h('div', { class: 'rules-act' });
    var head = h('div', { class: 'rules-act-head' });
    var body = h('div', { class: 'rules-act-body' });
    box.appendChild(head);
    box.appendChild(body);
    var cur = node;

    function drawHead() {
      clear(head);
      var kinds = ['Set', 'If', 'Foreach', 'Grade'].filter(function (k) {
        return depth >= 1 ? (k === 'Set' || k === 'Grade') : true;
      });
      if (kinds.indexOf(cur.type) < 0) kinds.push(cur.type);
      var sel = h('select', {
        class: 'select',
        on: {
          change: function () {
            cur = blankAct(sel.value);
            onChange(cur);
            drawHead();
            drawBody();
          }
        }
      }, kinds.map(function (k) {
        return h('option', { value: k, selected: cur.type === k, text: ACT_LABEL[k] || k });
      }));
      head.appendChild(sel);
      head.appendChild(h('span', { class: 'badge badge-mono', text: cur.type }));
    }

    function drawBody() {
      clear(body);

      if (cur.type === 'Set') {
        body.appendChild(h('div', { class: 'rules-inline' },
          h('span', { class: 'hint', text: '写入字段' }),
          h('input', {
            class: 'input mono rules-set-field', value: cur.field, placeholder: 'level',
            on: { input: function (ev) { cur.field = ev.target.value; updatePreview(); } }
          }),
          h('span', { class: 'hint', text: '=' }),
          valueEditor(cur.value, function (v) { cur.value = v; updatePreview(); })));
      } else if (cur.type === 'If') {
        cur.then = Array.isArray(cur.then) ? cur.then : [];
        body.appendChild(h('div', { class: 'hint', text: '当条件成立时执行 then；otherwise 留空（IR 里为 []）' }));
        body.appendChild(h('div', { class: 'rules-group' },
          h('div', { class: 'rules-inline' },
            h('span', { class: 'badge badge-mono', text: 'if' }),
            h('span', { class: 'badge badge-mono', text: 'cond' })),
          conditionEditor(cur.cond, function (c) { cur.cond = c; updatePreview(); }, depth + 1),
          h('div', { class: 'rules-inline' },
            h('span', { class: 'badge badge-mono', text: 'then' }),
            h('span', { class: 'hint', text: '内部动作只开放「赋值」以限制嵌套' })),
          setListEditor(cur.then)));
      } else if (cur.type === 'Foreach') {
        cur.do = Array.isArray(cur.do) ? cur.do : [];
        body.appendChild(h('div', { class: 'form-grid cols-4' },
          h('label', { class: 'field' }, h('span', { class: 'field-label', text: '表' }),
            h('select', {
              class: 'select',
              on: { change: function (ev) { cur.table = ev.target.value; updatePreview(); } }
            }, ['orders', 'deals'].map(function (t) {
              return h('option', { value: t, selected: cur.table === t, text: t });
            }))),
          h('label', { class: 'field' }, h('span', { class: 'field-label', text: '行别名 item' }),
            h('input', {
              class: 'input mono', value: cur.item,
              on: { input: function (ev) { cur.item = ev.target.value; updatePreview(); } }
            })),
          h('label', { class: 'field' }, h('span', { class: 'field-label', text: 'limit' }),
            h('input', {
              class: 'input mono', type: 'number', value: cur.limit == null ? '' : cur.limit,
              on: { input: function (ev) { cur.limit = ev.target.value === '' ? null : Number(ev.target.value); updatePreview(); } }
            })),
          h('div', { class: 'field' }, h('span', { class: 'field-label', text: '嵌套' }),
            h('span', { class: 'hint', text: 'Foreach 内部不允许再 Foreach（深度 1）' }))));
        body.appendChild(h('div', { class: 'rules-inline' },
          h('span', { class: 'badge badge-mono', text: 'do' }),
          h('span', { class: 'hint', text: '内部动作只开放「赋值」' })));
        body.appendChild(setListEditor(cur.do));
      } else if (cur.type === 'Grade') {
        body.appendChild(h('div', { class: 'form-grid cols-2' },
          h('label', { class: 'field' }, h('span', { class: 'field-label', text: '依据字段' }),
            h('input', {
              class: 'input mono', value: cur.source,
              on: { input: function (ev) { cur.source = ev.target.value; updatePreview(); } }
            })),
          h('label', { class: 'field' }, h('span', { class: 'field-label', text: '写入字段' }),
            h('input', {
              class: 'input mono', value: cur.target,
              on: { input: function (ev) { cur.target = ev.target.value; updatePreview(); } }
            }))));

        body.appendChild(h('div', { class: 'hint', text: '档位（按 min 升序编译成 If 链，先判高档）' }));
        var lv = h('div', { class: 'rules-levels' });
        (cur.levels || []).forEach(function (l, i) {
          lv.appendChild(h('div', { class: 'rules-level-row' },
            h('input', {
              class: 'input mono', type: 'number', value: l.min, placeholder: '阈值',
              on: { input: function (ev) { l.min = Number(ev.target.value) || 0; updatePreview(); } }
            }),
            h('input', {
              class: 'input', value: l.label, placeholder: '标签',
              on: { input: function (ev) { l.label = ev.target.value; updatePreview(); } }
            }),
            h('button', {
              class: 'icon-btn', type: 'button', title: '删除档位',
              on: { click: function () { cur.levels.splice(i, 1); drawBody(); updatePreview(); } }
            }, '×')));
        });
        lv.appendChild(h('button', {
          class: 'btn btn-sm', type: 'button',
          on: {
            click: function () {
              cur.levels = cur.levels || [];
              cur.levels.push({ min: 0, label: '' });
              drawBody();
              updatePreview();
            }
          }
        }, '+ 档位'));
        body.appendChild(lv);

        body.appendChild(h('label', { class: 'field' },
          h('span', { class: 'field-label', text: '兜底标签（全部不满足）' }),
          h('input', {
            class: 'input', value: cur.fallback,
            on: { input: function (ev) { cur.fallback = ev.target.value; updatePreview(); } }
          })));

        body.appendChild(h('div', { class: 'notice' },
          '这一块不会作为自定义节点进入 IR：预览里已经是 ' + gradeChain(cur).length +
          ' 层 If + Set 的链（对应「分等级 = 多条 Cmp 组成的 If 链」）。'));
      } else {
        body.appendChild(h('div', { class: 'hint', text: '动作「' + cur.type + '」由子体/算子执行，表单不覆盖；保存时原样保留，右侧预览可见。' }));
        if (cur.type === 'Infer') {
          body.appendChild(h('div', { class: 'rules-inline' },
            h('span', { class: 'hint', text: 'capability=' + cur.capability + ' · persona=' + cur.persona + ' · output=' + cur.output })));
        }
      }
    }

    drawHead();
    drawBody();
    return box;
  }

  /* ============================================================ chip 的增删
     chip 只对「点亮时自己加进来的那一部分」负责：加节点时打 __chip=key（且或组另记
     __chipMeta.combine 作建立时快照）；点灭只撤销带该标记的节点（且或组原位解包回它的
     args），作者原有的同类节点一律不动。任一 chip 开→关后，IR 必然回到点击前的字节。 */

  function chipMarkCount(key) {
    var n = 0;
    (function walkConds(list) {
      (list || []).forEach(function (c) {
        if (!c) return;
        if (c.__chip === key) { n += 1; return; }
        if ((c.type === 'And' || c.type === 'Or') && Array.isArray(c.args)) walkConds(c.args);
      });
    })(S && S.conds);
    (function walkActs(list) {
      (list || []).forEach(function (a) {
        if (!a) return;
        if (a.__chip === key) { n += 1; return; }
        if (a.type === 'If') { walkActs(a.then); walkActs(a.otherwise); }
        else if (a.type === 'Foreach') walkActs(a.do);
      });
    })(S && S.acts);
    return n;
  }

  function dropMarkedConds(list, key, meta) {
    var n = 0;
    for (var i = list.length - 1; i >= 0; i--) {
      var node = list[i];
      if (!node) continue;
      if (node.__chip === key) {
        if ((node.type === 'And' || node.type === 'Or') && Array.isArray(node.args)) {
          if (meta && node.__chipMeta && node.__chipMeta.combine) meta.combine = node.__chipMeta.combine;
          var args = node.args.filter(Boolean);
          Array.prototype.splice.apply(list, [i, 1].concat(args));
        } else {
          list.splice(i, 1);
        }
        n += 1;
        continue;
      }
      if ((node.type === 'And' || node.type === 'Or') && Array.isArray(node.args)) n += dropMarkedConds(node.args, key, meta);
    }
    return n;
  }

  function dropMarkedActs(list, key) {
    var n = 0;
    for (var i = list.length - 1; i >= 0; i--) {
      var a = list[i];
      if (!a) continue;
      if (a.__chip === key) { list.splice(i, 1); n += 1; continue; }
      if (a.type === 'If') { n += dropMarkedActs(a.then, key); n += dropMarkedActs(a.otherwise, key); }
      else if (a.type === 'Foreach') n += dropMarkedActs(a.do, key);
    }
    return n;
  }

  // 改节点类型时 blankCond/blankAct 会换新对象，标记必须跟着走，
  // 否则「点亮 → 改字段 → 点灭」会认不出自己加的节点
  function carryMark(prev, node) {
    if (!node || typeof node !== 'object') return node;
    if (prev && typeof prev === 'object') {
      if (prev.__chip != null && node.__chip == null) node.__chip = prev.__chip;
      if (prev.__chipMeta != null && node.__chipMeta == null) node.__chipMeta = prev.__chipMeta;
    }
    return node;
  }

  function gradePresent() { return countGrades() > 0; }

  var CHIPS = [
    {
      key: 'If', name: '如果就', ir: 'If(cond, then) / 规则 when·do',
      // 分等级的编译产物也是 If 链，所以它也会点亮「如果就」
      test: function (k) { return k.has('If') || gradePresent(); },
      on: function () { var a = blankAct('If'); a.__chip = 'If'; S.acts.push(a); }
    },
    {
      key: 'AndOr', name: '且或', ir: 'And / Or（可嵌套）',
      test: function (k) { return k.has('And') || k.has('Or'); },
      on: function () {
        var group = { type: S.combine === 'Or' ? 'Or' : 'And', args: (S.conds || []).slice() };
        group.__chip = 'AndOr';
        group.__chipMeta = { combine: S.combine };
        S.conds = [group];
      }
    },
    {
      key: 'Exists', name: '有无', ir: 'Exists(field)',
      test: function (k) { return k.has('Exists'); },
      on: function () { var c = blankCond('Exists'); c.__chip = 'Exists'; S.conds.push(c); }
    },
    {
      key: 'Cmp', name: '比较', ir: 'Cmp(op, left, right)',
      test: function (k) { return k.has('Cmp') || gradePresent(); },
      on: function () { var c = blankCond('Cmp'); c.__chip = 'Cmp'; S.conds.push(c); }
    },
    {
      key: 'Arith', name: '算术', ir: 'Arith / CallOp(math.*)',
      test: function (k) { return k.has('Arith') || k.has('CallOp'); },
      on: function () {
        var c = {
          type: 'Cmp', op: '>', left: field('amount'),
          right: { type: 'Arith', op: '*', args: [field('amount'), num(2)] }
        };
        c.__chip = 'Arith';
        S.conds.push(c);
      }
    },
    {
      key: 'Grade', name: '分等级', ir: '多条 Cmp 组成的 If 链',
      test: function (k) { return k.has('Grade'); },
      on: function () { var a = blankAct('Grade'); a.__chip = 'Grade'; S.acts.push(a); }
    },
    {
      key: 'Foreach', name: '遍历数据库', ir: 'Foreach(table, item, do)',
      test: function (k) { return k.has('Foreach'); },
      on: function () { var a = blankAct('Foreach'); a.__chip = 'Foreach'; S.acts.push(a); }
    },
    {
      key: 'Set', name: '赋值', ir: 'Set(field, value)',
      test: function (k) { return k.has('Set') || gradePresent(); },
      on: function () { var a = blankAct('Set'); a.__chip = 'Set'; S.acts.push(a); }
    }
  ];

  /* ============================================================ 校验 / 预览 */

  function validation(rule, kinds) {
    var out = [];
    var seen = new Set();
    function add(msg) { if (!seen.has(msg)) { seen.add(msg); out.push(msg); } }

    if (!rule.id) add('规则 id 为空（保存会被拦下）');
    if (!rule.do.length) add('do 为空：这条规则不会产生任何写入');
    if ((S.conds || []).filter(Boolean).length === 0) add('条件为空：when 编译为 Const(true)');
    if (kinds.has('Field') && !hasNamedField()) add('存在空字段名（Field / Set.field）');
    if (kinds.has('Foreach') && rule.do.some(function (a) { return a.type === 'Foreach' && (!a.table || !a.item); })) {
      add('Foreach 缺 table 或 item');
    }
    return out;

    function hasNamedField() {
      var ok = true;
      function walk(n) {
        if (!n || typeof n !== 'object') return;
        if (n.type === 'Field' && !String(n.name || '').trim()) ok = false;
        if (n.type === 'Cmp') { walk(n.left); walk(n.right); }
        if (n.type === 'Arith') (n.args || []).forEach(walk);
        if (n.type === 'And' || n.type === 'Or') (n.args || []).forEach(walk);
        if (n.type === 'Not') walk(n.arg);
        if (n.type === 'CallOp') Object.keys(n.inputs || {}).forEach(function (k) { walk(n.inputs[k]); });
      }
      function walkActs(list) {
        (list || []).forEach(function (a) {
          if (!a) return;
          if (a.type === 'Set') { if (!String(a.field || '').trim()) ok = false; walk(a.value); }
          if (a.type === 'If') { walk(a.cond); walkActs(a.then); }
          if (a.type === 'Foreach') walkActs(a.do);
        });
      }
      S.conds.forEach(walk);
      walkActs(S.acts);
      return ok;
    }
  }

  function renderValidation(rule) {
    if (!refs.warn) return;
    var kinds = collectKinds();
    var warns = validation(rule, kinds);
    clear(refs.warn);
    if (warns.length) {
      refs.warn.appendChild(h('div', { class: 'notice notice-warn rules-warn' },
        h('div', {}, h('b', {}, '编译提示（' + warns.length + '）')),
        h('ul', { class: 'rules-warn-list' }, warns.map(function (w) { return h('li', { text: w }); }))));
    } else {
      refs.warn.appendChild(h('div', { class: 'notice notice-ok' },
        h('b', {}, '校验通过'), ' · 8 种操作均已落到 IR；可直接交给 A1 的解析器。'));
    }
  }

  function updatePreview() {
    if (!S || disposed) return;
    var rule = compileRule(S);
    var text = JSON.stringify(rule, null, 2);
    lastJson = text;
    if (refs.pre) {
      refs.pre.textContent = text;
      refs.meta.textContent = text.split('\n').length + ' 行 · ' + new Blob([text]).size +
        ' 字节 · Rule（14 节点 IR）';
    }
    syncChips();
    renderValidation(rule);
    markDirty();
  }

  /* ============================================================ chip 卡片 */

  function chipsCard() {
    var box = h('div', { class: 'op-chips' });
    refs.chips = CHIPS.map(function (def) {
      var dot = h('span', { class: 'op-chip-dot', 'aria-hidden': 'true', text: '○' });
      var el = h('button', {
        class: 'op-chip', type: 'button', title: 'IR: ' + def.ir,
        'aria-pressed': 'false',
        on: { click: function () { toggleChip(def); } }
      }, dot, def.name);
      box.appendChild(el);
      return { el: el, dot: dot, def: def };
    });
    return card('8 种作者操作',
      '点亮 = 向表单加入一组该操作节点（✓ 可点灭，只撤销自己加的那组）；◐ = 类型来自规则原有节点，chip 不会删它',
      h('div', { class: 'stack' },
        box,
        h('div', { class: 'hint', text: '操作只是作者层：编译产物固定为 14 节点 IR，不含 while、不允许条件里调 Infer。分等级会编译成 If + Cmp + Set 链，因此也会让「如果就 / 比较 / 赋值」变亮——这时它们是 ◐ 半亮，点一下不会删掉作者写的节点。' })));
  }

  function syncChips() {
    if (!refs.chips) return;
    var kinds = collectKinds();
    refs.chips.forEach(function (c) {
      var on = !!c.def.test(kinds);
      var own = chipMarkCount(c.def.key) > 0;
      c.el.classList.toggle('is-on', on);
      c.el.classList.toggle('is-partial', on && !own);
      c.dot.textContent = own ? '✓' : (on ? '◐' : '○');
      c.el.setAttribute('aria-pressed', on ? 'true' : 'false');
      c.el.title = 'IR: ' + c.def.ir;
    });
  }

  function snapshotState() { return JSON.parse(JSON.stringify(S)); }

  function toggleChip(def) {
    if (!S || disposed) return;
    var kinds = collectKinds();
    if (def.test(kinds)) {
      chipOff(def);
      return;
    }
    def.on();
    rebuildForm();
    updatePreview();
    if (!def.test(collectKinds())) {
      setStatus('「' + def.name + '」没能点亮：当前表单结构不允许插入该节点', 'err');
      return;
    }
    setStatus('已点亮「' + def.name + '」：加入 ' + chipMarkCount(def.key) + ' 组 ' + def.ir + ' 节点（再点一次只撤销这一组）', 'ok');
  }

  function chipOff(def) {
    var own = chipMarkCount(def.key);
    if (!own) {
      // 半亮：类型来自作者原有节点（或分等级的编译产物），没有 chip 自己加的东西可撤
      syncChips();
      setStatus('「' + def.name + '」没有 chip 自己加入的节点：现有节点来自规则原有内容，chip 不会删除它（要删请用表单里的 ×）', 'warn');
      return;
    }

    var snapshot = snapshotState();
    var meta = { combine: null };
    var n = dropMarkedConds(S.conds, def.key, meta) + dropMarkedActs(S.acts, def.key);
    if (meta.combine) S.combine = meta.combine;
    rebuildForm();
    updatePreview();

    showToast('已撤销「' + def.name + '」加入的 ' + n + ' 组节点', function () {
      if (disposed) return;
      S = snapshot;
      rebuildForm();
      updatePreview();
      setStatus('已恢复「' + def.name + '」加入的节点（撤销撤销）', 'warn');
    });

    var left = chipMarkCount(def.key);
    if (left > 0) {
      setStatus('「' + def.name + '」还有 ' + left + ' 组节点没能撤销（结构被改过），请用表单里的 × 手动删', 'err');
    } else if (def.test(collectKinds())) {
      setStatus('已撤销「' + def.name + '」自己加入的 ' + n + ' 组节点；IR 里仍有该类型，来自规则原有内容（chip 半亮，不会删作者节点）', 'warn');
    } else {
      setStatus('已移除「' + def.name + '」（只撤销 chip 自己加入的 ' + n + ' 组节点）', 'ok');
    }
  }

  /* ============================================================ 规则库 */

  function readSaved() {
    var v = readJSON('local', K_SAVED, {});
    return (v && typeof v === 'object' && !Array.isArray(v)) ? v : {};
  }

  function writeSaved(obj) { return writeStore('local', K_SAVED, JSON.stringify(obj)); }

  function readDeleted() {
    var v = readJSON('local', K_DELETED, []);
    return Array.isArray(v) ? v.map(String) : [];
  }

  function addTombstone(id) {
    var list = readDeleted();
    if (list.indexOf(String(id)) < 0) list.push(String(id));
    writeStore('local', K_DELETED, JSON.stringify(list));
  }

  // 改名到「曾经删掉的 id」时应该复活那一条，而不是写进去却看不见
  function removeTombstone(id) {
    var list = readDeleted();
    var i = list.indexOf(String(id));
    if (i < 0) return;
    list.splice(i, 1);
    writeStore('local', K_DELETED, JSON.stringify(list));
  }

  function isMockId(id) {
    var key = String(id);
    return MOCK.some(function (r) { return String(r.id) === key; });
  }

  function mergeRules(mock) {
    var saved = readSaved();
    var dead = readDeleted();
    var out = [];
    var seen = Object.create(null);
    (mock || []).forEach(function (r) {
      var id = String(r.id);
      seen[id] = true;
      if (dead.indexOf(id) >= 0) return;
      out.push(saved[id] ? saved[id] : r);
    });
    Object.keys(saved).forEach(function (id) {
      if (!seen[id] && dead.indexOf(id) < 0) out.push(saved[id]);
    });
    out.sort(function (a, b) {
      return (Number(a.priority) || 0) - (Number(b.priority) || 0) || String(a.id).localeCompare(String(b.id));
    });
    return out;
  }

  function findRule(id) {
    var key = String(id);
    return RULES.filter(function (r) { return String(r.id) === key; })[0] || null;
  }

  function draftKey(id) { return K_DRAFT + id; }
  function readDraft(id) { return readJSON('session', draftKey(id), null); }
  function clearDraft(id) { if (id) removeStore('session', draftKey(id)); }

  function writeDraft() {
    if (!S || !CUR) return;
    var rec = { id: CUR, base: BASE_JSON, at: Date.now(), state: S };
    var ok = writeStore('session', draftKey(CUR), JSON.stringify(rec));
    if (!ok && refs.status) {
      setStatus('草稿保存失败：浏览器会话存储不可用，切面板可能丢失当前修改', 'err');
    }
  }

  function scheduleDraft() {
    if (draftTimer) clearTimeout(draftTimer);
    draftTimer = setTimeout(function () { draftTimer = null; writeDraft(); }, 180);
  }

  function flushDraft() {
    if (draftTimer) { clearTimeout(draftTimer); draftTimer = null; }
    if (dirty) writeDraft();
  }

  function markDirty() {
    if (!S) return;
    dirty = stable(compileRule(S)) !== BASE_JSON;
    if (refs.dirtyBadge) refs.dirtyBadge.hidden = !dirty;
    if (refs.saveBtn) refs.saveBtn.disabled = !dirty;
    if (refs.discardBtn) refs.discardBtn.disabled = !dirty;
    if (dirty) {
      scheduleDraft();
    } else {
      if (draftTimer) { clearTimeout(draftTimer); draftTimer = null; }
      clearDraft(CUR);
    }
  }

  function setStatus(msg, kind) {
    if (!refs.status) return;
    refs.status.hidden = !msg;
    refs.status.textContent = msg || '';
    refs.status.className = 'rules-bar-status' + (kind ? ' is-' + kind : '');
  }

  function fillSelect() {
    if (!refs.ruleSel) return;
    clear(refs.ruleSel);
    RULES.forEach(function (r) {
      var id = String(r.id);
      refs.ruleSel.appendChild(h('option', {
        value: id,
        selected: id === CUR,
        text: id + ' · ' + String(r.description || '无说明').slice(0, 22)
      }));
    });
    if (CUR && !findRule(CUR)) {
      refs.ruleSel.appendChild(h('option', { value: CUR, selected: true, text: CUR }));
    }
    refs.ruleSel.value = CUR;
    if (refs.ruleCount) refs.ruleCount.textContent = '共 ' + RULES.length + ' 条 · 本机草稿库';
  }

  function nextRuleId() {
    var max = 0;
    RULES.forEach(function (r) {
      var m = /^r(\d+)/.exec(String(r.id));
      if (m) max = Math.max(max, Number(m[1]));
    });
    var n = max + 1;
    var id = 'r' + String(n).padStart(3, '0') + '_new_rule';
    while (findRule(id)) { n += 1; id = 'r' + String(n).padStart(3, '0') + '_new_rule'; }
    return id;
  }

  function nextPriority() {
    var max = 0;
    RULES.forEach(function (r) { max = Math.max(max, Number(r.priority) || 0); });
    return max + 10;
  }

  function setHash(id) {
    var want = '#/rules/' + encodeURIComponent(id);
    if (global.location.hash === want) return;
    try {
      global.history.replaceState(null, '', want);
    } catch (err) {
      console.warn('[rules] 更新 hash 失败：' + (err && err.message ? err.message : err));
    }
  }

  function openRule(id) {
    var rule = findRule(id);
    if (!rule) {
      console.warn('[rules] 未找到规则 ' + id + '，回退到 ' + (RULES[0] && RULES[0].id));
      if (!RULES.length) return;
      rule = RULES[0];
      setStatus('未找到规则「' + id + '」，已打开「' + rule.id + '」', 'warn');
    }
    CUR = String(rule.id);
    BASE = cleanRuleValue(clone(rule));
    S = stateFromRule(rule);
    BASE_JSON = stable(compileRule(S));

    var draft = readDraft(CUR);
    var restored = false;
    if (draft && draft.base === BASE_JSON && draft.state && typeof draft.state === 'object') {
      S = draft.state;
      restored = true;
    }

    fillSelect();
    rebuildForm();
    syncChips();
    updatePreview();
    writeStore('session', K_LAST, CUR);
    setHash(CUR);

    if (restored) {
      setStatus('已恢复「' + CUR + '」上次未保存的草稿（' + new Date(draft.at).toLocaleTimeString('zh-CN') + '）· 未保存改动：有', 'warn');
    } else {
      setStatus('已载入「' + CUR + '」· 来源：' + (U.live ? '/api/ui/rules（只读）' : 'mock + 本机草稿') + ' · 未保存改动：无', '');
    }
    markDirty();
  }

  function saveCurrent() {
    if (!S || disposed) return false;
    var rule = compileRule(S);
    if (!rule.id) {
      setStatus('保存失败：规则 id 不能为空', 'err');
      focusIdInput(false);
      return false;
    }

    var saved = readSaved();
    // 保存永远按「原始 id」定位这条规则；id 被改过就是改名，不是新增
    var oldId = BASE && BASE.id ? String(BASE.id) : '';
    var renaming = !!oldId && oldId !== rule.id;
    var before = RULES.length;

    var other = findRule(rule.id);
    if (other && String(other.id) !== oldId) {
      var where = isMockId(rule.id) ? '内置规则' : '本机草稿';
      setStatus('保存失败：规则 id「' + rule.id + '」已被另一条规则占用（来源：' + where +
        '），不能两条规则共用一个 id。请换一个 id（例如加后缀 _v2）再保存，什么都没写入。', 'err');
      focusIdInput(true);
      showToast('保存失败：id「' + rule.id + '」已被占用');
      return false;
    }

    if (renaming) {
      // 先删旧 id：本地覆盖删键；内置规则立墓碑，否则它还会从 MOCK 合并回来（改名变复制）
      delete saved[oldId];
      if (isMockId(oldId)) addTombstone(oldId);
      clearDraft(oldId);
    }
    removeTombstone(rule.id);
    saved[rule.id] = rule;

    if (!writeSaved(saved)) {
      setStatus('保存失败：浏览器本地存储不可用（隐私模式或配额已满），当前修改仍是草稿', 'err');
      return false;
    }

    if (draftTimer) { clearTimeout(draftTimer); draftTimer = null; }
    clearDraft(rule.id);
    if (CUR !== rule.id) { clearDraft(CUR); CUR = rule.id; }
    BASE = clone(rule);
    BASE_JSON = stable(rule);
    RULES = mergeRules(MOCK);
    fillSelect();
    setHash(CUR);
    writeStore('session', K_LAST, CUR);

    dirty = false;
    refs.dirtyBadge.hidden = true;
    refs.saveBtn.disabled = true;
    refs.discardBtn.disabled = true;

    var total = RULES.length;
    var head = renaming
      ? '已重命名并保存到本机草稿（未写入后端）：「' + oldId + '」→「' + rule.id + '」'
      : '已保存到本机草稿（未写入后端）：「' + rule.id + '」';
    var tail = ' · 草稿已清除 · 规则总数 ' + total + ' 条' + (total === before ? '（不变）' : '（原 ' + before + ' 条，请核对）');
    setStatus(head + tail, total === before ? 'ok' : 'warn');
    showToast((renaming ? '已重命名 ' + oldId + ' → ' + rule.id : '已保存到本机草稿 ' + rule.id) + ' · 未写入后端');
    return true;
  }

  function focusIdInput(select) {
    if (!refs.form) return;
    var idInput = refs.form.querySelector('.rules-id-input');
    if (!idInput) return;
    idInput.focus();
    if (select && idInput.select) idInput.select();
  }

  async function discardChanges(ask) {
    if (!dirty) return true;
    if (ask !== false) {
      var v = await askModal({
        title: '放弃未保存的修改？',
        body: '当前规则「' + CUR + '」有未保存的修改，放弃后编辑器会回到上次保存的版本。',
        actions: [{ label: '取消', value: null }, { label: '放弃修改', value: 'ok', kind: 'danger' }]
      });
      if (disposed) return false;
      if (v !== 'ok') return false;
    }
    clearDraft(CUR);
    BASE = BASE ? cleanRuleValue(clone(BASE)) : null;
    S = stateFromRule(BASE || {});
    BASE_JSON = stable(compileRule(S));
    rebuildForm();
    updatePreview();
    setStatus('已放弃「' + CUR + '」的未保存修改', 'warn');
    return true;
  }

  async function confirmIfDirty(actionLabel) {
    if (!dirty) return true;
    var v = await askModal({
      title: '有未保存的修改',
      body: '规则「' + CUR + '」有未保存的修改。' + actionLabel + '前要先处理：',
      actions: [
        { label: '取消', value: null },
        { label: '放弃修改', value: 'discard', kind: 'danger' },
        { label: '保存并继续', value: 'save', kind: 'primary' }
      ]
    });
    if (disposed) return false;
    if (v === 'save') return saveCurrent();
    if (v === 'discard') {
      clearDraft(CUR);
      return true;
    }
    return false;
  }

  // 状态栏的「事实文案」：当前规则 + 到底有没有未保存改动（取消切换后要恢复成这个）
  function statusForCurrent(prefix) {
    if (!CUR) return prefix ? prefix + ' · 当前没有打开的规则' : '';
    var flag = dirty
      ? '未保存改动：有（编辑器内容与上次保存不同）'
      : '未保存改动：无（编辑器内容 = 已载入/已保存版本）';
    return (prefix ? prefix + ' · ' : '') + '当前「' + CUR + '」· ' + flag;
  }

  async function requestSwitch(id) {
    var target = String(id || '');
    if (!target || target === CUR) { fillSelect(); return; }
    // 弹确认之前先把下拉复位：确认框还开着时，下拉不能已经跳到新规则
    fillSelect();
    var ok = await confirmIfDirty('切换到「' + target + '」');
    if (disposed) return;
    if (!ok) {
      fillSelect();
      setStatus(statusForCurrent('已取消切换'), 'warn');
      return;
    }
    openRule(target);
  }

  async function createRule(skipGuard) {
    if (!skipGuard && !(await confirmIfDirty('新建规则'))) return false;
    if (disposed) return false;
    var id = nextRuleId();
    var st = makeState(id, nextPriority());
    var rule = compileRule(st);
    var saved = readSaved();
    saved[id] = rule;
    if (!writeSaved(saved)) {
      setStatus('新建失败：浏览器本地存储不可用，规则没有创建', 'err');
      return false;
    }
    MOCK = MOCK.slice();
    RULES = mergeRules(MOCK);
    BASE = clone(rule);
    BASE_JSON = stable(rule);
    S = stateFromRule(rule);
    CUR = id;
    fillSelect();
    rebuildForm();
    updatePreview();
    writeStore('session', K_LAST, CUR);
    setHash(CUR);
    setStatus('已新建「' + id + '」（已写入本机草稿，未写入后端，可直接编辑）', 'ok');
    showToast('已新建 ' + id);
    return true;
  }

  async function deleteRule() {
    if (!CUR) return;
    var target = CUR;
    var v = await askModal({
      title: '删除规则',
      body: '确认删除「' + target + '」？删除会同时清掉它的本地草稿，之后切回来不会残留编辑器状态。',
      danger: true,
      actions: [{ label: '取消', value: null }, { label: '删除规则', value: 'delete', kind: 'danger' }]
    });
    if (disposed || v !== 'delete') return;

    var saved = readSaved();
    var isMock = MOCK.some(function (r) { return String(r.id) === target; });
    delete saved[target];
    if (!writeSaved(saved)) {
      setStatus('删除失败：浏览器本地存储不可用，规则仍然存在', 'err');
      return;
    }
    if (isMock) addTombstone(target);
    clearDraft(target);
    if (readStore('session', K_LAST) === target) removeStore('session', K_LAST);

    var idx = RULES.map(function (r) { return String(r.id); }).indexOf(target);
    RULES = mergeRules(MOCK);
    showToast('已删除 ' + target);
    if (!RULES.length) {
      await createRule(true);
    } else {
      openRule(RULES[Math.min(idx, RULES.length - 1)].id);
    }
    if (disposed) return;
    setStatus('已删除「' + target + '」（只删本机草稿，未改动后端）', 'warn');
  }

  async function resetExample() {
    if (!S) return;
    if (!(await confirmIfDirty('重置为示例'))) return;
    if (disposed) return;
    S = makeState(S.id, S.priority);
    rebuildForm();
    updatePreview();
    setStatus('已重置为示例内容（仍是未保存修改，可点「放弃修改」回到上次保存）', 'warn');
  }

  /* ============================================================ 弹层 / 提示 */

  function askModal(spec) {
    return new Promise(function (resolve) {
      var chosen = null;
      var handle = U.modal({
        title: spec.title,
        body: spec.body,
        danger: spec.danger,
        actions: (spec.actions || []).map(function (a) {
          return {
            label: a.label,
            kind: a.kind,
            onClick: function (close) { chosen = a.value; close(); }
          };
        }),
        onClose: function () {
          var i = openModals.indexOf(handle);
          if (i >= 0) openModals.splice(i, 1);
          resolve(chosen);
        }
      });
      openModals.push(handle);
    });
  }

  function showToast(message, undo) {
    var dismiss = U.toast(message, undo
      ? { ms: 9000, action: { label: '撤销', onClick: undo } }
      : { ms: 3200 });
    openToasts.push(dismiss);
    return dismiss;
  }

  /* ============================================================ 表单拼装 */

  function headerCard() {
    return card('规则头', 'Rule(id, priority, when, do, description, gate, group)',
      h('div', { class: 'stack' },
        h('div', { class: 'form-grid cols-4' },
          h('label', { class: 'field' }, h('span', { class: 'field-label', text: 'id' }),
            h('input', {
              class: 'input mono rules-id-input', value: S.id,
              on: { input: function (ev) { S.id = ev.target.value; updatePreview(); } }
            })),
          h('label', { class: 'field' }, h('span', { class: 'field-label', text: 'priority' }),
            h('input', {
              class: 'input mono', type: 'number', value: S.priority,
              on: { input: function (ev) { S.priority = ev.target.value === '' ? 0 : Number(ev.target.value); updatePreview(); } }
            })),
          h('label', { class: 'field' }, h('span', { class: 'field-label', text: 'group' }),
            h('input', {
              class: 'input mono', value: S.group,
              on: { input: function (ev) { S.group = ev.target.value; updatePreview(); } }
            })),
          h('label', { class: 'field' }, h('span', { class: 'field-label', text: 'gate（可选的门）' }),
            h('input', {
              class: 'input mono', value: S.gate == null ? '' : S.gate, placeholder: 'gate_region_v1',
              on: { input: function (ev) { S.gate = ev.target.value.trim() === '' ? null : ev.target.value; updatePreview(); } }
            }))),
        h('label', { class: 'field' }, h('span', { class: 'field-label', text: 'description' }),
          h('input', {
            class: 'input', value: S.description,
            on: { input: function (ev) { S.description = ev.target.value; updatePreview(); } }
          }))));
  }

  function condsCard() {
    var combineRow = h('div', { class: 'rules-inline' },
      h('span', { class: 'hint', text: '多条条件之间：' }));
    ['And', 'Or'].forEach(function (k) {
      combineRow.appendChild(h('button', {
        class: 'btn btn-sm' + (S.combine === k ? ' btn-primary' : ''),
        type: 'button',
        on: {
          click: function () {
            S.combine = k;
            rebuildForm();
            updatePreview();
          }
        }
      }, k === 'And' ? '且（And）' : '或（Or）'));
    });
    combineRow.appendChild(h('span', { class: 'hint', text: '→ ' + (S.combine === 'And' ? 'And(args)' : 'Or(args)') }));

    return card('条件（when）', '「如果」「且或」「有无」「比较」「算术」都在这里拼',
      h('div', { class: 'stack' },
        combineRow,
        condListEditor(S.conds, 0),
        h('div', { class: 'hint', text: '条件里只允许 number/bool/text/null；张量必须先被算子降维成标量。' })));
  }

  function actsCard() {
    var listBox = h('div', { class: 'rules-act-list' });
    S.acts.forEach(function (a, i) {
      listBox.appendChild(h('div', { class: 'rules-row' },
        actionEditor(a, function (na) { S.acts[i] = carryMark(S.acts[i], na); updatePreview(); }, 0),
        h('button', {
          class: 'icon-btn', type: 'button', title: '删除该动作',
          on: { click: function () { S.acts.splice(i, 1); rebuildForm(); updatePreview(); } }
        }, '×')));
    });
    if (S.acts.length === 0) {
      listBox.appendChild(U.empty('还没有动作', 'do 为空时这条规则不会产生任何写入'));
    }

    return card('动作（do）', '「如果就」「分等级」「遍历数据库」「赋值」都在这里拼',
      h('div', { class: 'stack' },
        listBox,
        h('div', { class: 'rules-inline' },
          h('button', {
            class: 'btn btn-sm', type: 'button',
            on: { click: function () { S.acts.push(blankAct('Set')); rebuildForm(); updatePreview(); } }
          }, '+ 赋值'),
          h('button', {
            class: 'btn btn-sm', type: 'button',
            on: { click: function () { S.acts.push(blankAct('If')); rebuildForm(); updatePreview(); } }
          }, '+ 如果就'),
          h('button', {
            class: 'btn btn-sm', type: 'button',
            on: { click: function () { S.acts.push(blankAct('Foreach')); rebuildForm(); updatePreview(); } }
          }, '+ 遍历数据库'),
          h('button', {
            class: 'btn btn-sm', type: 'button',
            on: { click: function () { S.acts.push(blankAct('Grade')); rebuildForm(); updatePreview(); } }
          }, '+ 分等级'))));
  }

  function legendCard() {
    var table = h('table', { class: 'data-table' },
      h('thead', {}, h('tr', {}, h('th', { text: '作者写的' }), h('th', { text: '编译成' }))),
      h('tbody', {}, CHIPS.map(function (op) {
        return h('tr', {}, h('td', { text: op.name }), h('td', { class: 'mono', text: op.ir }));
      })));
    return card('操作 → IR 映射', 'docs/契约规范 v1.0 §3', h('div', { class: 'table-wrap' }, table), { flush: true });
  }

  function rebuildForm() {
    if (!refs.form || !S || disposed) return;
    clear(refs.form);
    refs.form.appendChild(headerCard());
    refs.form.appendChild(condsCard());
    refs.form.appendChild(actsCard());
    refs.form.appendChild(legendCard());
  }

  function ruleBar() {
    refs.ruleSel = h('select', {
      class: 'select rules-bar-select',
      title: '切换规则（有未保存改动时会先弹确认）',
      'aria-label': '规则',
      on: {
        change: function (ev) {
          var want = ev.target.value;
          // 下拉立刻复位成「当前规则」：确认框还开着时不能先显示已切到新规则
          refs.ruleSel.value = CUR;
          requestSwitch(want);
        }
      }
    });
    refs.ruleCount = h('span', { class: 'hint nowrap' });
    refs.dirtyBadge = badge('未保存', 'warn');
    refs.dirtyBadge.hidden = true;

    // 数据来源标注：「保存」只写本机草稿，没有写入后端的通路
    refs.srcBadge = h('span', {
      class: 'badge badge-mono',
      title: U.live
        ? '规则来自本机服务 /api/ui/rules（只读加载）；「保存」只写浏览器 localStorage 的草稿库，未写入后端（后端没有 POST/PUT /api/rules 接口），换浏览器或清缓存即丢。'
        : '静态页：规则来自 mock/rules.json + 浏览器 localStorage 草稿库；「保存」未写入后端，换浏览器或清缓存即丢。'
    }, U.live ? '来源：/api/ui/rules（只读）· 保存只写本机草稿' : '来源：mock + 本机草稿 · 未写入后端');

    refs.status = h('div', { class: 'rules-bar-status' });
    refs.status.hidden = true;

    refs.saveBtn = h('button', {
      class: 'btn btn-sm btn-primary', type: 'button',
      title: '保存到本机草稿（浏览器 localStorage，未写入后端）· Ctrl+S',
      on: { click: function () { saveCurrent(); } }
    }, '保存');
    refs.discardBtn = h('button', {
      class: 'btn btn-sm', type: 'button',
      on: { click: function () { discardChanges(); } }
    }, '放弃修改');

    return card(null, null,
      h('div', { class: 'rules-bar' },
        h('div', { class: 'rules-bar-main' },
          h('span', { class: 'rules-bar-label', text: '规则' }),
          refs.ruleSel,
          refs.dirtyBadge,
          refs.srcBadge,
          refs.ruleCount,
          h('div', { class: 'rules-bar-actions' },
            refs.saveBtn,
            refs.discardBtn,
            h('button', { class: 'btn btn-sm', type: 'button', on: { click: function () { createRule(); } } }, '新建规则'),
            h('button', { class: 'btn btn-sm btn-danger', type: 'button', on: { click: function () { deleteRule(); } } }, '删除'))),
        refs.status,
        h('div', { class: 'hint', text: U.live
          ? 'live：规则从本机服务 /api/ui/rules 只读加载（后端没有写规则接口）；「保存」= 写浏览器 localStorage 草稿库，未写入后端，换浏览器 / 清缓存即丢。草稿存 sessionStorage，切面板 / 刷新会恢复。'
          : '静态页 mock：规则 = mock/rules.json + 浏览器 localStorage；「保存」只写本机草稿（未写入后端），换浏览器 / 清缓存即丢。草稿存 sessionStorage，切面板 / 刷新会恢复。' })));
  }

  /* ============================================================ 入口 */

  async function render(root, ctx) {
    var seq = ++renderSeq;
    MOCK = await U.load('rules');
    // 载入期间可能已经切走：这一轮直接放弃，别把界面和全局监听挂到别人的页面上
    if (seq !== renderSeq) return function () {};
    if (!Array.isArray(MOCK)) MOCK = [];
    RULES = mergeRules(MOCK);

    S = null;
    BASE = null;
    BASE_JSON = '';
    CUR = '';
    dirty = false;
    lastJson = '';
    draftTimer = null;
    copyTimer = null;
    disposed = false;
    openModals = [];
    openToasts = [];

    refs = {
      form: h('div', { class: 'rules-form' }),
      pre: h('pre', { class: 'json sunken rules-ir' }),
      meta: h('span', { class: 'json-meta' }),
      warn: h('div')
    };

    var copyBtn = h('button', {
      class: 'btn btn-sm', type: 'button',
      on: { click: function () { copyJson(copyBtn); } }
    }, '复制 JSON');

    var resetBtn = h('button', {
      class: 'btn btn-sm', type: 'button',
      on: { click: function () { resetExample(); } }
    }, '重置示例');

    var preview = card('IR 预览', 'Rule → JSON · 实时', refs.pre, {
      headRight: copyBtn,
      foot: h('div', { class: 'split grow' }, refs.meta, h('span', { text: 'UTF-8 · 2 空格缩进' }))
    });

    var page = h('div', { class: 'page' },
      pageHead('规则编辑器', U.live
        ? '用表单拼出 8 种作者操作，右侧实时生成 14 节点 IR；规则来自 /api/ui/rules（只读），保存只写本机草稿（未写入后端）'
        : '用表单拼出 8 种作者操作，右侧实时生成 14 节点 IR；保存只写本机草稿（未写入后端，mock 静态页）', resetBtn),
      ruleBar(),
      chipsCard(),
      h('div', { class: 'rules-layout' }, refs.form, h('div', { class: 'rules-side' }, preview, refs.warn)));

    var wanted = ctx && ctx.id ? String(ctx.id) : (readStore('session', K_LAST) || '');
    if (seq !== renderSeq) return function () {};
    root.appendChild(page);

    if (!RULES.length) {
      await createRule(true);
      if (seq !== renderSeq) return function () {};
    } else {
      openRule(wanted || RULES[0].id);
    }

    function onBeforeUnload(ev) {
      if (!dirty) return undefined;
      ev.preventDefault();
      ev.returnValue = '';
      return '';
    }
    global.addEventListener('beforeunload', onBeforeUnload);

    function onKeyDown(ev) {
      if ((ev.ctrlKey || ev.metaKey) && (ev.key === 's' || ev.key === 'S')) {
        ev.preventDefault();
        saveCurrent();
      }
    }
    document.addEventListener('keydown', onKeyDown);

    return function cleanup() {
      flushDraft();
      disposed = true;
      if (draftTimer) { clearTimeout(draftTimer); draftTimer = null; }
      if (copyTimer) { clearTimeout(copyTimer); copyTimer = null; }
      global.removeEventListener('beforeunload', onBeforeUnload);
      document.removeEventListener('keydown', onKeyDown);
      openModals.slice().forEach(function (m) { try { m.close(); } catch (err) { /* 已关闭 */ } });
      openModals = [];
      openToasts.slice().forEach(function (dismiss) { try { dismiss(); } catch (err2) { /* 已关闭 */ } });
      openToasts = [];
      S = null;
      BASE = null;
      BASE_JSON = '';
      CUR = '';
      dirty = false;
      refs = {};
    };
  }

  function copyJson(btn) {
    function done(ok) {
      btn.textContent = ok ? '已复制' : '请手动全选';
      if (copyTimer) clearTimeout(copyTimer);
      copyTimer = setTimeout(function () { copyTimer = null; btn.textContent = '复制 JSON'; }, ok ? 1400 : 1600);
    }
    function fallback() {
      var ta = document.createElement('textarea');
      ta.value = lastJson;
      ta.style.position = 'fixed';
      ta.style.opacity = '0';
      document.body.appendChild(ta);
      ta.select();
      var ok = false;
      try {
        ok = document.execCommand('copy');
      } catch (err) {
        console.warn('[rules] execCommand 复制失败：' + (err && err.message ? err.message : err));
      }
      document.body.removeChild(ta);
      done(ok);
    }
    if (global.navigator && global.navigator.clipboard && global.navigator.clipboard.writeText) {
      global.navigator.clipboard.writeText(lastJson).then(function () { done(true); }, function (err) {
        console.warn('[rules] clipboard 复制失败，改用 execCommand：' + (err && err.message ? err.message : err));
        fallback();
      });
    } else {
      fallback();
    }
  }

  MX.register('rules', { title: '规则编辑器', render: render });
})(window);
