/* ask.js —— 07 问一句（自然语言入口）
 *
 * 只做三件事：输入一句话 → POST /api/infer → 原样展示三态结果。
 * 不新增后端接口，不自动写库，不引入任何外部资源。
 *
 * 空间三档共用同一份状态：
 *   1. 右下角 44px 胶囊；
 *   2. 底部抽屉，默认 40vh，可拖 20–70vh；
 *   3. #/ask 整页 —— 把同一个抽屉节点 reparent 进页面，胶囊隐藏，× 回 #/pack。
 *
 * file:// 是静态预览：不发起任何请求，胶囊照常出现，点开只给启动提示。
 */
(function (global) {
  'use strict';

  var MX = (global.MX = global.MX || {});
  if (MX.ask) return;

  var MAX_ENTRIES = 20;
  var MIN_VH = 20;
  var MAX_VH = 70;
  var INFER_TIMEOUT = 260000;   // 必须大于服务端 wait_s（240 s），否则前端先放弃、后端白算
  var CONTEXT_TIMEOUT = 15000;
  var HANDSHAKE_TIMEOUT = 180000;
  var RECORD_TIMEOUT = 30000;
  var TOAST_MS = 3200;
  var FOCUS_MS = 40;
  var COPIED_MS = 1400;
  var GRIP_STEP = 24;
  var GROW_MIN = 38;
  var GROW_MAX = 120;

  var STATUS_META = {
    ok:          { title: '有答案',     cls: 'is-ok' },
    abstain:     { title: '没把握',     cls: 'is-abstain' },
    unavailable: { title: '母体未就绪', cls: 'is-unavailable' }
  };

  var state = {
    agents: [],
    tables: [],
    agentId: '',
    tableId: '',
    modelStatus: 'unknown',
    handshakeBusy: false,
    handshakePromise: null,
    contextStarted: false,
    contextError: '',
    unavailable: null,
    hsError: '',
    busy: false,
    entries: [],
    seq: 0,
    drawerOpen: false,
    drawerHeight: 0,
    pageMode: false,
    draft: '',
    mounted: false
  };

  var dom = {};
  var lastFocus = null;
  var toastTimer = null;

  /* ------------------------------------------------------------ 共享工具 */

  // 只在调用时取 MX.util：模块本身不依赖加载顺序。
  function u() { return MX.util; }
  function h(tag, attrs) { return u().h.apply(null, arguments); }
  function clear(el) { u().clear(el); }
  function append(el, kids) { u().append(el, kids); }

  // 判据与外壳一致；file:// 一律离线，即使带 ?live=1 也不发请求。
  function isLive() {
    if (global.location.protocol === 'file:') return false;
    return !!(MX.util && MX.util.live);
  }

  function pad2(n) { return (n < 10 ? '0' : '') + n; }

  function fmtClock(ms) {
    var d = new Date(ms);
    return pad2(d.getHours()) + ':' + pad2(d.getMinutes()) + ':' + pad2(d.getSeconds());
  }

  function safeJSON(value) {
    try { return JSON.stringify(value, null, 2); }
    catch (err) { return String(value); }
  }

  function errLabel(err) {
    if (!err) return 'UNKNOWN';
    if (err.name === 'AbortError') return 'TIMEOUT';
    if (err.code) return String(err.code);
    if (err.status) return 'HTTP_' + err.status;
    return 'NETWORK';
  }

  function errText(err) {
    if (!err) return '未知错误';
    if (err.name === 'AbortError') return '请求超时（' + Math.round(INFER_TIMEOUT / 1000) + 's）';
    return err.message || String(err);
  }

  function reasonOf(payload) {
    if (!payload) return '';
    var detail = payload.detail;
    if (typeof detail === 'string' && detail) return detail;
    if (detail && typeof detail === 'object') {
      // 人可读的原因优先；error 往往是机器码（UNAVAILABLE/TIMEOUT），别盖住 reason。
      var keys = ['reason', 'message', 'error', 'detail'];
      for (var i = 0; i < keys.length; i++) {
        var v = detail[keys[i]];
        if (v !== undefined && v !== null && v !== '') {
          return typeof v === 'string' ? v : safeJSON(v);
        }
      }
    }
    if (payload.error) return String(payload.error);
    if (payload.message) return String(payload.message);
    return '';
  }

  /* ------------------------------------------------------------ 网络 */

  function requestJSON(path, body, timeoutMs) {
    if (!isLive()) return Promise.reject(new Error('MOCK_MODE: 静态预览不请求网络'));
    var ctrl = null;
    var timer = null;
    var opts = { cache: 'no-store', headers: { Accept: 'application/json' } };
    if (body !== undefined) {
      opts.method = 'POST';
      opts.headers['Content-Type'] = 'application/json';
      opts.body = JSON.stringify(body);
    }
    if (typeof AbortController !== 'undefined') {
      ctrl = new AbortController();
      opts.signal = ctrl.signal;
      timer = setTimeout(function () { ctrl.abort(); }, timeoutMs || 30000);
    }
    var url = String(path).replace(/^\//, '');
    return fetch(url, opts).then(function (res) {
      if (timer) { clearTimeout(timer); timer = null; }
      if (!res.ok) {
        var err = new Error(path + ' → HTTP ' + res.status);
        err.code = 'HTTP_' + res.status;
        err.status = res.status;
        // 后端 4xx 会带 {error, message}；机器码与中文说明留在 err 上，保存失败才能按码提示。
        return res.text().then(function (text) {
          var payload = null;
          try { payload = JSON.parse(text); } catch (e) { payload = null; }
          if (payload && typeof payload === 'object') {
            err.body = payload;
            if (payload.error) err.code = String(payload.error);
            if (payload.message) err.message = String(payload.message);
          }
          throw err;
        });
      }
      return res.json();
    }, function (err) {
      if (timer) { clearTimeout(timer); timer = null; }
      throw err;
    });
  }

  function normalizeAgents(payload) {
    var list = Array.isArray(payload) ? payload
      : (payload && Array.isArray(payload.agents) ? payload.agents : []);
    var out = [];
    var seen = Object.create(null);
    list.forEach(function (agent, index) {
      if (!agent || typeof agent !== 'object') return;
      var id = agent.id !== undefined && agent.id !== null ? String(agent.id) : '';
      if (!id && agent.scope !== undefined) id = String(agent.scope);
      if (!id) id = 'agent-' + (index + 1);
      if (seen[id]) return;
      seen[id] = true;
      var cap = agent.capability;
      var kind = cap && typeof cap === 'object' ? cap.kind : cap;
      out.push({
        id: id,
        capability: kind ? String(kind) : 'classify',
        threshold: agent.guard && typeof agent.guard.confidence_threshold === 'number'
          ? agent.guard.confidence_threshold : null
      });
    });
    return out;
  }

  function normalizeTables(payload) {
    var list = Array.isArray(payload) ? payload
      : (payload && Array.isArray(payload.tables) ? payload.tables : []);
    return list.map(function (table, index) {
      var id = table && table.id !== undefined && table.id !== null ? String(table.id) : 'table-' + (index + 1);
      return { id: id, name: table && table.name ? String(table.name) : id };
    });
  }

  function loadAgents() {
    // 文档写的是 /api/agents（数组）；/api/ui/agents 是界面聚合端点（{base, agents, g_curve}）。
    // 两个都是既有只读接口：先取前者，形状不符或失败再退到后者。
    return requestJSON('/api/agents', undefined, CONTEXT_TIMEOUT).then(function (payload) {
      var list = normalizeAgents(payload);
      if (!list.length) throw new Error('NO_AGENTS');
      return list;
    }).catch(function (first) {
      return requestJSON('/api/ui/agents', undefined, CONTEXT_TIMEOUT).then(function (payload) {
        var list = normalizeAgents(payload);
        if (!list.length) throw first;
        return list;
      });
    });
  }

  function loadTables() {
    return requestJSON('/api/tables', undefined, CONTEXT_TIMEOUT).then(normalizeTables);
  }

  function refreshHandshake() {
    if (!isLive()) return Promise.resolve();
    if (state.handshakeBusy && state.handshakePromise) return state.handshakePromise;
    state.handshakeBusy = true;
    updateStatus();
    updateAlert();
    var pending = requestJSON('/api/handshake', undefined, HANDSHAKE_TIMEOUT).then(function (hs) {
      state.hsError = '';
      var model = (hs && hs.model) || {};
      var engine = (hs && hs.engine) || {};
      var rawModel = hs && hs.raw && hs.raw.model ? hs.raw.model : null;
      var engineStatus = String(engine.status || '').toLowerCase();
      var rawStatus = rawModel && rawModel.status ? String(rawModel.status).toLowerCase() : '';
      var modelStatus = String(model.status || '').toLowerCase();
      var engineStage = String(engine.stage || '').toLowerCase();
      if (engineStatus === 'unavailable' && engineStage !== 'idle' && engineStage !== 'loading') {
        // 真正的不可用（--no-engine / 加载失败）：禁输入并给出原因。
        state.modelStatus = 'unavailable';
        state.unavailable = String(engine.detail || model.error || model.message || '引擎未连接');
      } else {
        state.unavailable = null;
        // 引擎是懒加载的：stage=idle 表示"还没被叫醒"，不是坏。
        // 这时提问是合法的——infer 会先把母体拉起来（首次几秒）。
        if (engineStage === 'idle') {
          state.modelStatus = 'idle';
        } else if (rawStatus === 'loading' || engineStage === 'loading') {
          state.modelStatus = 'loading';
        } else if (rawStatus === 'ready' || rawStatus === 'ok' || modelStatus === 'ok' || engineStage === 'ready') {
          state.modelStatus = 'ok';
        } else {
          state.modelStatus = 'idle';
        }
      }
    }).catch(function (err) {
      // 握手失败不等于引擎不可用：infer 自己还会给一次三态，不能在这里先禁输入。
      state.hsError = errText(err);
    }).then(function () {
      state.handshakeBusy = false;
      state.handshakePromise = null;
      updateStatus();
      updateAlert();
      updateByline();
    });
    state.handshakePromise = pending;
    return pending;
  }

  function selectedAgent() {
    for (var i = 0; i < state.agents.length; i++) {
      if (state.agents[i].id === state.agentId) return state.agents[i];
    }
    return state.agents.length ? state.agents[0] : null;
  }

  function selectedTable() {
    for (var i = 0; i < state.tables.length; i++) {
      if (state.tables[i].id === state.tableId) return state.tables[i];
    }
    return state.tables.length ? state.tables[0] : null;
  }

  function applyAgents(list) {
    state.agents = list || [];
    if (!state.agents.some(function (a) { return a.id === state.agentId; })) {
      state.agentId = state.agents.length ? state.agents[0].id : '';
    }
    clear(dom.agent);
    state.agents.forEach(function (agent) {
      dom.agent.appendChild(h('option', { value: agent.id, text: agent.id + ' · ' + agent.capability }));
    });
    dom.agent.disabled = state.agents.length === 0;
    if (state.agentId) dom.agent.value = state.agentId;
    updateByline();
  }

  function applyTables(list) {
    state.tables = list || [];
    if (!state.tables.some(function (t) { return t.id === state.tableId; })) {
      state.tableId = state.tables.length ? state.tables[0].id : '';
    }
    updateByline();
  }

  function ensureContext() {
    if (state.contextStarted) return;
    state.contextStarted = true;
    if (!isLive()) {
      // 静态页一个请求都不发：下拉与署名改用同一份 mock 填充，提问本身仍然禁用。
      MX.util.load('agents').then(normalizeAgents).then(applyAgents).catch(function () {});
      MX.util.load('tables').then(applyTables).catch(function () {});
      return;
    }
    loadAgents().then(applyAgents).catch(function (err) {
      state.contextError = '子体列表读取失败：' + errText(err);
      updateAlert();
    });
    loadTables().then(applyTables).catch(function (err) {
      // 表只影响「目标表」展示与保存去向，不阻塞提问。
      console.warn('[ask] 表列表读取失败：' + errText(err));
    });
    refreshHandshake();
  }

  /* ------------------------------------------------------------ 构建 DOM */

  function mount() {
    if (state.mounted) return;
    // 外壳还没建好时什么都不做：panel.js 每次 render 都会再调一次。
    if (!document.body || !MX.util) return;
    state.mounted = true;
    buildPill();
    buildDrawer();
    document.addEventListener('keydown', onGlobalKey);
    global.addEventListener('resize', onResize);
  }

  function buildPill() {
    dom.pill = h('button', {
      type: 'button',
      class: 'ask-pill glass',
      id: 'ask-pill',
      title: '问一句：一句话 → /api/infer',
      'aria-haspopup': 'dialog',
      'aria-expanded': 'false',
      on: {
        click: function () {
          if (state.drawerOpen) closeDrawer(true);
          else openDrawer();
        }
      }
    },
      h('span', { class: 'ask-pill-mark', 'aria-hidden': 'true', text: '✦' }),
      h('span', { text: '问一句' }),
      h('span', { class: 'code-chip ask-pill-key', text: 'NL → infer' }));
    document.body.appendChild(dom.pill);
  }

  function buildDrawer() {
    dom.status = h('span', { class: 'badge ask-status', id: 'ask-status' });

    dom.agent = h('select', {
      class: 'select select-sm ask-select',
      id: 'ask-agent',
      'aria-label': '选择子体',
      on: {
        change: function () {
          state.agentId = dom.agent.value;
          updateByline();
        }
      }
    });

    dom.mode = h('select', {
      class: 'select select-sm ask-select ask-select-mode',
      id: 'ask-mode',
      'aria-label': '选择档位',
      on: {
        change: function () {
          state.mode = dom.mode.value;
          updateByline();
        }
      }
    }, [
      h('option', { value: '', text: '随子体' }),
      h('option', { value: 'fast', text: '快速 0.8B' }),
      h('option', { value: 'quality', text: '标准 4B' }),
      h('option', { value: 'mixed', text: '混合' }),
      h('option', { value: 'cascade', text: '级联' })
    ]);
    state.mode = state.mode || '';
    dom.mode.value = state.mode;

    dom.close = h('button', {
      type: 'button',
      class: 'icon-btn ask-close',
      id: 'ask-close',
      'aria-label': '收起问一句',
      title: '收起',
      on: { click: closeFromButton }
    }, '×');

    dom.alert = h('div', { class: 'ask-alert notice', id: 'ask-alert', role: 'status' });
    dom.alert.hidden = true;

    dom.thread = h('div', {
      class: 'ask-thread',
      id: 'ask-thread',
      role: 'log',
      'aria-live': 'polite',
      tabindex: '0'
    });

    dom.input = h('textarea', {
      class: 'textarea ask-input',
      id: 'ask-input',
      rows: 1,
      placeholder: '例如：我们的模型在测试集上比基线高 4 个点',
      'aria-label': '要问的一句话'
    });
    dom.input.addEventListener('keydown', onInputKey);
    dom.input.addEventListener('input', function () {
      state.draft = dom.input.value;
      autoGrow();
    });

    dom.send = h('button', {
      type: 'button',
      class: 'btn btn-primary ask-send',
      id: 'ask-send',
      on: { click: submit }
    }, '发送');

    dom.hint = h('span', {
      class: 'tiny ask-hint',
      id: 'ask-hint',
      text: 'Enter 发送 · Shift+Enter 换行 · Esc 收起'
    });

    dom.byline = h('div', { class: 'tiny ask-byline', id: 'ask-byline', text: '由 … 判断' });

    dom.toast = h('div', {
      class: 'ask-toast glass-3',
      id: 'ask-toast',
      role: 'status',
      'aria-live': 'polite'
    });

    dom.grip = h('div', {
      class: 'ask-grip',
      role: 'separator',
      'aria-orientation': 'horizontal',
      'aria-label': '拖动调整高度（20–70vh）',
      tabindex: '0'
    });
    bindDrag();

    var compose = h('div', { class: 'ask-compose' },
      dom.byline,
      dom.input,
      h('div', { class: 'ask-compose-bar' }, dom.hint, dom.send),
      dom.toast);

    var head = h('header', { class: 'ask-head' },
      h('div', { class: 'ask-head-main' },
        h('div', { class: 'ask-title' },
          h('span', { class: 'ask-title-text', text: '问一句' }),
          h('span', { class: 'code-chip ask-tag', text: 'NL → infer' })),
        h('div', { class: 'ask-sub', text: '一句话交给现有 infer；三态原样展示' })),
      h('div', { class: 'ask-head-actions' },
        dom.status,
        h('label', { class: 'ask-pick' },
          h('span', { class: 'ask-pick-label', text: '子体' }),
          dom.agent),
        h('label', { class: 'ask-pick' },
          h('span', { class: 'ask-pick-label', text: '档位' }),
          dom.mode),
        dom.close));

    dom.drawer = h('div', {
      class: 'ask-drawer glass',
      id: 'ask-drawer',
      role: 'dialog',
      'aria-modal': 'false',
      'aria-label': '问一句',
      'aria-hidden': 'true'
    }, h('div', { class: 'ask-panel' }, dom.grip, head, dom.alert, dom.thread, compose));

    document.body.appendChild(dom.drawer);

    updateStatus();
    updateByline();
  }

  function clampHeight(px) {
    var min = global.innerHeight * MIN_VH / 100;
    var max = global.innerHeight * MAX_VH / 100;
    return Math.max(min, Math.min(max, px));
  }

  function setDrawerHeight(px) {
    if (state.pageMode) return;
    dom.drawer.style.height = Math.round(clampHeight(px)) + 'px';
  }

  function bindDrag() {
    var dragging = false;
    var startY = 0;
    var startH = 0;

    dom.grip.addEventListener('pointerdown', function (ev) {
      if (state.pageMode) return;
      dragging = true;
      startY = ev.clientY;
      startH = dom.drawer.getBoundingClientRect().height;
      try { dom.grip.setPointerCapture(ev.pointerId); } catch (err) { /* 老浏览器忽略 */ }
      ev.preventDefault();
    });

    dom.grip.addEventListener('pointermove', function (ev) {
      if (!dragging) return;
      setDrawerHeight(startH + (startY - ev.clientY));
    });

    function end(ev) {
      if (!dragging) return;
      dragging = false;
      state.drawerHeight = dom.drawer.getBoundingClientRect().height;
      try { dom.grip.releasePointerCapture(ev.pointerId); } catch (err) { /* 已释放 */ }
    }

    dom.grip.addEventListener('pointerup', end);
    dom.grip.addEventListener('pointercancel', end);

    dom.grip.addEventListener('keydown', function (ev) {
      if (state.pageMode) return;
      var current = dom.drawer.getBoundingClientRect().height;
      var next = null;
      if (ev.key === 'ArrowUp') next = current + GRIP_STEP;
      else if (ev.key === 'ArrowDown') next = current - GRIP_STEP;
      else if (ev.key === 'Home') next = global.innerHeight * MIN_VH / 100;
      else if (ev.key === 'End') next = global.innerHeight * MAX_VH / 100;
      if (next === null) return;
      setDrawerHeight(next);
      state.drawerHeight = dom.drawer.getBoundingClientRect().height;
      ev.preventDefault();
    });
  }

  /* ------------------------------------------------------------ 开合 */

  function openDrawer() {
    mount();
    if (!state.mounted || state.pageMode || state.drawerOpen) return;
    lastFocus = document.activeElement;
    state.drawerOpen = true;
    if (state.drawerHeight) dom.drawer.style.height = Math.round(state.drawerHeight) + 'px';
    dom.drawer.classList.add('is-open');
    dom.drawer.setAttribute('aria-hidden', 'false');
    dom.pill.setAttribute('aria-expanded', 'true');
    dom.pill.hidden = true;
    if (!dom.input.value && state.draft) {
      dom.input.value = state.draft;
      autoGrow();
    }
    ensureContext();
    updateStatus();
    updateAlert();
    updateByline();
    renderThread();
    global.setTimeout(function () {
      if (!dom.input.disabled) dom.input.focus();
      else dom.close.focus();
    }, FOCUS_MS);
  }

  function closeDrawer(restoreFocus) {
    if (!state.drawerOpen) return;
    state.draft = dom.input.value;
    state.drawerOpen = false;
    dom.drawer.classList.remove('is-open');
    dom.drawer.setAttribute('aria-hidden', 'true');
    dom.pill.setAttribute('aria-expanded', 'false');
    dom.pill.hidden = state.pageMode;
    if (restoreFocus !== false) {
      var target = lastFocus;
      if (target && target !== document.body && document.contains(target) && typeof target.focus === 'function') {
        target.focus();
      } else if (dom.pill) {
        dom.pill.focus();
      }
    }
  }

  function closeFromButton() {
    if (state.pageMode) {
      global.location.hash = '#/pack';
      return;
    }
    closeDrawer(true);
  }

  function onGlobalKey(ev) {
    if (ev.key !== 'Escape' || ev.isComposing) return;
    if (!state.drawerOpen || state.pageMode) return;
    ev.preventDefault();
    closeDrawer(true);
  }

  function onResize() {
    if (!state.drawerHeight || state.pageMode) return;
    state.drawerHeight = clampHeight(state.drawerHeight);
    dom.drawer.style.height = Math.round(state.drawerHeight) + 'px';
  }

  /* ------------------------------------------------------------ 键盘 / 发送 */

  function onInputKey(ev) {
    if (ev.key !== 'Enter' || ev.shiftKey) return;   // Shift+Enter 换行
    if (ev.isComposing || ev.ctrlKey || ev.metaKey || ev.altKey) return;
    ev.preventDefault();
    submit();
  }

  function autoGrow() {
    if (!dom.input) return;
    dom.input.style.height = 'auto';
    dom.input.style.height = Math.max(GROW_MIN, Math.min(dom.input.scrollHeight, GROW_MAX)) + 'px';
  }

  function submit() {
    if (!isLive()) {
      toast('这是静态预览，需启动 MixAI.exe 才能问答', true);
      return;
    }
    if (state.unavailable) {
      toast('母体未就绪：' + state.unavailable, true);
      return;
    }
    if (state.busy) {
      toast('上一条还在判断，请稍等');
      return;
    }
    var text = String(dom.input.value || '').trim();
    if (!text) {
      toast('先写一句要问的');
      dom.input.focus();
      return;
    }
    var agent = selectedAgent();
    var entry = {
      id: ++state.seq,
      text: text,
      persona: agent ? agent.id : '',
      capability: agent ? agent.capability : 'classify',
      mode: state.mode || '',
      at: Date.now(),
      status: 'pending',
      resp: null,
      error: '',
      errorText: '',
      ms: 0,
      saving: false,
      saved: null,
      saveError: '',
      saveErrorCode: ''
    };
    state.entries.push(entry);
    if (state.entries.length > MAX_ENTRIES) state.entries = state.entries.slice(-MAX_ENTRIES);
    dom.input.value = '';
    state.draft = '';
    autoGrow();
    runInfer(entry);
  }

  function runInfer(entry) {
    if (state.busy) {
      toast('上一条还在判断，请稍等');
      return;
    }
    state.busy = true;
    entry.status = 'pending';
    entry.error = '';
    entry.errorText = '';
    entry.resp = null;
    entry.ms = 0;
    entry.saving = false;
    entry.saved = null;
    entry.saveError = '';
    entry.saveErrorCode = '';
    updateStatus();
    renderThread();
    scrollThread();
    var started = Date.now();
    requestJSON('/api/infer', {
      capability: entry.capability || 'classify',
      persona: entry.persona || '',
      mode: entry.mode || '',
      inputs: { text: entry.text },
      params: {}
    }, INFER_TIMEOUT).then(function (resp) {
      entry.ms = Date.now() - started;
      if (!resp || ['ok', 'abstain', 'unavailable'].indexOf(String(resp.status)) < 0) {
        var bad = new Error('BAD_RESPONSE: 应答缺少 status（ok|abstain|unavailable）');
        bad.code = 'BAD_RESPONSE';
        throw bad;
      }
      entry.status = String(resp.status);
      entry.resp = resp;
      if (entry.status === 'ok' || entry.status === 'abstain') {
        state.modelStatus = 'ok';
        state.unavailable = null;
      } else {
        state.modelStatus = 'unavailable';
        state.unavailable = reasonOf(resp) || '引擎没有返回可用答案';
      }
    }).catch(function (err) {
      entry.status = 'error';
      entry.error = errLabel(err);
      entry.errorText = errText(err);
      entry.ms = Date.now() - started;
    }).then(function () {
      state.busy = false;
      updateStatus();
      updateAlert();
      renderThread();
      scrollThread();
    });
  }

  function retry(entry) {
    if (state.busy) {
      toast('上一条还在判断，请稍等');
      return;
    }
    runInfer(entry);
  }

  function scrollThread() {
    if (dom.thread) dom.thread.scrollTop = dom.thread.scrollHeight;
  }

  /* ------------------------------------------------------------ 状态展示 */

  function updateStatus() {
    if (!dom.status) return;
    var live = isLive();
    var variant = '';
    var lampKind = '';
    var text = '母体状态未知';
    if (!live) {
      text = '静态预览';
    } else if (state.busy) {
      text = '判断中…'; variant = 'pri';
    } else if (state.handshakeBusy) {
      text = '检查母体…'; variant = 'pri';
    } else if (state.unavailable) {
      text = '母体未就绪'; variant = 'warn'; lampKind = 'warn';
    } else if (state.modelStatus === 'idle') {
      text = '母体待启动'; variant = ''; lampKind = '';
    } else if (state.modelStatus === 'loading') {
      text = '母体加载中…'; variant = 'warn'; lampKind = 'warn';
    } else if (state.modelStatus === 'ok') {
      text = '母体就绪'; variant = 'ok'; lampKind = 'ok';
    }
    dom.status.className = 'badge ask-status' + (variant ? ' badge-' + variant : '');
    clear(dom.status);
    append(dom.status, [u().lamp(lampKind), text]);

    var blocked = !live || !!state.unavailable;
    dom.input.disabled = blocked;
    dom.input.placeholder = blocked
      ? (live ? '母体未就绪，暂不能提问' : '静态预览不可提问')
      : (state.modelStatus === 'idle'
        ? '可直接提问；首次会先加载母体（约 3–12 秒）'
        : '例如：我们的模型在测试集上比基线高 4 个点');
    dom.send.disabled = blocked || state.busy;
    clear(dom.send);
    if (state.busy) {
      append(dom.send, [h('span', { class: 'ask-spin', 'aria-hidden': 'true' }), '判断中…']);
    } else {
      append(dom.send, ['发送']);
    }
  }

  function updateByline() {
    if (!dom.byline) return;
    var agent = selectedAgent();
    var parts = ['由 ' + (agent ? agent.id : '默认分类') + ' 判断'];
    if (agent && agent.capability) parts.push(agent.capability);
    if (agent && agent.threshold !== null && agent.threshold !== undefined) {
      parts.push('阈值 ' + agent.threshold.toFixed(2));
    }
    var table = selectedTable();
    if (table) parts.push('目标表 ' + table.name);
    dom.byline.textContent = parts.join(' · ');
  }

  function updateAlert() {
    if (!dom.alert) return;
    clear(dom.alert);
    if (!isLive()) {
      dom.alert.hidden = true;
      return;
    }
    if (state.unavailable) {
      // 「未就绪」不是报错：用中性提示条，不染危险色。
      dom.alert.hidden = false;
      dom.alert.className = 'ask-alert notice';
      append(dom.alert, [
        h('span', { class: 'ask-alert-text' }, h('b', { text: '母体未就绪：' }), state.unavailable),
        h('button', {
          type: 'button',
          class: 'btn btn-sm',
          disabled: state.handshakeBusy,
          on: { click: function () { refreshHandshake(); } }
        }, state.handshakeBusy ? '检查中…' : '重新检查母体')
      ]);
      return;
    }
    if (state.contextError) {
      dom.alert.hidden = false;
      dom.alert.className = 'ask-alert notice notice-warn';
      append(dom.alert, [h('span', { class: 'ask-alert-text' },
        h('b', { text: '接口未就绪：' }), state.contextError)]);
      return;
    }
    if (state.hsError) {
      dom.alert.hidden = false;
      dom.alert.className = 'ask-alert notice notice-warn';
      append(dom.alert, [h('span', { class: 'ask-alert-text' },
        h('b', { text: '母体状态读取失败：' }), state.hsError + '（仍可直接提问）')]);
      return;
    }
    dom.alert.hidden = true;
  }

  // 提示条挂在输入区上方：抽屉模式下不会盖住「发送」，整页模式下跟着抽屉走。
  function toast(message, isError) {
    if (!dom.toast) return;
    dom.toast.textContent = String(message);
    dom.toast.className = 'ask-toast glass-3 is-show' + (isError ? ' is-err' : '');
    if (toastTimer) clearTimeout(toastTimer);
    toastTimer = setTimeout(function () {
      if (!dom.toast) return;
      dom.toast.className = 'ask-toast glass-3';
      // 淡出结束后再清字，live region 不会播报一条看不见的旧消息。
      setTimeout(function () {
        if (dom.toast && dom.toast.className.indexOf('is-show') < 0) dom.toast.textContent = '';
      }, 260);
    }, TOAST_MS);
  }

  /* ------------------------------------------------------------ 结果卡 */

  function renderThread() {
    if (!dom.thread) return;
    clear(dom.thread);
    if (!isLive()) {
      dom.thread.appendChild(h('div', { class: 'empty ask-mock' },
        h('div', { class: 'empty-title', text: '这是静态预览，需启动 MixAI.exe 才能问答' }),
        h('div', { class: 'empty-sub',
          text: '当前页面用 file:// 打开，不会发起任何网络请求。启动 MixAI.exe 后，从它打开的 http://127.0.0.1:8765 页面即可提问。' })));
      return;
    }
    if (!state.entries.length) {
      dom.thread.appendChild(emptyState());
      return;
    }
    state.entries.forEach(function (entry) {
      dom.thread.appendChild(entryNode(entry));
    });
  }

  function sampleButton(text) {
    return h('button', {
      type: 'button',
      class: 'ask-sample',
      on: {
        click: function () {
          if (dom.input.disabled) return;
          dom.input.value = text;
          state.draft = text;
          autoGrow();
          dom.input.focus();
        }
      }
    }, text);
  }

  function emptyState() {
    return h('div', { class: 'empty ask-empty' },
      h('div', { class: 'ask-empty-mark', 'aria-hidden': 'true', text: '✦' }),
      h('div', { class: 'empty-title', text: '问一句，交给现有 infer' }),
      h('div', { class: 'empty-sub', text: '一句话 → POST /api/infer → 结构化结果；不新增第二套逻辑。' }),
      h('div', { class: 'ask-samples' },
        sampleButton('我们的模型在测试集上比基线高 4 个点'),
        sampleButton('在跨域测试集上，模型的准确率下降了 15 个点')));
  }

  function entryNode(entry) {
    var meta = '你 · ' + fmtClock(entry.at) + (entry.persona ? ' · ' + entry.persona : '');
    return h('div', { class: 'ask-entry' },
      h('div', { class: 'ask-q' }, h('div', { class: 'ask-q-bubble', text: entry.text })),
      h('div', { class: 'tiny ask-q-meta', text: meta }),
      resultCard(entry));
  }

  // 三态靠形状区分：实心圆（ok）/ 半填充环（abstain）/ 方块（unavailable），
  // 加上边框形态（实线左轨 vs 虚线整框）与措辞，不单靠颜色。
  function cardTop(entry, cls, code, title) {
    return h('div', { class: 'ask-card-top' },
      h('span', { class: 'ask-mark ' + cls, 'aria-hidden': 'true' }),
      h('span', { class: 'ask-card-title', text: title }),
      h('span', { class: 'code-chip ask-state-code', text: code }),
      h('span', { class: 'ask-time num',
        text: fmtClock(entry.at) + (entry.ms ? ' · ' + (entry.ms / 1000).toFixed(1) + 's' : '') }));
  }

  function resultCard(entry) {
    if (entry.status === 'pending') return pendingCard(entry);
    if (entry.status === 'error') return errorCard(entry);
    var resp = entry.resp || {};
    var meta = STATUS_META[entry.status] || STATUS_META.unavailable;
    var card = h('div', { class: 'ask-card ' + meta.cls });
    card.appendChild(cardTop(entry, meta.cls, entry.status, meta.title));

    var reason = reasonOf(resp);
    if (entry.status === 'unavailable') {
      card.appendChild(reasonRow(reason || '引擎没有返回可用答案'));
    } else {
      card.appendChild(h('div', { class: 'ask-label', text: labelOf(resp) }));
      card.appendChild(confidenceRow(resp.confidence));
      if (entry.status === 'abstain') card.appendChild(reasonRow(reason || '应答未给原因'));
      if (resp.result !== undefined && resp.result !== null && typeof resp.result === 'object') {
        card.appendChild(jsonBlock('result', resp.result));
      }
    }

    // unavailable / abstain 的原因已经单独成行，折叠区里不再重复一遍。
    var detail = detailSection(resp.detail, entry.status !== 'ok');
    if (detail) card.appendChild(detail);
    card.appendChild(actionsFor(entry));
    return card;
  }

  function pendingCard(entry) {
    return h('div', { class: 'ask-card is-pending' },
      h('div', { class: 'ask-card-top' },
        h('span', { class: 'ask-mark is-busy', 'aria-hidden': 'true' }),
        h('span', { class: 'ask-card-title', text: '正在判断…' }),
        h('span', { class: 'code-chip ask-state-code', text: 'pending' })),
      h('div', { class: 'ask-pending-row' },
        h('span', { class: 'mono', text: 'POST /api/infer · ' + (entry.persona || '默认子体') })));
  }

  function errorCard(entry) {
    return h('div', { class: 'ask-card is-error' },
      cardTop(entry, 'is-error', entry.error || 'error', '请求失败'),
      h('div', { class: 'ask-reason' },
        h('b', { text: '错误码：' }), entry.error || 'ERROR',
        h('div', { class: 'ask-detail-text', text: entry.errorText || '请求没有完成' })),
      actionsFor(entry));
  }

  function reasonRow(text) {
    return h('div', { class: 'ask-reason' }, h('b', { text: '原因：' }), text);
  }

  function labelOf(resp) {
    if (resp.label !== undefined && resp.label !== null && String(resp.label) !== '') {
      return String(resp.label);
    }
    var result = resp.result;
    if (result !== undefined && result !== null) {
      if (typeof result === 'string' || typeof result === 'number' || typeof result === 'boolean') {
        return String(result);
      }
      return '（结构化结果，见下方 JSON）';
    }
    return '—';
  }

  function confidenceRow(conf) {
    var row = h('div', { class: 'ask-conf' }, h('span', { class: 'ask-conf-label', text: '置信度' }));
    if (typeof conf === 'number' && isFinite(conf)) {
      var m = u().meter(conf);
      m.el.classList.add('ask-conf-meter');
      row.appendChild(m.el);
      row.appendChild(h('span', { class: 'ask-conf-num num',
        text: (Math.max(0, Math.min(1, conf)) * 100).toFixed(1) + '%' }));
    } else {
      row.appendChild(h('span', { class: 'ask-conf-num num', text: '—' }));
      row.appendChild(h('span', { class: 'tiny', text: '应答未给置信度' }));
    }
    return row;
  }

  function detailSection(detail, skipReason) {
    if (detail === null || detail === undefined) return null;
    if (typeof detail === 'string') {
      return detail ? h('div', { class: 'ask-detail' },
        h('div', { class: 'ask-detail-text', text: detail })) : null;
    }
    if (typeof detail !== 'object') {
      return h('div', { class: 'ask-detail' },
        h('div', { class: 'ask-detail-text', text: String(detail) }));
    }
    if (Array.isArray(detail)) return jsonBlock('detail', detail);
    var keys = Object.keys(detail);
    if (!keys.length) return null;

    var wrap = h('div', { class: 'ask-detail' });
    var reason = skipReason ? null : (detail.error || detail.reason || detail.message);
    if (reason !== undefined && reason !== null && reason !== '') {
      wrap.appendChild(reasonRow(typeof reason === 'string' ? reason : safeJSON(reason)));
    }

    var box = h('details', { class: 'ask-fold' },
      h('summary', { class: 'ask-fold-sum', text: '查看 detail · ' + keys.length + ' 项' }));
    var body = h('div', { class: 'ask-fold-body' });
    var rows = [];
    var rest = {};
    keys.forEach(function (key) {
      var value = detail[key];
      if (key === 'error' || key === 'reason' || key === 'message') {
        if (skipReason) rows.push([key, value === null || value === undefined ? '—' : String(value)]);
        return;
      }
      if (value === null || typeof value === 'string' || typeof value === 'number' || typeof value === 'boolean') {
        rows.push([key, value === null ? '—' : String(value)]);
      } else {
        rest[key] = value;
      }
    });
    if (rows.length) body.appendChild(u().kv(rows));
    if (Object.keys(rest).length) body.appendChild(jsonBlock('detail', rest));
    box.appendChild(body);
    wrap.appendChild(box);
    return wrap;
  }

  function jsonBlock(title, value) {
    return h('details', { class: 'ask-fold' },
      h('summary', { class: 'ask-fold-sum', text: title + ' · JSON' }),
      h('pre', { class: 'json sunken ask-pre', text: safeJSON(value) }));
  }

  function actionsFor(entry) {
    var box = h('div', { class: 'ask-actions' });

    function copyButton() {
      return h('button', {
        type: 'button',
        class: 'btn btn-sm ask-btn-copy',
        on: { click: function (ev) { copyEntry(entry, ev.currentTarget); } }
      }, '复制 JSON');
    }

    if (entry.status === 'ok') {
      box.appendChild(copyButton());

      if (entry.saved) {
        // 成功：只留结果说明和跳转，不再给第二个「存为记录」。
        box.appendChild(h('span', { class: 'ask-note ask-saved' },
          '已存到 ' + savedTableName(entry) + ' 第 ' + savedIdText(entry) + ' 行 · ',
          h('a', {
            href: '#/data',
            text: '去数据面板看',
            on: { click: function () { if (!state.pageMode) closeDrawer(false); } }
          })));
        return box;
      }

      var live = isLive();
      var table = selectedTable();
      box.appendChild(h('button', {
        type: 'button',
        class: 'btn btn-sm',
        disabled: !live || !table || entry.saving,
        title: !live ? '这是静态预览，需启动 MixAI.exe 才能保存'
          : (!table ? '目标表未就绪，暂不能保存'
            : (entry.saveErrorCode ? '重新尝试写入 ' + table.name : '把这句原话和结果写入 ' + table.name)),
        on: { click: function () { saveEntry(entry); } }
      }, entry.saving ? '保存中…' : (entry.saveErrorCode ? '重试保存' : '存为记录')));

      if (!live) {
        box.appendChild(h('span', { class: 'ask-note', text: '这是静态预览，需启动 MixAI.exe 才能保存。' }));
      } else if (!table) {
        box.appendChild(h('span', { class: 'ask-note', text: '目标表未就绪，记录不能保存；可稍后重试。' }));
      } else if (entry.saveErrorCode) {
        box.appendChild(h('span', { class: 'ask-note ask-save-err' },
          '保存失败：' + saveErrorText(entry) + '。'));
      } else if (entry.saving) {
        box.appendChild(h('span', { class: 'ask-note', text: '正在写入 ' + table.name + '…' }));
      }
    } else if (entry.status === 'abstain') {
      box.appendChild(copyButton());
      box.appendChild(h('span', { class: 'ask-note',
        text: '没把握的结果不写入表（abstain 不提供「存为记录」）。' }));
    } else {
      box.appendChild(copyButton());
      box.appendChild(h('button', {
        type: 'button',
        class: 'btn btn-sm',
        on: { click: function () { retry(entry); } }
      }, '重试'));
    }
    return box;
  }

  function savedTableName(entry) {
    if (entry.saved && entry.saved.tableName) return entry.saved.tableName;
    if (entry.saved && entry.saved.table) return entry.saved.table;
    var table = selectedTable();
    return table ? table.name : '当前表';
  }

  function savedIdText(entry) {
    var id = entry.saved ? entry.saved.id : null;
    return id === null || id === undefined ? '新' : String(id);
  }

  function saveErrorText(entry) {
    var code = String(entry.saveErrorCode || 'ERROR');
    if (code === 'TABLE_NOT_FOUND') return '没有这张表（TABLE_NOT_FOUND），记录未保存';
    if (code === 'INVALID') return '记录内容不合法（INVALID），记录未保存';
    if (code === 'NETWORK') return '网络错误，记录未保存，请重试';
    if (code === 'TIMEOUT') return '保存超时，记录未保存，请重试';
    if (code === 'NO_TABLE') return '目标表未就绪，记录未保存';
    return '保存失败（' + code + '），记录未保存，请重试';
  }

  function saveEntry(entry) {
    if (!isLive()) {
      toast('这是静态预览，需启动 MixAI.exe 才能保存', true);
      return;
    }
    if (entry.saving || entry.saved) return;
    var table = selectedTable();
    if (!table) {
      entry.saveErrorCode = 'NO_TABLE';
      entry.saveError = '目标表未就绪';
      renderThread();
      return;
    }

    var resp = entry.resp || {};
    var data = { text: entry.text };
    if (resp.label !== undefined && resp.label !== null && String(resp.label) !== '') data.label = resp.label;
    if (typeof resp.confidence === 'number' && isFinite(resp.confidence)) data.confidence = resp.confidence;
    // label 缺失但 result 是标量时补一个 result；detail 整个不写进记录。
    if (data.label === undefined &&
        (typeof resp.result === 'string' || typeof resp.result === 'number' || typeof resp.result === 'boolean')) {
      data.result = resp.result;
    }

    var keepScroll = dom.thread ? dom.thread.scrollTop : 0;
    entry.saving = true;
    entry.saveError = '';
    entry.saveErrorCode = '';
    renderThread();
    if (dom.thread) dom.thread.scrollTop = keepScroll;

    requestJSON('/api/records', { table: table.id, data: data }, RECORD_TIMEOUT).then(function (res) {
      if (!res || res.ok !== true) {
        var bad = new Error((res && res.message) || '保存请求没有返回 ok');
        bad.code = (res && res.error) || 'INVALID';
        throw bad;
      }
      entry.saved = { table: table.id, tableName: table.name, id: res.id };
      toast('已存到 ' + savedTableName(entry) + ' 第 ' + savedIdText(entry) + ' 行');
    }).catch(function (err) {
      entry.saveErrorCode = errLabel(err);
      entry.saveError = errText(err);
      toast('保存失败：' + saveErrorText(entry), true);
    }).then(function () {
      entry.saving = false;
      renderThread();
      if (entry.saved) scrollThread();
      else if (dom.thread) dom.thread.scrollTop = keepScroll;
    });
  }

  function copyEntry(entry, button) {
    var payload = {
      capability: entry.capability,
      persona: entry.persona,
      inputs: { text: entry.text },
      response: entry.resp,
      at: new Date(entry.at).toISOString()
    };
    copyText(JSON.stringify(payload, null, 2)).then(function () {
      toast('JSON 已复制');
      if (!button) return;
      var old = button.textContent;
      button.textContent = '已复制';
      setTimeout(function () { button.textContent = old; }, COPIED_MS);
    }).catch(function (err) {
      toast('复制失败：' + errText(err), true);
    });
  }

  function copyText(text) {
    if (global.navigator && global.navigator.clipboard && global.navigator.clipboard.writeText) {
      return global.navigator.clipboard.writeText(text);
    }
    return new Promise(function (resolve, reject) {
      var area = document.createElement('textarea');
      area.value = text;
      area.setAttribute('readonly', 'readonly');
      area.style.position = 'fixed';
      area.style.left = '-9999px';
      document.body.appendChild(area);
      area.select();
      try {
        if (!document.execCommand('copy')) throw new Error('execCommand(copy) returned false');
        resolve();
      } catch (err) {
        reject(err);
      } finally {
        document.body.removeChild(area);
      }
    });
  }

  /* ------------------------------------------------------------ 整页 #/ask */

  function renderPage(root) {
    mount();
    if (!state.mounted) return function () {};
    closeDrawer(false);
    state.pageMode = true;
    dom.pill.hidden = true;

    var live = isLive();
    var host = h('div', { class: 'ask-page-host' });
    root.appendChild(h('div', { class: 'page ask-page' },
      u().pageHead('问一句',
        '整页连续问答：一句话 → 现有 /api/infer → 三态结果；不新增第二套逻辑。',
        u().badge(live ? 'live · infer' : 'mock 静态预览', live ? 'ok' : 'pri')),
      host));

    dom.drawer.classList.remove('is-open');
    dom.drawer.classList.add('ask-drawer--page');
    dom.drawer.removeAttribute('aria-hidden');
    dom.drawer.style.height = '';
    host.appendChild(dom.drawer);

    ensureContext();
    updateStatus();
    updateAlert();
    updateByline();
    renderThread();
    global.setTimeout(function () { if (!dom.input.disabled) dom.input.focus(); }, FOCUS_MS);

    return function cleanup() {
      state.pageMode = false;
      dom.drawer.classList.remove('ask-drawer--page');
      dom.drawer.style.height = state.drawerHeight ? Math.round(state.drawerHeight) + 'px' : '';
      dom.drawer.setAttribute('aria-hidden', 'true');
      document.body.appendChild(dom.drawer);
      dom.pill.hidden = false;
    };
  }

  /* ------------------------------------------------------------ 注册 */

  if (typeof MX.register === 'function') MX.register('ask', { title: '问一句', render: renderPage });
  MX.ask = {
    mount: mount,
    renderPage: renderPage,
    open: openDrawer,
    close: function () { closeDrawer(true); }
  };
})(window);
