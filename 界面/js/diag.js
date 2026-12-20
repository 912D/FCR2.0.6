/* diag.js —— 06 诊断面板
 * 这一页先回答一个问题：引擎在不在；不在时 pure 路径是否照常。
 * 版本校验 / 运行时 / 自检 / RPC / 错误码都只是佐证，静置在下面。
 */
(function (global) {
  'use strict';

  var MX = global.MX;
  var U = MX.util;
  var h = U.h;

  function shortErr(err) {
    return err && err.message ? err.message : String(err);
  }

  function mono(v) {
    return h('span', { class: 'mono', text: (v == null || v === '') ? '—' : U.fmtVal(v) });
  }

  /* handshake 的 error_codes 与 frame 在 live 下是对象、mock 下是字符串。
     统一展开成可读文本，绝不把对象直接塞进 text。 */
  function codeId(c) {
    if (c && typeof c === 'object') return c.code == null ? '' : String(c.code);
    return c == null ? '' : String(c);
  }

  function codeMeaning(c) {
    if (!c || typeof c !== 'object') return '';
    if (c.meaning != null) return String(c.meaning);
    if (c.message != null) return String(c.message);
    return '';
  }

  function frameText(fr) {
    if (fr == null || fr === '') return '—（后端未提供帧说明）';
    if (typeof fr === 'string') return fr;
    if (typeof fr !== 'object') return String(fr);
    if (Array.isArray(fr)) return fr.map(frameText).join('\n');
    var labels = { header: '头字段', encoding: '编码', content_type: 'Content-Type', transport: '传输' };
    var lines = [];
    Object.keys(fr).forEach(function (k) {
      if (labels[k] && fr[k] != null) lines.push(labels[k] + '：' + fr[k]);
    });
    if (fr.header === 'Content-Length') {
      lines.push('说明：先写 "Content-Length: N\\r\\n\\r\\n"，再写 N 字节 utf-8 JSON 体');
    }
    Object.keys(fr).forEach(function (k) {
      if (!labels[k] && fr[k] != null) lines.push(k + '：' + JSON.stringify(fr[k]));
    });
    return lines.join('\n');
  }

  function verCard(name, value, foot, ok) {
    return h('div', { class: 'ver-card' },
      h('div', { class: 'ver-name', text: name }),
      h('div', { class: 'ver-num', text: value == null ? '—' : String(value) }),
      h('div', { class: 'ver-foot' },
        h('span', { text: foot }),
        ok === null ? U.badge('未提供', '') : (ok ? U.badge('✓ 一致', 'ok') : U.badge('✗ 不一致', 'warn'))));
  }

  function emptyRow(span, text) {
    return h('tr', {}, h('td', { class: 'muted', colSpan: span, text: text }));
  }

  async function render(root) {
    var hs = (await U.load('handshake')) || {};
    var engine = hs.engine || {};

    var disposed = false;
    var timer = null;
    var checking = false;   // 自检 in-flight
    var retrying = false;   // 握手 in-flight

    var page = h('div', { class: 'page' });

    var checkedBadge = h('span', { class: 'badge badge-mono', text: 'checked ' + (engine.checked_at || '—') });
    page.appendChild(U.pageHead(
      '诊断面板',
      '握手结果与引擎健康状态；未连引擎时所有推断能力降级，但 pure 路径必须照常',
      checkedBadge));

    /* ---------- 引擎状态卡：这一页的主角 ---------- */

    var lamp = U.lamp('warn');
    var statusTitle = h('div', { class: 'status-title' });
    var statusDetail = h('div', { class: 'status-detail' });
    var statusMeta = h('div', { class: 'status-meta' });
    var degradedNote = h('div', { class: 'notice notice-warn' });
    var retryErr = h('div', { class: 'notice notice-err', hidden: true });
    var retryNote = h('div', { class: 'hint status-hint' });
    var retryBtn = h('button', { class: 'btn btn-sm', type: 'button', text: '重试握手' });
    var warmBtn = h('button', { class: 'btn btn-sm', type: 'button', text: '预热引擎' });

    var statusCard = h('section', { class: 'card glass-2 status-card is-warn' },
      h('div', { class: 'card-body status-body' },
        h('div', { class: 'status-grid' },
          lamp,
          h('div', { class: 'status-main' },
            statusTitle,
            statusDetail,
            statusMeta,
            h('div', { class: 'status-notes' }, degradedNote, retryErr)),
          h('div', { class: 'status-side' }, retryBtn, warmBtn, retryNote))));

    function applyStatus(eng) {
      eng = eng || {};
      var ok = eng.status === 'ready' || eng.status === 'ok';
      statusCard.classList.toggle('is-ok', ok);
      statusCard.classList.toggle('is-warn', !ok);
      lamp.className = 'lamp ' + (ok ? 'lamp-ok' : 'lamp-warn');
      statusTitle.textContent = 'ENGINE: ' + (eng.status ? String(eng.status).toUpperCase() : 'UNKNOWN');
      statusDetail.textContent = eng.detail || '—';
      statusMeta.textContent = 'code ' + U.fmtVal(eng.code) + ' · 重试 ' + U.fmtVal(eng.retries) +
        ' 次（' + (eng.backoff || '—') + '）';
      U.clear(degradedNote);
      U.append(degradedNote, [h('b', { text: '降级策略：' }), ' ' + (eng.degraded || '—')]);
      checkedBadge.textContent = 'checked ' + (eng.checked_at || '—');
    }
    applyStatus(engine);

    /* 预热引擎：引擎是懒加载的，不点「问一句」就一直停在"未启动"。
       这个按钮把 llama-server 显式拉起来，真的让引擎"就位"，而不是改文案骗人。 */
    warmBtn.disabled = !U.live;
    warmBtn.addEventListener('click', function () {
      if (!U.live) { return; }
      warmBtn.disabled = true;
      warmBtn.textContent = '预热中…';
      U.post('/api/providers/warmup', {}).then(function (res) {
        if (res && res.ok) {
          retryNote.textContent = '正在加载母体（进度见下方「母体加载」，ready 前问一句会排队等待）';
          // 立刻刷一次母体进度卡（tick 在下面才声明，点击时已存在）
          if (typeof tick === 'function') { tick(); }
        } else {
          retryNote.textContent = '预热失败：' + ((res && res.message) || '未知原因');
        }
      }).catch(function (err) {
        retryNote.textContent = '预热请求失败：' + (err && err.message ? err.message : err);
      }).then(function () {
        warmBtn.disabled = !U.live;
        warmBtn.textContent = '预热引擎';
      });
    });

    retryBtn.addEventListener('click', function () {
      if (retrying || disposed) return;   // in-flight：重复点击直接忽略
      if (!U.live) {
        retryNote.textContent = 'mock：不发起真实连接（真实实现走 handshake RPC，' +
          (engine.backoff || '—') + ' 退避后仍失败则置 UNAVAILABLE）。';
        return;
      }
      retrying = true;
      retryBtn.disabled = true;
      retryBtn.textContent = '握手中…';
      retryErr.hidden = true;
      retryErr.textContent = '';
      retryNote.textContent = '正在重新读取 /api/ui/handshake…';
      U.invalidate('handshake');
      /* 读面板同源数据（/api/ui/handshake）；/api/handshake 是给引擎探活的原生 RPC，形状不同 */
      U.load('handshake').then(function (fresh) {
        if (disposed) return;
        var freshEngine = (fresh && fresh.engine) || engine;
        applyStatus(freshEngine);
        retryNote.textContent = '握手完成 · ' + (freshEngine.status || 'unknown') +
          (freshEngine.degraded ? ' · ' + freshEngine.degraded : '');
      }).catch(function (err) {
        if (disposed) return;
        retryNote.textContent = '';
        retryErr.textContent = '握手失败：' + shortErr(err);
        retryErr.hidden = false;
      }).then(function () {
        if (disposed) return;
        retrying = false;
        retryBtn.disabled = false;
        retryBtn.textContent = '重试握手';
      });
    });

    /* ---------- 三个版本号 ---------- */

    var checks = hs.version_checks || [];
    function checkOk(name) {
      for (var i = 0; i < checks.length; i++) {
        if (checks[i] && checks[i].name === name) return !!checks[i].ok;
      }
      // 找不到不能当成"通过"：version_checks 里本来就没有 pack_version，
      // 以前这里 return true，于是 PACK 卡恒绿。
      return null;
    }

    var vers = h('div', { class: 'ver-grid' },
      verCard('PROTOCOL', hs.protocol_version, 'A↔B 帧协议；主版本必须相等', checkOk('protocol_version')),
      verCard('SCHEMA', hs.schema_version, 'pack 的 schema.sql 必须匹配', checkOk('schema_version')),
      verCard('PACK', hs.pack_version, (hs.pack_version || '—') + '；与 schema 匹配', checkOk('pack_version')));

    /* ---------- 版本校验 + 运行时 ---------- */

    var checksCard = U.card('版本校验', '规则来自契约：任一不一致都应拒绝装载，并回 VERSION_MISMATCH',
      h('div', { class: 'table-wrap' }, h('table', { class: 'data-table' },
        h('thead', {}, h('tr', {}, ['字段', '本地', '引擎', '规则', '结果'].map(function (t) {
          return h('th', { text: t });
        }))),
        h('tbody', {}, checks.length ? checks.map(function (c) {
          return h('tr', {},
            h('td', { class: 'mono', text: c.name }),
            h('td', { class: 'mono', text: c.local }),
            h('td', { class: 'mono', text: c.remote }),
            h('td', { text: c.rule }),
            h('td', {}, c.ok ? U.badge('✓ 一致', 'ok') : U.badge('✗ 不一致', 'warn')));
        }) : emptyRow(5, '后端未提供版本校验表')))),
      { flush: true, headRight: U.badge('handshake', 'mono') });

    var ops = hs.ops_lock || {};
    var model = hs.model || {};
    var sampling = model.sampling || {};
    var hasSampling = ['temperature', 'top_p', 'seed'].some(function (k) { return sampling[k] != null; });

    var runtimeCard = U.card('运行时', 'ops.lock 与模型文件摘要', U.kv([
      ['算子总数', h('span', {},
        h('b', { class: 'num', text: U.fmtVal(ops.count) }),
        '（pure ' + U.fmtVal(ops.pure) + ' / weighted ' + U.fmtVal(ops.weighted) + '）')],
      ['ops.lock 哈希', mono(ops.hash)],
      ['模型文件', mono(model.file)],
      ['sha256', mono(model.sha256)],
      ['量化', h('span', { class: 'mono', text: (model.quant || '—') + ' · ctx ' + U.fmtVal(model.ctx) +
        ' · kv ' + (model.kv_type || '—') })],
      ['采样', hasSampling
        ? h('span', { class: 'mono', text: 'T ' + U.fmtVal(sampling.temperature) +
          ' / top_p ' + U.fmtVal(sampling.top_p) + ' / seed ' + U.fmtVal(sampling.seed) })
        : '—（引擎未提供采样参数）'],
      ['llama.cpp', mono(model.llama_cpp)]
    ]), { headRight: U.badge('core ' + (hs.core_version || '—'), 'mono') });

    /* ---------- 自检（7 项）：只有真连后端时才可用 ---------- */

    var checkBody = h('div', { class: 'stack' },
      h('div', { class: 'hint', text: U.live
        ? '还没跑。点右上角「跑体检」——7 项，顺序固定。'
        : 'mock 模式不跑体检（要连 A 的本地服务）。' }));
    var checkBtn = h('button', { class: 'btn btn-sm', type: 'button', text: '跑体检' });
    checkBtn.disabled = !U.live;

    function setChecking(busy) {
      checking = busy;
      checkBtn.disabled = busy;
      checkBtn.textContent = busy ? '体检中…' : '跑体检';
    }

    function showCheckError(err) {
      U.clear(checkBody);
      checkBody.appendChild(U.notice('err', [
        h('b', { text: '体检失败：' }), shortErr(err),
        h('div', { class: 'hint', text: '这次没有结果，不算通过；可直接重试。' })]));
    }

    function renderCheck(res) {
      U.clear(checkBody);
      if (!res || res.error) {
        checkBody.appendChild(U.notice('err',
          '体检未完成：' + ((res && (res.message || res.error)) || '后端没有返回内容')));
        return;
      }
      var list = res.checks || [];
      checkBody.appendChild(h('div', { class: 'hint', text:
        (res.summary || '') + (res.ok ? ' · 全部通过' : ' · 有项目未通过') }));
      var rows = h('div', { class: 'diag-checks' });
      list.forEach(function (c) {
        var detail = c.code || c.detail || '';
        rows.appendChild(h('div', { class: 'diag-check-row' },
          h('span', { class: 'mono diag-check-no', text: String(c.n) }),
          c.ok ? U.badge('✓', 'ok') : U.badge('✗', 'warn'),
          h('span', { class: 'diag-check-name', text: c.name }),
          h('span', { class: 'mono diag-check-code', title: detail, text: detail })));
      });
      checkBody.appendChild(rows);
    }

    checkBtn.addEventListener('click', function () {
      if (!U.live || checking || disposed) return;
      setChecking(true);
      U.clear(checkBody);
      checkBody.appendChild(h('div', { class: 'hint', text: '正在跑 7 项检查…' }));
      U.get('/api/check').then(function (res) {
        if (disposed) return;
        renderCheck(res);
      }).catch(function (err) {
        if (disposed) return;
        showCheckError(err);
      }).then(function () {
        if (disposed) return;
        setChecking(false);
      });
    });

    var checkCard = U.card('自检', '与 MixAI.exe --check 同一套逻辑；1–6 项失败即退出码 1，第 7 项只警告',
      checkBody, { headRight: checkBtn });

    /* ---------- 母体加载：live 下每 3 秒取一次 models.status ---------- */

    var modelBody = h('div', { class: 'stack' },
      h('div', { class: 'hint', text: U.live ? '读取中…' : 'mock 模式无母体状态' }));
    var modelCard = U.card('母体加载', '冷启动可能 2–4 分钟；stage 从 spawn → weights → slots → ready',
      modelBody, { headRight: U.badge('models.status', 'mono') });

    function renderModel(st) {
      st = st || {};
      U.clear(modelBody);
      var pct = Math.max(0, Math.min(100, Number(st.percent) || 0));
      modelBody.appendChild(h('div', { class: 'diag-stage', text:
        'stage ' + (st.stage || '-') + ' · ' + Math.round(pct) + '%' +
        (st.message ? ' · ' + st.message : '') +
        (st.elapsed_s ? ' · ' + Math.round(st.elapsed_s) + ' s' : '') }));
      var bar = U.progress();
      bar.bar.style.width = pct + '%';
      bar.bar.classList.toggle('is-ok', !!st.ok);
      modelBody.appendChild(bar.el);
      if (st.ok === false && st.message) {
        modelBody.appendChild(U.notice('warn', st.message));
      }
    }

    if (U.live) {
      var tick = function () {
        if (disposed) return;
        U.get('/api/models/status').then(function (st) {
          if (disposed) return;
          renderModel(st);
        }).catch(function (err) {
          if (disposed) return;
          U.clear(modelBody);
          modelBody.appendChild(U.notice('err', '取不到 models.status：' + shortErr(err)));
        });
      };
      tick();
      timer = setInterval(tick, 3000);
    }

    /* ---------- 本机服务：/api/health + /api/shutdown ---------- */

    var svcBody = h('div', { class: 'stack' },
      h('div', { class: 'hint', text: U.live ? '读取中…' : 'mock 模式不连本机服务' }));
    var svcRefresh = h('button', { class: 'btn btn-sm', type: 'button', text: '刷新' });
    var svcStop = h('button', { class: 'btn btn-sm btn-danger', type: 'button', text: '关停服务' });
    var svcActions = h('div', { class: 'inline' }, svcRefresh, svcStop);
    var serviceCard = U.card('本机服务', '/api/health 的四个字段；关停后本页不再有数据',
      svcBody, { headRight: svcActions });

    function renderHealth(hh) {
      U.clear(svcBody);
      if (!hh) {
        svcBody.appendChild(U.notice('warn', '读不到 /api/health：服务可能已经关了。'));
        return;
      }
      svcBody.appendChild(U.kv([
        ['状态', hh.ok ? U.badge('在线', 'ok') : U.badge('异常', 'warn')],
        ['core 版本', mono(hh.version)],
        ['当前内容包', mono(hh.pack)],
        ['监听端口', h('span', { class: 'mono', text: hh.port == null ? '—' : ':' + hh.port })],
        ['引擎', hh.engine
          ? U.badge('已连接', 'ok')
          : U.badge('未连接 · 规则照常、AI 不可用', 'warn')]
      ]));
    }

    function readHealth() {
      if (!U.live || disposed) return;
      U.get('/api/health').then(function (hh) {
        if (disposed) return;
        renderHealth(hh);
      }).catch(function (err) {
        if (disposed) return;
        renderHealth(null);
        console.warn('[diag] 读 /api/health 失败：' + shortErr(err));
      });
    }

    svcRefresh.disabled = !U.live;
    svcStop.disabled = !U.live;
    svcRefresh.addEventListener('click', readHealth);
    svcStop.addEventListener('click', function () {
      if (!U.live || disposed) return;
      U.modal({
        title: '关停本机服务？',
        danger: true,
        body: h('div', { class: 'stack' },
          h('p', { text: '服务进程会退出，工作台从此读不到数据。规则与记录都在库里，不会丢。' }),
          h('p', { class: 'hint', text: '要恢复，回到启动它的窗口重新运行，或刷新本页等它自己起来。' })),
        actions: [
          { label: '取消' },
          {
            label: '关停服务', kind: 'danger',
            onClick: function (close) {
              close();
              U.post('/api/shutdown', {}).then(function (r) {
                if (disposed) return;
                U.clear(svcBody);
                svcBody.appendChild(U.notice('warn', [
                  h('b', { text: '已请求关停' }),
                  ' 服务正在退出（端口 ' + (r && r.port != null ? ':' + r.port : '—') + '）。刷新本页前不会有新数据。'
                ]));
                svcStop.disabled = true;
                svcRefresh.disabled = true;
              }).catch(function (err) {
                if (disposed) return;
                U.clear(svcBody);
                svcBody.appendChild(U.notice('err', '关停失败：' + shortErr(err)));
              });
            }
          }
        ]
      });
    });

    /* ---------- 母体文件：/api/bootstrap + progress + start ---------- */

    var bootBody = h('div', { class: 'stack' },
      h('div', { class: 'hint', text: U.live ? '读取中…' : 'mock 模式不查母体文件' }));
    var bootBtn = h('button', { class: 'btn btn-sm', type: 'button', text: '下载母体', disabled: !U.live });
    var bootCard = U.card('母体文件', '母体缺失时由 /api/bootstrap 给出计划，下载进度走 /api/bootstrap/progress',
      bootBody, { headRight: bootBtn });
    var bootTimer = null;
    var bootPlan = null;

    function renderBootPlan(plan) {
      bootPlan = plan;
      U.clear(bootBody);
      if (!plan || !plan.ok) {
        bootBody.appendChild(U.notice('warn',
          '拿不到下载计划：' + ((plan && (plan.message || plan.error)) || '后端没有返回内容')));
        bootBtn.disabled = true;
        return;
      }
      if (!plan.need_download) {
        bootBody.appendChild(U.notice('ok', [
          h('b', { text: '母体已就位' }),
          ' 不需要下载' + (plan.reason ? '（' + plan.reason + '）' : '') + '。'
        ]));
        bootBtn.disabled = true;
        return;
      }
      bootBody.appendChild(U.kv([
        ['缺多少', mono(U.fmtBytes(Number(plan.size) || 0))],
        ['sha256', mono(plan.sha256)],
        ['落点', mono(plan.dest)],
        ['来源', h('span', { class: 'mono', text: (plan.urls || []).join(' / ') || '—' })],
        ['原因', plan.reason || '—']
      ]));
      bootBody.appendChild(U.notice('warn',
        '下载会走外网，且体积不小；确认网络可用再点。'));
      bootBtn.disabled = false;
    }

    function renderBootProgress(p) {
      if (!p || !p.ok || !p.stage || p.stage === 'idle') return false;
      U.clear(bootBody);
      var total = Number(p.total) || 0;
      var done = Number(p.done) || 0;
      var pct = total > 0 ? Math.max(0, Math.min(100, done / total * 100)) : 0;
      bootBody.appendChild(h('div', { class: 'diag-stage', text:
        'stage ' + p.stage + ' · ' + Math.round(pct) + '%' +
        (total ? ' · ' + U.fmtBytes(done) + ' / ' + U.fmtBytes(total) : '') +
        (p.speed_bps ? ' · ' + U.fmtBytes(Number(p.speed_bps)) + '/s' : '') +
        (p.eta_s ? ' · 剩 ' + Math.round(Number(p.eta_s)) + ' s' : '') }));
      var bar = U.progress();
      bar.bar.style.width = pct.toFixed(1) + '%';
      bootBody.appendChild(bar.el);
      if (p.message) bootBody.appendChild(h('div', { class: 'hint', text: String(p.message) }));
      if (p.error) bootBody.appendChild(U.notice('err', String(p.error)));
      bootBtn.disabled = true;
      return true;
    }

    function pollBoot() {
      if (!U.live || disposed) return;
      U.get('/api/bootstrap/progress').then(function (p) {
        if (disposed) return;
        if (renderBootProgress(p)) {
          if (!bootTimer) bootTimer = setInterval(pollBoot, 2000);
          return;
        }
        if (bootTimer) { clearInterval(bootTimer); bootTimer = null; }
        readBootPlan();
      }).catch(function () { /* 进度读不到就先停，不刷屏 */ });
    }

    function readBootPlan() {
      if (!U.live || disposed) return;
      U.get('/api/bootstrap').then(function (plan) {
        if (disposed) return;
        renderBootPlan(plan);
      }).catch(function (err) {
        if (disposed) return;
        U.clear(bootBody);
        bootBody.appendChild(U.notice('err', '读不到 /api/bootstrap：' + shortErr(err)));
      });
    }

    bootBtn.addEventListener('click', function () {
      if (!U.live || disposed || !bootPlan || !bootPlan.need_download) return;
      U.modal({
        title: '下载母体模型？',
        body: h('div', { class: 'stack' },
          h('p', { text: '这会从外网下载 ' + U.fmtBytes(Number(bootPlan.size) || 0) + ' 到本机 models 目录。' }),
          h('p', { class: 'hint', text: '下载在后台线程跑，本页每 2 秒读一次进度。' })),
        actions: [
          { label: '取消' },
          {
            label: '开始下载', kind: 'primary',
            onClick: function (close) {
              close();
              bootBtn.disabled = true;
              U.post('/api/bootstrap/start', {}).then(function (r) {
                if (disposed) return;
                if (r && r.ok === false) {
                  U.clear(bootBody);
                  bootBody.appendChild(U.notice('err',
                    '没能开始下载：' + ((r && (r.message || r.error)) || '未知原因')));
                  return;
                }
                pollBoot();
              }).catch(function (err) {
                if (disposed) return;
                U.clear(bootBody);
                bootBody.appendChild(U.notice('err', '没能开始下载：' + shortErr(err)));
              });
            }
          }
        ]
      });
    });

    /* ---------- RPC 方法表 ---------- */

    var rpcMethods = hs.rpc_methods || [];
    var rpcCard = U.card('RPC 方法表', 'A（外壳）→ B（引擎）；B 未启动时 handshake 仍应返回可用性而不是抛错',
      h('div', { class: 'table-wrap' }, h('table', { class: 'data-table' },
        h('thead', {}, h('tr', {}, ['方法', '说明', '归属'].map(function (t) {
          return h('th', { text: t });
        }))),
        h('tbody', {}, rpcMethods.length ? rpcMethods.map(function (m) {
          return h('tr', {},
            h('td', { class: 'mono', text: m.method }),
            h('td', { text: m.desc }),
            h('td', {}, U.badge(m.owner, 'mono')));
        }) : emptyRow(3, '后端未提供方法表')))),
      { flush: true, headRight: U.badge(rpcMethods.length + ' 个', 'mono') });

    /* ---------- 错误码与帧格式 ---------- */

    var errorCodes = Array.isArray(hs.error_codes) ? hs.error_codes : [];
    var detailed = errorCodes.some(function (c) { return !!codeMeaning(c); });
    var codesBox = h('div', { class: 'codes' + (detailed ? ' is-detailed' : '') });
    if (!errorCodes.length) {
      codesBox.appendChild(h('div', { class: 'hint', text: '后端未提供错误码表' }));
    }
    errorCodes.forEach(function (c) {
      var id = codeId(c);
      var meaning = codeMeaning(c);
      if (!meaning) {
        codesBox.appendChild(h('span', { class: 'code-chip', title: id, text: id }));
        return;
      }
      codesBox.appendChild(h('span', { class: 'diag-code' },
        h('span', { class: 'code-chip', title: meaning, text: id }),
        h('span', { class: 'hint', text: meaning })));
    });

    var codesCard = U.card('错误码', '前端只展示分类，不暴露内部栈',
      h('div', { class: 'stack' },
        codesBox,
        h('div', { class: 'hint', text: '帧格式：' }),
        h('pre', { class: 'json sunken', text: frameText(hs.frame) })));

    /* ---------- 组装 ---------- */

    page.appendChild(statusCard);
    page.appendChild(vers);
    page.appendChild(h('div', { class: 'grid grid-2' }, checksCard, runtimeCard));
    page.appendChild(h('div', { class: 'grid grid-2' }, checkCard, modelCard));
    page.appendChild(h('div', { class: 'grid grid-2' }, serviceCard, bootCard));
    page.appendChild(rpcCard);
    /* mock 说明只在 mock 模式出现；live 模式每 3 秒有真实请求，不能再说「不发起网络请求」。
       live 下列表独占一行，避免右侧留下一个空栏。 */
    if (U.live) {
      page.appendChild(codesCard);
    } else {
      page.appendChild(h('div', { class: 'grid grid-2' }, codesCard,
        U.notice('warn', [
          h('b', { text: 'mock 说明：' }),
          ' 本页不发起任何网络 / 管道请求；ENGINE 灯固定为 unavailable，' +
          '用于验证「引擎缺席时界面不崩、pure 功能照常」的降级路径。真实接通后，' +
          '灯由 handshake.engine.status 驱动，琥珀 = 降级可用，红 = 不可用。'])));
    }
    root.appendChild(page);
    readHealth();
    readBootPlan();

    return function cleanup() {
      disposed = true;
      if (timer) { clearInterval(timer); timer = null; }
      if (bootTimer) { clearInterval(bootTimer); bootTimer = null; }
    };
  }

  MX.register('diag', { title: '诊断面板', render: render });
})(window);
