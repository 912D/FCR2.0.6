/* guard.js —— 守护层（全局兜底，零侵入）
 *
 * 只做三件"界面自己发现、说人话、给按钮"的事：
 *   G1 服务哨兵   /api/health 连续失联 → 顶部横幅 +【重新连接】
 *   G2 标签白名单 /api/infer 的结果不在子体 decode.choices 里 → 改写成弃权
 *   G3 空表建议   暴露 MX.guard.advise / seedTable 给运行面板用（不自己挂 DOM）
 *
 * 原则：
 *   · 不改任何面板模块，只包装 window.fetch 与一个定时器；
 *   · 不假设服务怎么启动（不写死端口、不发自定义协议、不调 /api/settings）；
 *   · 自身任何异常只 console.warn，绝不影响原有界面；
 *   · 样式全部走 css/guard.css 的类名，不写内联色值。
 */
(function (global) {
  'use strict';

  var MX = global.MX;
  if (!MX || !MX.util || !MX.util.live) return;   // 静态 mock 模式不需要守护层
  var U = MX.util;
  var h = U.h;

  var HEALTH_INTERVAL = 15000;
  var FAIL_THRESHOLD = 2;      // 连续两次失败才报警，避免刷新瞬间的抖动
  var PROBE_TIMEOUT = 4000;

  /* ------------------------------------------------------------ 工具 */

  function warn(where, err) {
    try { console.warn('[guard] ' + where + '：' + (err && err.message ? err.message : err)); }
    catch (e) { /* console 都没有就算了 */ }
  }

  function getJSON(path, timeoutMs) {
    var ctl = typeof AbortController === 'function' ? new AbortController() : null;
    var timer = ctl ? setTimeout(function () { ctl.abort(); }, timeoutMs || PROBE_TIMEOUT) : null;
    var init = { cache: 'no-store' };
    if (ctl) init.signal = ctl.signal;
    return fetch(path, init).then(function (r) {
      if (timer) clearTimeout(timer);
      if (!r.ok) throw new Error('HTTP ' + r.status);
      return r.json();
    }, function (err) {
      if (timer) clearTimeout(timer);
      throw err;
    });
  }

  function postJSON(path, body, timeoutMs) {
    var ctl = typeof AbortController === 'function' ? new AbortController() : null;
    var timer = ctl ? setTimeout(function () { ctl.abort(); }, timeoutMs || 10000) : null;
    var init = {
      method: 'POST',
      cache: 'no-store',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body || {})
    };
    if (ctl) init.signal = ctl.signal;
    return fetch(path, init).then(function (r) {
      if (timer) clearTimeout(timer);
      return r.text().then(function (text) {
        var data = null;
        try { data = JSON.parse(text); } catch (e) { /* 非 JSON 响应 */ }
        if (!r.ok) {
          var err = new Error('HTTP ' + r.status + (data && data.message ? '：' + data.message : ''));
          err.code = data && data.error;
          throw err;
        }
        return data;
      });
    }, function (err) {
      if (timer) clearTimeout(timer);
      throw err;
    });
  }

  /* ============================================================ G1 服务哨兵 */

  var banner = null;
  var bannerOpen = false;
  var failures = 0;
  var probing = false;

  function ensureBanner() {
    if (banner && document.body.contains(banner)) return banner;
    banner = h('div', { class: 'guard-banner', role: 'alert' },
      h('span', { class: 'guard-banner-mark', 'aria-hidden': 'true', text: '!' }),
      h('div', { class: 'guard-banner-text' },
        h('b', { text: '本机服务失联了' }),
        h('span', { text: ' 工作台连不上服务：它可能被关掉了，或者正在重启。' +
          '规则与数据都还在库里，重新连上就能继续。' })),
      h('div', { class: 'guard-banner-actions' },
        h('button', { type: 'button', class: 'btn btn-sm', on: { click: retry } }, '重新连接'),
        h('button', { type: 'button', class: 'btn btn-sm btn-ghost', on: { click: function () { location.reload(); } } }, '刷新页面')));
    document.body.appendChild(banner);
    return banner;
  }

  function openBanner() {
    if (bannerOpen) return;
    bannerOpen = true;
    var box = ensureBanner();
    box.classList.add('is-open');
    document.body.classList.add('has-guard-banner');
    document.body.style.setProperty('--guard-banner-h', box.offsetHeight + 'px');
  }

  function closeBanner() {
    if (!bannerOpen) return;
    bannerOpen = false;
    if (banner) banner.classList.remove('is-open');
    document.body.classList.remove('has-guard-banner');
    document.body.style.setProperty('--guard-banner-h', '0px');
  }

  function retry() {
    if (probing) return;
    probing = true;
    probe().then(function (ok) {
      probing = false;
      if (ok) closeBanner();
      else openBanner();
    });
  }

  function probe() {
    return getJSON('api/health', PROBE_TIMEOUT).then(function (health) {
      if (health && health.ok) { failures = 0; return true; }
      failures += 1;
      return false;
    }, function () {
      failures += 1;
      return false;
    });
  }

  function sentinel() {
    probe().then(function (ok) {
      if (ok) { closeBanner(); return; }
      if (failures >= FAIL_THRESHOLD) openBanner();
    }).catch(function (err) { warn('哨兵', err); });
  }

  /* ============================================================ G2 标签白名单 */

  var choicesCache = null;

  /* 子体 id → { field, choices }。field 是 decode.field（结果落在哪个键），
     没有就退回 label；choices 是白名单本身。 */
  function loadChoices() {
    if (choicesCache) return Promise.resolve(choicesCache);
    return getJSON('api/ui/agents', 6000).then(function (payload) {
      var list = (payload && payload.agents) || [];
      var map = Object.create(null);
      list.forEach(function (a) {
        var decode = a && a.spec && a.spec.decode;
        if (!decode || !Array.isArray(decode.choices) || !decode.choices.length) return;
        map[String(a.id)] = {
          field: String(decode.field || 'label'),
          choices: decode.choices.map(String)
        };
      });
      choicesCache = map;
      return map;
    }).catch(function (err) {
      warn('读取子体白名单', err);
      return Object.create(null);   // 读不到就不拦：宁可放过，不可误判
    });
  }

  function personaOf(init) {
    if (!init || typeof init.body !== 'string') return '';
    try {
      var body = JSON.parse(init.body);
      return String(body.persona || body.subagent_id || body.agent || '');
    } catch (e) { return ''; }
  }

  function isInfer(url, init) {
    if (!init || !init.body) return false;
    return String(url).replace(/^\//, '').indexOf('api/infer') >= 0;
  }

  /* 越界改写：保留原值到 fp_raw，把 status 改成 abstain，
     并把原因写进 detail.reason —— 问一句面板优先读它，弃权卡片才说人话。 */
  function rewrite(data, persona, spec) {
    if (!data || String(data.status) !== 'ok') return null;
    var field = spec.field;
    var value = data[field];
    // 后端把标签放在顶层 label，多字段在 detail.fields；decode.field（如 kind）
    // 只是"标签落在哪个键上"的声明。只读 data[field] 会恒为 undefined，
    // 于是白名单从来没生效过——这里按 field → label → detail.fields[field] 依次取。
    if (value === null || value === undefined) value = data.label;
    if (value === null || value === undefined) {
      var fields = data.detail && data.detail.fields;
      if (fields && typeof fields === 'object') value = fields[field];
    }
    if (value === null || value === undefined) return null;
    if (spec.choices.indexOf(String(value)) >= 0) return null;
    var note = '模型给出的「' + value + '」不在子体「' + persona + '」允许的选项里（' +
      spec.choices.join(' / ') + '），已按弃权处理';
    data.fp_raw = value;
    data.fp_note = note;
    data.status = 'abstain';
    data.abstain = true;
    delete data[field];
    if (field !== 'label') delete data.label;
    if (data.detail && typeof data.detail === 'object') {
      if (!data.detail.reason) data.detail.reason = note;
    } else if (typeof data.detail !== 'string' || !data.detail) {
      data.detail = { reason: note };
    }
    return data;
  }

  function installFetchGuard() {
    var raw = global.fetch;
    if (typeof raw !== 'function') return;

    global.fetch = function (input, init) {
      var url = typeof input === 'string' ? input : (input && input.url) || '';
      if (!isInfer(url, init)) return raw.call(global, input, init);

      var persona = personaOf(init);
      return loadChoices().then(function (map) {
        return raw.call(global, input, init).then(function (resp) {
          var spec = persona ? map[persona] : null;
          if (!spec || !resp.ok) return resp;
          return resp.clone().json().then(function (data) {
            var next = rewrite(data, persona, spec);
            if (!next) return resp;
            return new Response(JSON.stringify(next), {
              status: 200,
              headers: { 'Content-Type': 'application/json' }
            });
          }).catch(function () { return resp; });   // 读不动就原样放行
        });
      }).catch(function (err) {
        warn('标签校验', err);
        return raw.call(global, input, init);
      });
    };
  }

  /* ============================================================ G3 空表建议 */

  /* 按列类型造值：只认 number / bool / text 三种（pack_schema 就登记这三种）。
     刻意只填一部分列 —— "缺字段就补默认值"的初始化规则才有东西可跑。 */
  function sampleValue(col, rowIndex) {
    var key = String(col.key || '');
    if (col.type === 'number') {
      if (key === 'id' || /_id$/.test(key)) return rowIndex + 1;
      if (/age/.test(key)) return [34, 45, 26][rowIndex % 3];
      if (/fever|temp/.test(key)) return [38.6, 37.2, 36.8][rowIndex % 3];
      if (/amount|price|total/.test(key)) return [1200, 6000, 300][rowIndex % 3];
      return rowIndex + 1;
    }
    if (col.type === 'bool') return rowIndex % 2 === 0;
    if (key === 'id' || /_id$/.test(key)) return String(rowIndex + 1);
    if (/region/.test(key)) return ['north', 'east', 'south'][rowIndex % 3];
    if (/status|state/.test(key)) return 'draft';
    return key + '-' + (rowIndex + 1);
  }

  function buildRows(table, count) {
    var cols = (table && table.schema) || [];
    var rows = [];
    for (var i = 0; i < count; i++) {
      var row = {};
      cols.forEach(function (col, ci) {
        // 每行只填三分之一的列：其余留空，交给规则去补
        if (ci % 3 !== i % 3) return;
        row[col.key] = sampleValue(col, i);
      });
      rows.push(row);
    }
    return rows;
  }

  function seedTable(tableId, table, count) {
    var rows = buildRows(table, count || 3);
    return rows.reduce(function (chain, data) {
      return chain.then(function (done) {
        return postJSON('api/records', { table: tableId, data: data }, 8000)
          .then(function () { return done + 1; });
      });
    }, Promise.resolve(0));
  }

  /* 建议框：标题 + 原因 + 一个按钮。按钮自己负责禁用 / 成功 / 失败三态。 */
  function advise(title, why, actionLabel, onAction) {
    var note = h('span', { class: 'guard-advise-note' });
    var btn = h('button', { type: 'button', class: 'btn btn-sm', text: actionLabel });
    var box = h('div', { class: 'guard-advise' },
      h('div', { class: 'guard-advise-title', text: title }),
      h('div', { text: why }),
      h('div', { class: 'guard-advise-actions' }, btn, note));

    btn.addEventListener('click', function () {
      if (btn.disabled) return;
      btn.disabled = true;
      btn.textContent = '正在写入…';
      note.textContent = '';
      note.classList.remove('is-err');
      Promise.resolve().then(onAction).then(function (msg) {
        box.classList.add('is-done');
        btn.textContent = '已写入';
        note.textContent = msg || '完成';
      }).catch(function (err) {
        btn.disabled = false;
        btn.textContent = actionLabel;
        note.classList.add('is-err');
        note.textContent = '写入失败：' + (err && err.message ? err.message : String(err));
      });
    });
    return box;
  }

  /* ------------------------------------------------------------ 挂载 */

  MX.guard = { advise: advise, seedTable: seedTable, buildRows: buildRows };

  try {
    installFetchGuard();
    sentinel();
    setInterval(sentinel, HEALTH_INTERVAL);
  } catch (err) {
    warn('守护层未启用', err);
  }
})(window);
