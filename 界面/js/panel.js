/* panel.js —— 应用外壳 + 路由 + 共享组件 + 01 内容包面板
 *
 * 为什么是经典 <script> 而不是 <script type="module">：
 *   工作台要求 file:// 双击直接打开。浏览器在 file:// 下按 CORS 拒绝跨文件 ES module
 *   import，也拒绝 fetch 本地 JSON。因此各模块用经典 script 顺序加载，通过
 *   MX.register(name, { render }) 注册；每个模块仍然只导出一个 render(root)。
 *   若将来改由 HTTP / WebView2 提供，可把每个文件平移成 ESM，函数体不用改。
 *
 * 面板约定：
 *   render(root, ctx) 可以是 async；返回函数则作为 cleanup（路由离开时调用）。
 *   ctx = { id: 哈希里的第二段参数 }，面板自己解释。
 */
(function (global) {
  'use strict';

  var MX = (global.MX = global.MX || {});
  var modules = (MX.modules = MX.modules || {});
  MX.register = function (name, mod) { modules[name] = mod; };

  var ROUTES = [
    { id: 'ask',    no: '01', title: '问一句',     hint: '一句话 → infer 三态' },
    { id: 'doc',    no: '02', title: '读文档',     hint: '上传 PDF/Word → 预填字段' },
    { id: 'pack',   no: '03', title: '内容包',     hint: 'manifest 与装载校验' },
    { id: 'rules',  no: '04', title: '规则编辑器', hint: '8 种操作 → IR 预览' },
    { id: 'data',   no: '05', title: '数据面板',   hint: '记录、按列排序与过滤' },
    { id: 'run',    no: '06', title: '运行面板',   hint: 'trace 逐条回放' },
    { id: 'agents', no: '07', title: '能力面板',   hint: '子体与门控权重 g' },
    { id: 'diag',   no: '08', title: '诊断面板',   hint: '版本、引擎与自检' }
  ];

  /* 分层指示：界面把架构约束直接摆出来。
     上层可写（规则库 / 数据库 / 子体库），底层只读（母体库 / 算子库），契约横在中间。 */
  var LAYERS = [
    { group: 'writable', label: '上层 · 可写', items: [
      { name: '规则库', path: 'packs/*/rules', to: 'rules' },
      { name: '数据库', path: 'data/*.db', to: 'data' },
      { name: '子体库', path: 'packs/*/agents', to: 'agents' }
    ] },
    { group: 'locked', label: '底层 · 只读', items: [
      { name: '母体库', path: 'models/*.gguf', to: 'diag' },
      { name: '算子库', path: 'ops（带指纹）', to: 'diag' }
    ] }
  ];

  /* ============================================================ DOM 工具 */

  function append(el, kids) {
    for (var i = 0; i < kids.length; i++) {
      var k = kids[i];
      if (k == null || k === false || k === true) continue;
      if (Array.isArray(k)) append(el, k);
      else if (k instanceof Node) el.appendChild(k);
      else el.appendChild(document.createTextNode(String(k)));
    }
  }

  // 只用 textContent / setAttribute，不拼 innerHTML —— 页面里出现的字段全部来自数据文件，
  // 但仍然按"数据可能含任意字符"处理，避免把脏值变成标记。
  function h(tag, attrs) {
    var el = document.createElement(tag);
    if (attrs) {
      for (var key in attrs) {
        if (!Object.prototype.hasOwnProperty.call(attrs, key)) continue;
        var v = attrs[key];
        if (v == null || v === false) continue;
        if (key === 'class') el.className = v;
        else if (key === 'text') el.textContent = v;
        else if (key === 'style') { for (var s in v) el.style[s] = v[s]; }
        else if (key === 'dataset') { for (var d in v) el.dataset[d] = v[d]; }
        else if (key === 'on') { for (var t in v) el.addEventListener(t, v[t]); }
        else if (key in el && key !== 'list' && key !== 'form') el[key] = v;
        else el.setAttribute(key, v === true ? '' : v);
      }
    }
    append(el, Array.prototype.slice.call(arguments, 2));
    return el;
  }

  function clear(el) { while (el && el.firstChild) el.removeChild(el.firstChild); }

  /* ============================================================ 数据层 */

  var cache = Object.create(null);
  var inflight = Object.create(null);

  /* 由 A 的本地服务打开（http/https）就连真数据；双击 file:// 打开就走 mock。
     判据只看协议：同一个 index.html，两种活法，不需要编译期开关。 */
  var LIVE = /^https?:$/.test(global.location.protocol) || /[?&]live=1\b/.test(global.location.search);

  function getJSON(url) {
    return fetch(url, { cache: 'no-store' }).then(function (r) {
      if (!r.ok) throw new Error(url + ' → HTTP ' + r.status);
      return r.json();
    });
  }

  function load(name) {
    if (cache[name]) return Promise.resolve(cache[name]);
    if (inflight[name]) return inflight[name];
    var pending;
    if (LIVE) {
      pending = getJSON('api/ui/' + name);
    } else if (global.MX_MOCK && global.MX_MOCK[name]) {
      cache[name] = global.MX_MOCK[name];
      return Promise.resolve(cache[name]);
    } else {
      pending = getJSON('mock/' + name + '.json');
    }
    inflight[name] = pending.then(function (json) {
      cache[name] = json;
      delete inflight[name];
      return json;
    }, function (err) {
      delete inflight[name];          // 失败不缓存，允许下次重试
      throw err;
    });
    return inflight[name];
  }

  function invalidate(name) {
    if (name) delete cache[name];
    else cache = Object.create(null);
  }

  function get(path) {
    if (!LIVE) return Promise.reject(new Error('mock 模式不请求后端'));
    return getJSON(String(path).replace(/^\//, ''));
  }

  function post(path, body) {
    if (!LIVE) return Promise.reject(new Error('mock 模式不请求后端'));
    return fetch(String(path).replace(/^\//, ''), {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body || {})
    }).then(function (r) {
      if (!r.ok) throw new Error(path + ' → HTTP ' + r.status);
      return r.json();
    });
  }

  /* ============================================================ 格式化 */

  function fmtInt(n) {
    return (typeof n === 'number' && isFinite(n)) ? n.toLocaleString('zh-CN') : String(n);
  }

  function fmtVal(v) {
    if (v === null || v === undefined) return '—';
    if (typeof v === 'boolean') return v ? '是' : '否';
    if (typeof v === 'number') return fmtInt(v);
    return String(v);
  }

  function fmtTime(sec) {
    var d = new Date(sec * 1000);
    if (isNaN(d.getTime())) return String(sec);
    var p = function (n) { return String(n).padStart(2, '0'); };
    return d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate()) +
      ' ' + p(d.getHours()) + ':' + p(d.getMinutes());
  }

  function fmtBytes(n) {
    if (typeof n !== 'number' || !isFinite(n)) return String(n);
    var units = ['B', 'KB', 'MB', 'GB', 'TB'], i = 0;
    while (n >= 1024 && i < units.length - 1) { n /= 1024; i++; }
    return (i === 0 ? n : n.toFixed(1)) + ' ' + units[i];
  }

  /* ============================================================ 共享组件 */

  function badge(text, variant) {
    return h('span', { class: 'badge' + (variant ? ' badge-' + variant : '') }, text);
  }

  function lamp(kind) {
    return h('span', { class: 'lamp' + (kind ? ' lamp-' + kind : ''), 'aria-hidden': 'true' });
  }

  /** 取版本串的主号："1.0.0" -> "1"。后端 check_schema_version() 只比主号。 */
  function majorOf(version) {
    return String(version == null ? '' : version).split('.')[0];
  }

  function pageHead(title, sub, actions) {
    return h('div', { class: 'page-head' },
      h('div', { class: 'grow' },
        h('h1', { class: 'page-title', text: title }),
        sub ? h('p', { class: 'page-sub', text: sub }) : null),
      actions ? h('div', { class: 'page-actions' }, actions) : null);
  }

  // opts: { headRight, flush, tight, foot, class }
  function card(title, sub, body, opts) {
    opts = opts || {};
    var head = (title || sub || opts.headRight)
      ? h('div', { class: 'card-head' },
          h('div', { class: 'grow' },
            title ? h('div', { class: 'card-title', text: title }) : null,
            sub ? h('div', { class: 'card-sub', text: sub }) : null),
          opts.headRight ? h('div', { class: 'card-head-right' }, opts.headRight) : null)
      : null;
    var bodyEl = opts.flush
      ? h('div', { class: 'card-body flush' }, body)
      : h('div', { class: 'card-body' + (opts.tight ? ' tight' : '') }, body);
    return h('section', { class: 'card glass-2' + (opts.class ? ' ' + opts.class : '') },
      head, bodyEl, opts.foot ? h('div', { class: 'card-foot' }, opts.foot) : null);
  }

  // rows: [{k, v}] 或 [[k, v], ...]；值可以是字符串或节点
  function kv(rows) {
    var box = h('div', { class: 'kv' });
    for (var i = 0; i < rows.length; i++) {
      var r = rows[i];
      var isPair = Array.isArray(r);
      box.appendChild(h('div', { class: 'kv-row' },
        h('div', { class: 'kv-k', text: isPair ? r[0] : r.k }),
        h('div', { class: 'kv-v' }, isPair ? r[1] : r.v)));
    }
    return box;
  }

  function empty(title, sub, action) {
    return h('div', { class: 'empty' },
      h('div', { class: 'empty-title', text: title }),
      sub ? h('div', { class: 'empty-sub', text: sub }) : null,
      action || null);
  }

  function notice(kind, kids) {
    var box = h('div', { class: 'notice' + (kind ? ' notice-' + kind : '') });
    append(box, Array.isArray(kids) ? kids : [kids]);
    return box;
  }

  // items: [{id, label, title?}]；返回 {el, set}
  function seg(items, value, onChange) {
    var btns = [];
    var box = h('div', { class: 'seg', role: 'tablist' });
    items.forEach(function (it) {
      var b = h('button', {
        type: 'button',
        role: 'tab',
        'aria-selected': String(it.id === value),
        class: it.id === value ? 'active' : '',
        title: it.title || '',
        text: it.label,
        on: { click: function () { if (it.id !== cur) { set(it.id); onChange(it.id); } } }
      });
      btns.push(b);
      box.appendChild(b);
    });
    var cur = value;
    function set(id) {
      cur = id;
      btns.forEach(function (b, i) {
        var on = items[i].id === id;
        b.classList.toggle('active', on);
        b.setAttribute('aria-selected', String(on));
      });
    }
    return { el: box, set: set };
  }

  function progress() {
    var bar = h('div', { class: 'progress-bar' });
    return { el: h('div', { class: 'progress' }, bar), bar: bar };
  }

  function meter(ratio) {
    var fill = h('i');
    var el = h('div', { class: 'meter' }, fill);
    function set(r) {
      var pct = Math.max(0, Math.min(1, r || 0)) * 100;
      fill.style.width = pct.toFixed(1) + '%';
    }
    set(ratio);
    return { el: el, set: set };
  }

  /* ---- toast ---- */

  var toastHost = null;
  function ensureToastHost() {
    if (!toastHost) {
      toastHost = h('div', { class: 'toast-host', 'aria-live': 'polite' });
      document.body.appendChild(toastHost);
    }
    return toastHost;
  }

  // opts: { action: {label, onClick}, ms }
  function toast(msg, opts) {
    opts = opts || {};
    try {
      var host = ensureToastHost();
      var el = h('div', { class: 'toast glass-3' },
        h('span', { text: msg }),
        opts.action ? h('button', {
          type: 'button', class: 'btn btn-ghost', text: opts.action.label,
          on: { click: function () { opts.action.onClick(); dismiss(); } }
        }) : null);
      host.appendChild(el);
      var timer = setTimeout(dismiss, opts.ms || 3200);
      function dismiss() {
        clearTimeout(timer);
        if (!el.parentNode) return;
        el.classList.add('is-out');
        setTimeout(function () { if (el.parentNode) el.parentNode.removeChild(el); }, 220);
      }
      return dismiss;
    } catch (err) {
      console.warn('[panel] 提示条显示失败：' + (err && err.message ? err.message : err));
      return function () {};
    }
  }

  /* ---- modal ---- */

  // spec: { title, body, actions: [{label, kind, onClick(close)}], danger, onClose }
  function modal(spec) {
    var lastFocus = document.activeElement;
    var firstBtn = null;

    function close() {
      document.removeEventListener('keydown', onKey, true);
      if (mask.parentNode) mask.parentNode.removeChild(mask);
      if (typeof spec.onClose === 'function') { try { spec.onClose(); } catch (e) { /* 关闭回调不影响关闭本身 */ } }
      if (lastFocus && lastFocus.focus) { try { lastFocus.focus(); } catch (e2) { /* 元素已卸载 */ } }
    }

    function onKey(ev) {
      if (ev.key === 'Escape') { ev.preventDefault(); ev.stopPropagation(); close(); }
    }

    var actions = h('div', { class: 'modal-actions' });
    (spec.actions || []).forEach(function (a) {
      var b = h('button', {
        type: 'button',
        class: 'btn' + (a.kind ? ' btn-' + a.kind : ''),
        text: a.label,
        on: { click: function () { a.onClick ? a.onClick(close) : close(); } }
      });
      if (!firstBtn) firstBtn = b;
      actions.appendChild(b);
    });

    var box = h('div', {
      class: 'modal glass-3' + (spec.danger ? ' is-danger' : ''),
      role: 'dialog', 'aria-modal': 'true', 'aria-label': spec.title || '对话框'
    },
      h('div', { class: 'modal-head' }, h('div', { class: 'modal-title', text: spec.title || '' })),
      h('div', { class: 'modal-body' }, spec.body || ''),
      actions);

    var mask = h('div', {
      class: 'modal-mask',
      on: { click: function (ev) { if (ev.target === mask) close(); } }
    }, box);

    document.body.appendChild(mask);
    document.addEventListener('keydown', onKey, true);
    if (firstBtn) { try { firstBtn.focus(); } catch (e) { /* 忽略 */ } }
    return { close: close };
  }

  function fail(root, err, hint) {
    clear(root);
    root.appendChild(h('div', { class: 'page' },
      pageHead('这一页没能载入', '数据文件或面板模块没有读出来'),
      notice('err', [h('b', {}, '错误：'), (err && err.message) ? err.message : String(err)]),
      notice('warn', hint || '确认 mock/mock.js 与 js/*.js 都在；若用 http 提供服务，检查 mock/*.json 是否可访问。'),
      card(null, null,
        h('p', { class: 'hint' },
          '提示：直接用 file:// 双击打开 index.html 时，浏览器不会发起任何网络请求，数据全部来自 mock.js。'))));
  }

  /* ============================================================ IR 文本（多面板共用） */

  var CMP_TEXT = { '==': '=', '!=': '≠', '<': '<', '<=': '≤', '>': '>', '>=': '≥', 'in': '∈', 'not in': '∉' };

  function litText(v) {
    if (!v) return 'null';
    if (v.kind === 'text') return JSON.stringify(v.data);
    if (v.kind === 'bool') return v.data ? 'true' : 'false';
    if (v.kind === 'null') return 'null';
    return String(v.data);
  }

  function valText(n) {
    if (!n) return '?';
    switch (n.type) {
      case 'Const': return litText(n.value);
      case 'Field': return n.name || '?';
      case 'Arith': return '(' + (n.args || []).map(valText).join(' ' + n.op + ' ') + ')';
      case 'CallOp':
        return n.op_id + '(' + Object.keys(n.inputs || {}).map(function (k) {
          return k + '=' + valText(n.inputs[k]);
        }).join(', ') + ')';
      default: return (n.type || '?') + '()';
    }
  }

  function condText(n) {
    if (!n) return 'true';
    switch (n.type) {
      case 'Cmp': return valText(n.left) + ' ' + (CMP_TEXT[n.op] || n.op) + ' ' + valText(n.right);
      case 'Exists': return '有 ' + n.field;
      case 'Not':
        return n.arg && n.arg.type === 'Exists' ? '无 ' + n.arg.field : '非(' + condText(n.arg) + ')';
      case 'And': return (n.args || []).map(condText).join(' 且 ');
      case 'Or': return (n.args || []).map(condText).join(' 或 ');
      case 'Const': return litText(n.value);
      case 'CallOp': return valText(n);
      default: return n.type;
    }
  }

  // 动作的一行摘要：写哪个字段 / 调哪个算子 / 叫哪个子体
  function actText(a) {
    if (!a) return '?';
    switch (a.type) {
      case 'Set': return '赋值 ' + (a.field || '?');
      case 'Call': return '算子 ' + (a.op_id || '?');
      case 'Infer': return '模型 ' + (a.persona || a.family || a.capability || '?');
      case 'If': return '如果就';
      case 'Foreach': return '遍历 ' + (a.table || '?');
      default: return a.type || '?';
    }
  }

  MX.ir = { valText: valText, condText: condText, litText: litText, actText: actText, CMP_TEXT: CMP_TEXT };

  /* ============================================================ 01 内容包 */

  function renderPack(root) {
    return Promise.all([load('manifest'), load('rules'), load('tables'), load('agents'), load('handshake')])
      .then(function (d) {
        var manifest = d[0], rules = d[1], tables = d[2], agents = d[3], hs = d[4];
        var page = h('div', { class: 'page' });

        page.appendChild(pageHead(
          '内容包',
          'packs/' + manifest.name + ' · 一个包换掉，底座一行不改；规则、数据、子体都在包外，底座只认契约。',
          h('a', { class: 'btn btn-sm', href: '#/diag', text: '看版本与引擎' })
        ));

        /* 三个版本卡 */
        var verGrid = h('div', { class: 'ver-grid' });
        [
          { name: 'pack.name', num: manifest.name, foot: '内容包名' },
          { name: 'pack.version', num: manifest.version, foot: '内容包版本' },
          { name: 'schema_version', num: manifest.schema_version, foot: '主版本须与契约相等',
            // 只比主号：后端 pack/validate.py 的 check_schema_version() 就是这么判的，
            // 界面原先比整串（1.0.0 vs 1.0.3）会一直红，和脚注自相矛盾。
            ok: majorOf(manifest.schema_version) === majorOf(hs.contract_version) }
        ].forEach(function (v) {
          verGrid.appendChild(h('div', { class: 'ver-card' },
            h('div', { class: 'ver-name', text: v.name }),
            h('div', { class: 'ver-num', text: v.num }),
            h('div', { class: 'ver-foot' },
              h('span', { text: v.foot }),
              v.ok === undefined ? null : (v.ok ? badge('匹配', 'ok') : badge('不匹配', 'warn')))));
        });
        page.appendChild(verGrid);

        /* manifest 字段 + 校验 */
        var ruleRows = rules.slice().sort(function (a, b) { return a.priority - b.priority; });
        var agentList = (agents && agents.agents) || [];
        var agentNoEval = agentList.filter(function (a) {
          return !a.lineage || !a.lineage.eval || !(Number(a.lineage.eval.n) > 0);
        });
        var eng = hs.engine || {};
        var engineOk = eng.status === 'ready' || eng.status === 'ok';

        var manifestKv = kv([
          ['name', h('span', { class: 'mono', text: manifest.name })],
          ['version', h('span', { class: 'mono', text: manifest.version })],
          ['schema_version', h('span', { class: 'mono', text: manifest.schema_version })],
          ['rules', h('span', {},
            'manifest 列 ', h('span', { class: 'mono', text: manifest.rules.join(', ') }), ' · 实际 ',
            h('b', { text: rules.length + ' 条' }), ' 规则')],
          ['tables', h('span', {}, tables.map(function (t) { return t.id + '（' + t.name + '）'; }).join('、') + ' · 共 ' + tables.length + ' 张')],
          ['agents', h('span', {}, agentList.length + ' 个子体：' + agentList.map(function (a) { return a.id; }).join('、'))],
          ['ops_lock', h('span', { class: 'mono', text: manifest.ops_lock + ' · ' + (hs.ops_lock ? hs.ops_lock.count : '?') + ' 项算子' })]
        ]);

        var checks = h('div', { class: 'stack tight' });
        function checkRow(okish, title, detail) {
          return h('div', { class: 'check-row' },
            lamp(okish ? 'ok' : 'warn'),
            h('div', { class: 'grow' },
              h('div', { class: 'check-title', text: title }),
              h('div', { class: 'check-detail', text: detail })));
        }
        checks.appendChild(checkRow(manifest.schema_version === hs.contract_version, 'schema_version 与契约一致',
          'manifest ' + manifest.schema_version + ' / CONTRACT_VERSION ' + hs.contract_version));
        checks.appendChild(checkRow(ruleRows.length > 0, '规则可解析',
          '已载入 ' + ruleRows.length + ' 条规则 IR，最低优先级 ' + (ruleRows[0] ? ruleRows[0].priority : '—')));
        checks.appendChild(checkRow(agentNoEval.length === 0, '子体都有 eval 记录',
          agentList.length === 0
            ? '内容包里没有子体'
            : (agentNoEval.length === 0
              ? agentList.length + '/' + agentList.length + ' 子体 eval.n > 0（可入库）'
              : agentNoEval.map(function (a) { return a.id; }).join('、') + ' 共 '
                + agentNoEval.length + '/' + agentList.length + ' 个子体 eval.n = 0，按契约不许入库')));
        checks.appendChild(checkRow(engineOk, engineOk ? '引擎握手通过' : '引擎握手未通过',
          'ENGINE: ' + (eng.status || 'unknown') + (eng.detail ? ' —— ' + eng.detail : '')
            + (engineOk ? '' : ' —— 装载不阻塞，infer 降级为 skip')));

        page.appendChild(h('div', { class: 'grid grid-2' },
          card('manifest 字段', '对应 contracts.PackManifest', manifestKv),
          card('装载前校验', LIVE ? '真实数据：规则来自 /api/ui/rules' : 'mock：规则直接来自 rules.json', checks, {
            foot: '校验不过不阻断页面，只标出哪一条要人看。'
          })));

        /* 规则清单 */
        var ruleTable = h('table', { class: 'data-table' });
        ruleTable.appendChild(h('thead', {}, h('tr', {},
          h('th', { class: 'num', text: '优先级' }),
          h('th', { text: '规则' }),
          h('th', { text: '条件（when）' }),
          h('th', { text: '动作（do）' }),
          h('th', { text: '组' }))));
        var tbody = h('tbody');
        ruleRows.forEach(function (r) {
          tbody.appendChild(h('tr', {},
            h('td', { class: 'num mono', text: r.priority }),
            h('td', {},
              h('div', { class: 'rule-cell-id' },
                h('span', { class: 'mono', text: r.id }),
                r.gate ? badge('门 ' + r.gate, 'mono') : null),
              h('div', { class: 'rule-cell-desc', text: r.description || '—' })),
            h('td', { class: 'mono cell-clip', title: condText(r.when), text: condText(r.when) }),
            h('td', {}, h('div', { class: 'codes' },
              (r.do || []).map(function (a) { return h('span', { class: 'code-chip', text: actText(a) }); }))),
            h('td', {}, badge(r.group || 'default'))));
        });
        ruleTable.appendChild(tbody);

        page.appendChild(card('规则清单',
          '按 priority 升序；解释器每轮取第一条 when 为真的规则，执行它的全部动作',
          h('div', { class: 'table-wrap' }, ruleTable), {
            flush: true,
            foot: h('span', {},
              '首条触发规则：', h('span', { class: 'mono', text: ruleRows[0] ? ruleRows[0].id : '—' }),
              ' · 一轮内没有任何字段被写就停，没有 while。')
          }));

        /* 本包动了哪几层 */
        page.appendChild(card('这个包动了哪几层', '底座不出现业务名词；换包不改一行代码',
          h('div', { class: 'pack-layers' },
            h('div', { class: 'pack-layer is-write' },
              h('div', { class: 'pack-layer-tag', text: '写入' }),
              h('div', { class: 'pack-layer-body' },
                h('div', {}, h('b', {}, '规则库'), h('span', { class: 'mono', text: ' packs/' + manifest.name + '/rules' })),
                h('div', {}, h('b', {}, '子体库'), h('span', { class: 'mono', text: ' packs/' + manifest.name + '/agents' })),
                h('div', {}, h('b', {}, '数据库'), h('span', { class: 'mono', text: ' data/packs/' + manifest.name + '.db' })))),
            h('div', { class: 'pack-layer is-read' },
              h('div', { class: 'pack-layer-tag', text: '只读引用' }),
              h('div', { class: 'pack-layer-body' },
                h('div', {}, h('b', {}, '算子库'), h('span', { class: 'mono', text: ' ' + manifest.ops_lock + '（指纹不符即拒绝装载）' })),
                h('div', {}, h('b', {}, '母体库'), h('span', { class: 'mono', text: ' ' + ((hs.model && hs.model.file) || 'models/*.gguf') + '（size + sha256 校验）' })),
                h('div', {}, h('b', {}, '契约'), h('span', { class: 'mono', text: ' CONTRACT_VERSION ' + hs.contract_version }))))),
          { foot: '规则与数据分库存放：换一套规则不会丢记录，删掉 data 只重置数据。' }));

        /* pack 目录约定 */
        page.appendChild(card('pack 目录约定', '内容包是一个目录，不是一段代码',
          h('pre', { class: 'json sunken' },
            'packs/' + manifest.name + '/\n' +
            '  manifest.json     {name, version, schema_version, rules[], tables[], agents[]}\n' +
            '  rules/*.json      规则 IR（数组，14 个节点）\n' +
            '  schema.sql        只建业务表；系统五表由迁移脚本建\n' +
            '  agents/*.json     子体（只存增量，不含实现）\n' +
            '  families/*.json   门控族 {capability, members[{persona, g0}], gate}\n' +
            '  ops.lock          [{id, version, hash}]  本包引用的算子指纹\n'),
          { flush: false }));

        root.appendChild(page);
      });
  }

  MX.register('pack', { title: '内容包', render: renderPack });

  /* ============================================================ 外壳与路由 */

  var util = {
    h: h, clear: clear, append: append,
    load: load, invalidate: invalidate, get: get, post: post, live: LIVE,
    badge: badge, lamp: lamp, pageHead: pageHead, card: card, kv: kv,
    empty: empty, notice: notice, seg: seg, progress: progress, meter: meter,
    toast: toast, modal: modal, fail: fail,
    fmtInt: fmtInt, fmtVal: fmtVal, fmtTime: fmtTime, fmtBytes: fmtBytes,
    routes: ROUTES, layers: LAYERS
  };
  MX.util = util;

  var currentSeq = 0;
  var currentCleanup = null;
  var topbarTimer = null;

  function render(root) {
    clear(root);

    var view = h('div', { class: 'view', id: 'view' });
    var nav = h('nav', { class: 'nav', 'aria-label': '面板' });
    ROUTES.forEach(function (r) {
      nav.appendChild(h('a', { class: 'nav-item', href: '#/' + r.id, dataset: { id: r.id }, title: r.hint },
        h('span', { class: 'nav-no', text: r.no }),
        h('span', { class: 'nav-body' },
          h('span', { class: 'nav-title', text: r.title }),
          h('span', { class: 'nav-hint', text: r.hint }))));
    });

    /* 分层指示 */
    var layerBox = h('div', { class: 'layers' },
      h('div', { class: 'layers-head' }, h('span', {}, '分层'), h('span', { class: 'faint', text: '架构约束' })));
    LAYERS.forEach(function (g) {
      var group = h('div', { class: 'layer-group is-' + g.group },
        h('div', { class: 'layer-group-label' },
          h('span', { class: 'lock', 'aria-hidden': 'true', text: g.group === 'writable' ? '✎' : '🔒' }),
          h('span', { text: g.label })));
      g.items.forEach(function (it) {
        group.appendChild(h('a', { class: 'layer', href: '#/' + it.to, title: it.path },
          h('span', { class: 'layer-name', text: it.name }),
          h('span', { class: 'layer-path', text: it.path })));
      });
      layerBox.appendChild(group);
      if (g.group === 'writable') {
        layerBox.appendChild(h('div', { class: 'layers-contract' }, h('span', { text: '契约' })));
      }
    });

    /* 顶栏右侧：数据来源、schema、引擎 */
    var engineChip = h('span', { class: 'badge badge-mono', text: 'ENGINE …' });
    var schemaChip = h('span', { class: 'badge badge-mono', text: 'schema —' });
    var versionChip = h('span', { class: 'badge badge-mono', hidden: !LIVE, title: '本机服务的 core 版本与端口', text: 'core —' });
    var sourceChip = badge(LIVE ? '实时数据' : '离线示例', LIVE ? 'ok' : 'pri');
    var packSel = h('select', { class: 'pack-select', title: '切换内容包', 'aria-label': '切换内容包' },
      h('option', { value: '', text: '内容包…' }));
    /* 切包只改当前进程；「设为默认」写 data/settings.json，下次启动生效。
       两件事分开做，免得用户只想临时看一眼却把默认值改了。 */
    var defaultBtn = h('button', {
      type: 'button', class: 'btn btn-sm btn-ghost', hidden: true,
      title: '把当前内容包写进 data/settings.json，下次启动默认加载它'
    }, '设为默认');
    var defaultPack = '';
    packSel.addEventListener('change', function () {
      var name = packSel.value;
      if (!name) return;
      packSel.disabled = true;
      util.post('/api/pack/switch', { name: name }).then(function (r) {
        if (r && r.ok) { location.reload(); return; }
        packSel.disabled = false;
        toast('切换失败：' + ((r && (r.message || r.error)) || '未知原因'));
      }).catch(function (err) {
        packSel.disabled = false;
        toast('切换失败：' + (err && err.message ? err.message : err));
      });
    });
    defaultBtn.addEventListener('click', function () {
      var name = packSel.value;
      if (!name || defaultBtn.disabled) return;
      defaultBtn.disabled = true;
      util.post('/api/settings', { default_pack: name }).then(function (r) {
        if (r && r.ok) {
          defaultPack = name;
          toast('已把「' + name + '」设为默认内容包，下次启动生效');
          markDefault();
          return;
        }
        defaultBtn.disabled = false;
        toast('设置失败：' + ((r && (r.message || r.error)) || '未知原因'));
      }).catch(function (err) {
        defaultBtn.disabled = false;
        toast('设置失败：' + (err && err.message ? err.message : err));
      });
    });

    function markDefault() {
      Array.prototype.forEach.call(packSel.options, function (opt) {
        if (!opt.value) return;
        var base = opt.dataset.label || opt.textContent;
        opt.dataset.label = base;
        opt.textContent = base + (opt.value === defaultPack ? '（默认）' : '');
      });
      defaultBtn.hidden = !packSel.value;
      defaultBtn.disabled = !packSel.value || packSel.value === defaultPack;
    }

    var crumbHere = h('span', { class: 'here', text: ROUTES[0].title });
    var shell = h('div', { class: 'app-shell' },
      h('aside', { class: 'sidebar glass' },
        h('div', { class: 'brand' },
          h('div', { class: 'brand-mark', 'aria-hidden': 'true', text: 'MX' }),
          h('div', {},
            h('div', { class: 'brand-name', text: 'MixAI 2.0' }),
            h('div', { class: 'brand-sub', text: LIVE ? '工作台 · 直连本机服务' : '工作台 · 离线示例数据' }))),
        nav,
        layerBox,
        h('div', { class: 'sidebar-foot' },
          h('div', { text: LIVE ? '本机服务 · 无外链 · 无遥测' : '静态页 · 无外链 · 不发任何请求' }),
          h('div', { class: 'mono', text: 'web/index.html' }))),
      h('main', { class: 'main' },
        h('header', { class: 'topbar glass' },
          h('div', { class: 'crumb' },
            h('b', { text: 'MixAI 2.0' }),
            h('span', { class: 'sep', text: '/' }),
            crumbHere),
          h('div', { class: 'topbar-right' },
            LIVE ? packSel : null,
            LIVE ? defaultBtn : null,
            versionChip,
            schemaChip,
            sourceChip,
            engineChip)),
        view));

    root.appendChild(shell);
    if (MX.ask && typeof MX.ask.mount === 'function') MX.ask.mount();

    if (LIVE) {
      util.get('/api/packs').then(function (info) {
        var list = (info && info.packs) || [];
        clear(packSel);
        list.forEach(function (p) {
          var opt = h('option', { value: p.name, text: p.name + (p.version ? ' · ' + p.version : '') });
          if (p.name === info.current) opt.selected = true;
          packSel.appendChild(opt);
        });
        if (!list.length) packSel.appendChild(h('option', { value: '', text: '无内容包' }));
        return util.get('/api/settings').then(function (s) {
          defaultPack = (s && s.default_pack) || '';
        }).catch(function () { defaultPack = ''; });
      }).then(markDefault).catch(function () { packSel.hidden = true; defaultBtn.hidden = true; });

      /* /api/health 是唯一同时给出「服务实际加载的包 + core 版本 + 端口」的地方。
         顶栏的版本徽标与运行面板的包名都靠它，不再出现「pack —」。 */
      util.get('/api/health').then(function (h) {
        if (!h || !h.ok) return;
        versionChip.textContent = 'core ' + (h.version || '—') + (h.port ? ' · :' + h.port : '');
        cache.health = h;
      }).catch(function (err) {
        versionChip.textContent = 'core ?';
        console.warn('[panel] 读 /api/health 失败：' + (err && err.message ? err.message : err));
      });
    }

    function applyTopbar(hs) {
      var e = (hs && hs.engine) || {};
      var ok = e.status === 'ready' || e.status === 'ok';
      engineChip.textContent = 'ENGINE ' + (e.status || 'unknown');
      engineChip.className = 'badge badge-mono ' + (ok ? 'badge-ok' : 'badge-warn');
      schemaChip.textContent = 'schema ' + (hs && hs.schema_version != null ? hs.schema_version : '?');
    }

    load('handshake').then(applyTopbar).catch(function () {
      engineChip.textContent = 'ENGINE 未读取';
      schemaChip.textContent = 'schema ?';
    });

    /* 引擎可能在本页打开之后才启动：顶栏每 10 秒轻量刷新一次，
       只改两个徽标，不重新路由、不打断正在编辑的面板。 */
    if (LIVE) {
      if (topbarTimer) clearInterval(topbarTimer);
      topbarTimer = setInterval(function () {
        getJSON('api/ui/handshake').then(function (hs) {
          applyTopbar(hs);
          cache.handshake = hs;
        }).catch(function (err) {
          console.warn('[panel] 顶栏握手刷新失败（保留上次值）：' + (err && err.message ? err.message : err));
        });
      }, 10000);
    }

    var lastHash = null;
    var mountedId = null;

    /* 支持 #/<面板>/<参数>：参数交给面板自己解释（rules 用它记住规则 id），
       刷新 / 复制链接都能回到同一面板同一规则。 */
    function parseHash() {
      var raw = String(location.hash || '').replace(/^#\/?/, '');
      if (!raw) return { id: 'pack', param: '' };
      var slash = raw.indexOf('/');
      var id = slash >= 0 ? raw.slice(0, slash) : raw;
      var param = slash >= 0 ? raw.slice(slash + 1) : '';
      var q = param.indexOf('?');
      if (q >= 0) param = param.slice(0, q);
      var decoded = param;
      try { decoded = decodeURIComponent(param); } catch (err) {
        console.warn('[panel] hash 参数无法解码，按原样使用：' + (err && err.message ? err.message : err));
      }
      if (!id) id = 'pack';
      return { id: id, param: decoded };
    }

    function routeOf(id) {
      for (var i = 0; i < ROUTES.length; i++) if (ROUTES[i].id === id) return ROUTES[i];
      return null;
    }

    async function route() {
      var parsed = parseHash();
      var r = routeOf(parsed.id);
      if (!r) {
        console.warn('[panel] 未知面板「' + parsed.id + '」，已回退到「' + ROUTES[0].id + '」');
        r = ROUTES[0];
        try { history.replaceState(null, '', '#/' + r.id); } catch (err) {
          location.hash = '#/' + r.id;
        }
        lastHash = location.hash;
      }

      if (currentCleanup) {
        try { currentCleanup(); } catch (e) {
          console.error('[panel] 面板清理失败：' + (mountedId || '?'), e);
        }
        currentCleanup = null;
      }

      nav.querySelectorAll('.nav-item').forEach(function (a) {
        var on = a.dataset.id === r.id;
        a.classList.toggle('active', on);
        if (on) a.setAttribute('aria-current', 'page'); else a.removeAttribute('aria-current');
      });
      crumbHere.textContent = r.title;
      document.title = 'MixAI 2.0 · ' + r.title;

      clear(view);
      view.scrollTop = 0;

      var my = ++currentSeq;
      var mod = modules[r.id];
      if (!mod) {
        fail(view, new Error('面板模块未加载：js/' + r.id + '.js'), '检查 index.html 里的 <script> 顺序与文件名。');
        return;
      }
      try {
        var ret = await mod.render(view, parsed.param ? { id: parsed.param } : null);
        if (my !== currentSeq) return;
        currentCleanup = typeof ret === 'function' ? ret : null;
        mountedId = r.id;
      } catch (err) {
        console.error('[panel] 面板渲染失败：' + r.id, err);
        if (my === currentSeq) fail(view, err);
      }
    }

    /* 同一面板再点一次导航 = 重置该面板。hash 不变不会触发 hashchange，
       所以这里显式重渲染并给出可见反馈。 */
    nav.addEventListener('click', function (ev) {
      var a = ev.target && ev.target.closest ? ev.target.closest('.nav-item') : null;
      if (!a) return;
      var id = a.dataset.id;
      if (!id || id !== mountedId || parseHash().id !== id) return;
      ev.preventDefault();
      if (location.hash !== '#/' + id) location.hash = '#/' + id;
      else route();
      var rr = routeOf(id);
      toast('已重置「' + (rr ? rr.title : id) + '」');
    });

    function onHash() {
      var now = location.hash || '#/pack';
      if (now === lastHash) return;
      lastHash = now;
      route();
    }
    global.addEventListener('hashchange', onHash);

    if (!location.hash) {
      try { history.replaceState(null, '', '#/pack'); } catch (err) {
        location.hash = '#/pack';
      }
    }
    onHash();
  }

  MX.panel = { render: render, routes: ROUTES, util: util };
})(window);
