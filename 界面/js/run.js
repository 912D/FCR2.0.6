/* run.js —— 04 运行面板
 * trace 回放器：点「运行」后每 300ms 落下一条 step，同时点亮本轮命中的规则。
 * 离线放 mock trace；连着本机服务时点「运行」会真的跑一轮再回放。
 *
 * 与后端约定（docs/机制层-给UI-agent.md）：
 *   · POST /api/run 不传 table 时后端自己挑「记录最多的业务表」；
 *   · steps 为空是数据决定的正常态（rounds=1 / reason=no_change），不是失败；
 *   · 单条记录可能带 EvalError，records[].error 原样展示，其余记录照跑；
 *   · state_after 里 null = 没落库，"" = 填了空串，缺键 = 规则没碰过这个字段。
 */
(function (global) {
  'use strict';

  var MX = global.MX;
  var U = MX.util;
  var h = U.h, clear = U.clear, badge = U.badge;
  var pageHead = U.pageHead, card = U.card, notice = U.notice;

  var INTERVAL = 300;

  /* 动作 → 徽标配色。stop / finish 只是收尾，不该和真正写字段的 set / infer 抢强调色。 */
  var ACTION_VARIANT = {
    set: 'pri',
    infer: 'pri',
    skip: 'warn',
    stop: 'muted',
    finish: 'muted',
    'foreach.begin': 'mono',
    'foreach.end': 'mono'
  };

  function actionBadge(action) {
    return badge(action, ACTION_VARIANT[action] || 'mono');
  }

  function pad2(n) { return String(n).padStart(2, '0'); }

  /* run_id 是不透明字符串（不要依赖它的格式）：界面上只露头 8 位，完整值挂在 title。 */
  function shortId(id) {
    var s = String(id == null ? '' : id);
    return s.length > 8 ? s.slice(0, 8) + '…' : s;
  }

  function detailLine(detail) {
    var keys = Object.keys(detail || {}).filter(function (k) { return k !== 'record_id'; });
    if (keys.length === 0) return '（无 detail）';
    return keys.map(function (k) { return k + ' = ' + JSON.stringify(detail[k]); }).join(' · ');
  }

  async function render(root) {
    var loaded = await Promise.all([
      U.load('rules'),
      U.load('steps'),
      U.load('tables'),
      U.live ? U.get('api/health').catch(function () { return null; }) : Promise.resolve(null)
    ]);
    var rawRules = loaded[0];
    var rules = (Array.isArray(rawRules) ? rawRules : []).slice()
      .sort(function (a, b) { return a.priority - b.priority; });
    var traceData = loaded[1] || {};
    var steps = traceData.steps || [];
    var tables = Array.isArray(loaded[2]) ? loaded[2] : [];
    var health = loaded[3];

    /* 包名有三个来源，按可信度排序：这次运行的 run.pack → 服务实际加载的包（health.pack）
       → 页面 manifest。任何一个都别再显示成「—」。 */
    var run = traceData.run || null;
    var packName = (run && run.pack) || (health && health.pack) || '';

    var timer = null;
    var autorunTimer = null;
    var idx = 0;
    var playing = false;
    var disposed = false;
    var activeRow = null;
    var currentItem = null;
    var prevState = null;
    // 每次 运行 / 重置 / 离开面板都 +1；异步响应回来时令牌对不上就丢弃，
    // 免得慢引擎的旧结果盖掉新状态。
    var runToken = 0;
    // 在飞的 POST /api/run：重置或离开时要真的 abort，而不只是让响应过期。
    var inflight = null;
    var durationMs = run && typeof run.duration_ms === 'number' ? run.duration_ms : 0;
    var resultRows = [];

    var page = h('div', { class: 'page' });
    var headBadge = h('span', { class: 'badge badge-mono', title: run ? String(run.id) : '' });
    headBadge.textContent = run ? 'run ' + shortId(run.id) : '尚无运行';
    page.appendChild(pageHead(
      '运行面板',
      U.live
        ? '真数据：点「运行」会 POST api/run 并重绘'
        : 'mock trace：' + steps.length + ' 步，每步 ' + INTERVAL + 'ms',
      headBadge));

    /* ---------- 控制 ---------- */
    var statusText = h('span', { class: 'hint num', text: '就绪 · 共 ' + steps.length + ' 步' });
    var prog = U.progress();
    var errorNote = notice('err');
    errorNote.hidden = true;
    var calmNote = notice(null);
    calmNote.hidden = true;
    var adviseHost = h('div');
    var runBtn = h('button', { type: 'button', class: 'btn btn-primary', on: { click: start } }, '运行');
    var resetBtn = h('button', { type: 'button', class: 'btn', on: { click: reset } }, '重置');

    /* 这几个徽标在真跑后要就地更新，所以留引用 */
    var runBadge = badge(run ? 'run ' + shortId(run.id) : 'run —', 'mono');
    var packBadge = badge('pack ' + (packName || '—'));
    var recordsBadge = badge('records ' + U.fmtInt(run ? run.records : 0));
    var rulesBadge = badge('rules ' + (run ? run.rules : rules.length));
    var traceCount = h('span', { class: 'hint num', text: steps.length + ' 步' });

    var controls = card('控制',
      '一轮解释器按顺序执行动作，后写覆盖先写；离开时写回同一条记录',
      h('div', { class: 'stack' },
        h('div', { class: 'inline run-badges' }, runBadge, packBadge, recordsBadge, rulesBadge),
        h('div', { class: 'inline' }, runBtn, resetBtn),
        prog.el,
        errorNote,
        calmNote,
        adviseHost,
        h('div', { class: 'split' },
          statusText,
          h('span', { class: 'hint', text: U.live ? '回放间隔 ' + INTERVAL + 'ms' : '间隔 ' + INTERVAL + 'ms（mock）' }))));

    /* ---------- 规则队列 ---------- */
    var ruleRows = Object.create(null);
    var rulesPane = h('div', { class: 'rules-pane' });
    rules.forEach(function (r) {
      var cond = MX.ir.condText(r.when);
      var row = h('div', { class: 'rule-row' },
        h('span', { class: 'rule-pri mono num', text: 'P' + r.priority }),
        h('div', { class: 'rule-main' },
          h('div', { class: 'rule-head' },
            h('span', { class: 'rule-id mono', text: r.id }),
            r.gate ? badge('门 ' + r.gate, 'mono') : null),
          h('div', { class: 'rule-cond mono', title: cond, text: cond })),
        h('span', { class: 'rule-actions hint num', text: (r.do || []).length + ' 动作' }));
      ruleRows[r.id] = row;
      rulesPane.appendChild(row);
    });

    var rulesCard = card('规则（' + rules.length + '）', '按 priority 升序；琥珀色 = 本轮命中', rulesPane,
      { flush: true, headRight: badge('interpreter', 'mono') });

    /* ---------- 当前记录 ---------- */
    var stateBox = h('div', { class: 'state-chips' });
    var stateSub = h('div', { class: 'card-sub' });
    var stateCard = h('section', { class: 'card glass-2' },
      h('div', { class: 'card-head' },
        h('div', { class: 'grow' },
          h('div', { class: 'card-title', text: '当前记录' }),
          stateSub),
        h('div', { class: 'card-head-right' }, badge('state_after', 'mono'))),
      h('div', { class: 'card-body flush' }, stateBox));
    stateSub.textContent = U.live
      ? '取自最后一条 step 的 state_after；虚线 = 没落库（null），「空」= 填了空串，「未填」= 规则没碰过'
      : '取自最后一条 step 的 state_after（mock：record #2）';

    /* ---------- 本轮结果 ---------- */
    var resultBody = h('div', { class: 'stack run-result' });
    var resultCard = card('本轮结果',
      '每条记录跑了几轮、为什么停；单条 EvalError 不影响其余记录',
      resultBody, { flush: true, headRight: badge('records[]', 'mono') });

    /* ---------- trace ---------- */
    var traceList = h('ol', { class: 'trace' });
    var traceEmpty = h('li', {
      class: 'trace-empty hint',
      text: '尚未运行 · 点「运行」后这里每 ' + INTERVAL + 'ms 追加一条 step'
    });
    var traceCard = card('trace', '每条 step 的 seq / 规则 / 动作 / detail；展开可看 state_after',
      traceList, { flush: true, headRight: traceCount });

    var layout = h('div', { class: 'run-layout' },
      h('div', { class: 'stack' }, controls, rulesCard),
      h('div', { class: 'stack' }, stateCard, traceCard, resultCard));

    /* ---------- 行为 ---------- */

    var resultTable = '';

    /* state_after 可能带 schema 之外的键（规则写的），所以两边都要看：
       schema 给「未填」的列，state_after 给实际值。 */
    function schemaKeys() {
      var t = tables.filter(function (x) { return x.id === resultTable; })[0];
      return t && Array.isArray(t.schema) ? t.schema.map(function (c) { return c.key; }) : [];
    }

    function showState(stateAfter) {
      var prev = prevState;
      var next = stateAfter || {};
      prevState = next;
      clear(stateBox);
      var keys = schemaKeys().slice();
      Object.keys(next).forEach(function (k) { if (keys.indexOf(k) < 0) keys.push(k); });
      if (keys.length === 0) {
        stateBox.appendChild(h('span', { class: 'hint', text: '（这条 step 没有 state_after）' }));
        return;
      }
      keys.forEach(function (k) {
        var has = Object.prototype.hasOwnProperty.call(next, k);
        var v = has ? next[k] : undefined;
        var text, cls = 'state-chip mono';
        if (!has) { text = '未填'; cls += ' is-absent'; }
        else if (v === null || v === undefined) { text = '未填'; cls += ' is-null'; }
        else if (v === '') { text = '空'; cls += ' is-empty'; }
        else { text = U.fmtVal(v); }
        // 只给"这一条 step 真的改了值"的字段上高光：重建成新节点才能重新触发动画。
        var had = prev !== null && Object.prototype.hasOwnProperty.call(prev, k);
        var changed = prev !== null && (had !== has || (has && prev[k] !== v));
        stateBox.appendChild(h('span', { class: cls + (changed ? ' is-changed' : '') },
          h('b', { text: k }), ' ' + text));
      });
    }

    function appendStep(step) {
      if (traceEmpty.parentNode) traceList.removeChild(traceEmpty);
      var rid = step.detail && step.detail.record_id != null ? step.detail.record_id : '—';
      var item = h('li', { class: 'trace-item' },
        h('span', { class: 'trace-seq num', text: pad2(step.seq) }),
        h('div', { class: 'trace-main' },
          h('div', { class: 'trace-top' },
            badge('step ' + step.seq, 'mono'),
            actionBadge(step.action),
            h('span', { class: 'trace-rule mono', text: step.rule_id || '—' }),
            h('span', { class: 'hint num', text: 'record #' + rid })),
          h('div', { class: 'trace-detail mono', text: detailLine(step.detail) }),
          h('details', { class: 'trace-fold' },
            h('summary', { text: 'detail / state_after' }),
            h('pre', {
              class: 'json sunken',
              text: JSON.stringify(step.detail, null, 2) +
                '\n\nstate_after:\n' + JSON.stringify(step.state_after, null, 2)
            }))));
      traceList.appendChild(item);
      if (currentItem) currentItem.classList.remove('is-current');
      currentItem = item;
      item.classList.add('is-current');
      traceList.scrollTop = traceList.scrollHeight;
    }

    function highlight(step) {
      if (activeRow) {
        activeRow.classList.remove('is-active');
        activeRow.classList.add('is-done');
      }
      activeRow = null;
      if (!step.rule_id) return;
      var row = ruleRows[step.rule_id];
      if (!row) return;
      // 同一条规则可能连中好几步（foreach）：重新点亮时必须先把 done 摘掉。
      row.classList.remove('is-done');
      row.classList.add('is-active');
      activeRow = row;
      try { row.scrollIntoView({ block: 'nearest' }); } catch (e) { /* 旧浏览器没有该选项 */ }
    }

    function showError(msg) {
      errorNote.textContent = '运行失败：' + msg;
      errorNote.hidden = false;
    }

    function clearError() {
      errorNote.hidden = true;
      errorNote.textContent = '';
    }

    /* 「一步没动」不是故障：给一句人话，别弹红条。 */
    function showCalm(title, body) {
      clear(calmNote);
      calmNote.appendChild(h('b', { text: title }));
      calmNote.appendChild(h('span', { text: ' ' + body }));
      calmNote.hidden = false;
    }

    function clearCalm() {
      calmNote.hidden = true;
      clear(calmNote);
      clear(adviseHost);
    }

    function stopTimer() {
      if (timer) { clearTimeout(timer); timer = null; }
    }

    function finish() {
      playing = false;
      runBtn.disabled = false;
      timer = null;
      statusText.textContent = '完成 · ' + steps.length + ' 步 · ' +
        (U.live ? durationMs + 'ms（真跑）' : '模拟 ' + durationMs + 'ms');
    }

    function tick(myToken) {
      if (!playing || disposed || myToken !== runToken) return;
      if (idx >= steps.length) { finish(); return; }
      var step = steps[idx];
      idx += 1;
      appendStep(step);
      highlight(step);
      showState(step.state_after);
      prog.bar.style.width = (idx / steps.length * 100).toFixed(1) + '%';
      statusText.textContent = '运行中 · ' + idx + ' / ' + steps.length;
      if (idx >= steps.length) { finish(); return; }
      timer = setTimeout(function () { tick(myToken); }, INTERVAL);
    }

    function start() {
      if (disposed) return;
      clearError();
      clearCalm();
      if (U.live) { liveRun(); return; }
      if (playing) return;                 // 正在播：重复点「运行」直接忽略，不叠计时器
      if (steps.length === 0) {
        playing = false;
        runBtn.disabled = false;
        prog.bar.style.width = '0%';
        statusText.textContent = '没有可播放的 step';
        showCalm('这份 mock trace 是空的', '换一份 steps.json 或连上本机服务再点「运行」。');
        return;
      }
      if (idx >= steps.length) reset();    // 上一轮已播完：先清空再播，绝不叠加
      playing = true;
      runBtn.disabled = true;
      statusText.textContent = '运行中 · 0 / ' + steps.length;
      tick(runToken);
    }

    /* ---------- 本轮结果表 ---------- */

    function renderResults(rows, fired, idle) {
      clear(resultBody);
      resultRows = rows || [];
      if (fired && fired.length) {
        resultBody.appendChild(h('div', { class: 'inline run-badges' },
          h('span', { class: 'hint', text: '命中的规则：' }),
          fired.map(function (id) { return badge(id, 'mono'); })));
      }
      if (!resultRows.length) {
        resultBody.appendChild(h('div', { class: 'run-result-hint', text: idle
          ? '点「运行」后，这里列出每条记录跑了几轮、为什么停。'
          : '这次没有记录参与运行。' }));
        return;
      }
      var tbody = h('tbody');
      resultRows.forEach(function (r) {
        tbody.appendChild(h('tr', {},
          h('td', { class: 'num mono', text: '#' + r.record_id }),
          h('td', { class: 'num', text: U.fmtVal(r.rounds) }),
          h('td', {}, r.error
            ? badge('失败', 'warn')
            : badge(r.reason || '—', r.reason === 'no_change' ? 'muted' : 'mono')),
          h('td', { class: 'mono cell-clip', title: r.error || '',
            text: r.error ? String(r.error) : (r.reason === 'no_change' ? '一轮没有任何字段被写，正常收敛' : '—') })));
      });
      resultBody.appendChild(h('div', { class: 'table-wrap' }, h('table', { class: 'data-table' },
        h('thead', {}, h('tr', {},
          h('th', { class: 'num', text: '记录' }),
          h('th', { class: 'num', text: '轮数' }),
          h('th', { text: '结果' }),
          h('th', { text: '原因（error 原样展示）' }))),
        tbody)));
    }

    /* ---------- 空表建议：按这张表的列类型造几行 ---------- */

    function offerSeed(tableId) {
      if (!MX.guard || !MX.guard.advise) return;
      var table = tables.filter(function (t) { return t.id === tableId; })[0];
      if (!table) return;
      adviseHost.appendChild(MX.guard.advise(
        '表 ' + tableId + ' 里还没有记录',
        '没有记录，规则一条都不会命中（所以是 0 步）——这不是坏了。' +
        '点下面按钮，我按这张表登记的列类型造 3 行示例；大部分列留空，' +
        '好让「缺字段就补默认值」的规则先跑起来。',
        '造 3 行示例数据',
        function () {
          return MX.guard.seedTable(tableId, table, 3).then(function (n) {
            return '已写入 ' + n + ' 行 · 现在再点一次「运行」';
          });
        }));
    }

    /* 真跑：POST api/run → 就地换掉 steps 并播放。
       不整页重绘，否则刚跑完的 trace 会被清空。 */
    function abortInflight() {
      if (!inflight) return;
      var ctl = inflight;
      inflight = null;
      try { ctl.abort(); } catch (e) { /* 已经结束 */ }
    }

    function readRunError(res) {
      return res.text().then(function (text) {
        var msg = '';
        try { msg = (JSON.parse(text) || {}).message || ''; } catch (e) { /* 非 JSON 错误页 */ }
        throw new Error('POST api/run → HTTP ' + res.status + (msg ? '：' + msg : ''));
      });
    }

    function liveRun() {
      if (playing || disposed) return;
      abortInflight();                     // 上一发还没回来：先取消，别让后端排队两份
      var myToken = ++runToken;
      var ctl = new AbortController();
      inflight = ctl;
      playing = true;
      runBtn.disabled = true;
      stopTimer();
      statusText.textContent = '正在跑真数据…';
      fetch('api/run', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: '{}',
        cache: 'no-store',
        signal: ctl.signal
      })
        .then(function (r) {
          if (!r.ok) return readRunError(r);
          return r.json();
        })
        .then(function (res) {
          if (inflight === ctl) inflight = null;
          if (disposed || myToken !== runToken) return;  // 已被重置 / 离开面板：丢弃过期响应
          U.invalidate('steps');
          U.invalidate('records');
          /* 适配层：POST api/run 的 step 字段名是 state，
             而本面板（含 api/ui/steps 回放路径）统一消费 state_after。
             这里在前端补齐别名，回放与 state 卡片不再空白。 */
          var rawSteps = Array.isArray(res.steps) ? res.steps : [];
          var fresh = rawSteps.map(function (s) {
            if (s && s.state_after === undefined && s.state !== undefined) {
              var copy = {};
              Object.keys(s).forEach(function (k) { copy[k] = s[k]; });
              copy.state_after = s.state;
              return copy;
            }
            return s;
          });
          durationMs = Math.round((Number(res.elapsed) || 0) * 1000);
          resultTable = String(res.table || '');
          steps.length = 0;
          Array.prototype.push.apply(steps, fresh);
          clearTrace();                    // 只清 trace，不递增令牌（这次响应仍然有效）
          clearError();
          clearCalm();
          runBadge.textContent = 'run ' + shortId(res.run_id);
          headBadge.textContent = 'run ' + shortId(res.run_id);
          headBadge.title = String(res.run_id || '');
          packBadge.textContent = 'pack ' + (packName || '—');
          recordsBadge.textContent = 'records ' + U.fmtInt((res.records || []).length);
          rulesBadge.textContent = 'rules ' + U.fmtInt(rules.length);
          renderResults(res.records || [], res.fired_rules || []);

          if (steps.length === 0) {
            playing = false;
            runBtn.disabled = false;
            prog.bar.style.width = '0%';
            statusText.textContent = '跑完了 · 0 步';
            var recs = res.records || [];
            if (!recs.length) {
              showCalm('这张表里没有记录', '规则一条都不会命中，所以是 0 步。' +
                (resultTable ? '表 ' + resultTable + ' 现在是空的。' : ''));
              if (resultTable) offerSeed(resultTable);
            } else {
              showCalm('规则一步都没命中', '这轮没有任何字段被写，解释器就停了（rounds=1 / no_change）。' +
                '这是正常收敛，不是失败：多半是这条记录的字段已经填满，或者条件没对上。');
            }
            return;
          }
          playing = true;
          runBtn.disabled = true;
          statusText.textContent = '真跑 ' + durationMs + 'ms · 回放 ' + steps.length + ' 步';
          tick(runToken);
        })
        .catch(function (err) {
          if (inflight === ctl) inflight = null;
          if (disposed || myToken !== runToken) return;
          if (err && err.name === 'AbortError') return;   // 主动取消不是失败，不弹红条
          playing = false;
          runBtn.disabled = false;
          statusText.textContent = '运行失败';
          showError(err && err.message ? err.message : String(err));
        });
    }

    /* 只清 trace / 高亮 / 进度，不动 runToken 与错误提示 */
    function clearTrace() {
      stopTimer();
      playing = false;
      idx = 0;
      runBtn.disabled = false;
      currentItem = null;
      prevState = null;
      clear(traceList);
      traceList.appendChild(traceEmpty);
      traceCount.textContent = steps.length + ' 步';
      Object.keys(ruleRows).forEach(function (k) {
        ruleRows[k].classList.remove('is-active');
        ruleRows[k].classList.remove('is-done');
      });
      activeRow = null;
      prog.bar.style.width = '0%';
      clear(stateBox);
      stateBox.appendChild(h('span', { class: 'hint', text: '尚未运行' }));
      statusText.textContent = '就绪 · 共 ' + steps.length + ' 步';
    }

    function reset() {
      abortInflight();        // 真的取消在飞请求：慢引擎下不会给后端留下排队的一发
      runToken += 1;          // 让在途的真跑响应失效，重置后不会被旧结果重新点亮
      clearTrace();
      clearError();
      clearCalm();
    }

    reset();
    renderResults([], [], true);
    page.appendChild(layout);

    // ?autorun=1：进页面就真跑一次（用于自检 / 截图），每个标签页只跑一次。
    if (U.live && /[?&]autorun=1\b/.test(global.location.search)) {
      try {
        if (!global.sessionStorage.getItem('mx.autorun')) {
          global.sessionStorage.setItem('mx.autorun', '1');
          autorunTimer = setTimeout(function () { autorunTimer = null; start(); }, 80);
        }
      } catch (e) { /* 隐私模式下 sessionStorage 可能不可用 */ }
    }

    root.appendChild(page);

    return function cleanup() {
      disposed = true;        // 面板已卸载：迟到的响应一律丢弃
      runToken += 1;
      abortInflight();
      stopTimer();
      if (autorunTimer) { clearTimeout(autorunTimer); autorunTimer = null; }
      playing = false;
    };
  }

  MX.register('run', { title: '运行面板', render: render });
})(window);
