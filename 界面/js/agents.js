/* agents.js —— 05 能力面板
 * 母体 + 子体（scope）+ g 曲线：权重共享，只换人格 / 解码 / 门控。
 */
(function (global) {
  'use strict';

  var MX = global.MX;
  var U = MX.util;
  var h = U.h;

  var TYPE_VARIANT = { prompt: 'pri', hybrid: 'warn', gate: 'mono' };
  var Y_TICKS = ['1.0', '0.75', '0.5', '0.25', '0'];

  function num(v) { return (typeof v === 'number' && isFinite(v)) ? v : null; }

  function pct(x, digits) {
    var n = Number(x);
    return ((isFinite(n) ? n : 0) * 100).toFixed(digits == null ? 0 : digits) + '%';
  }

  function shortErr(err) { return err && err.message ? err.message : String(err); }

  function confCell(thr) {
    if (thr == null) return h('span', { class: 'hint', text: '无门控' });
    return h('div', { class: 'agents-conf' },
      U.meter(thr).el,
      h('span', { class: 'mono num', text: thr.toFixed(2) }));
  }

  /* ---------- 模型提供者（2.1.0 的 DLC 接口） ----------
   * 一个服务同时只用一个提供者：内置母体（随包的 0.8B）或 dlc\ 下的某个升级包
   * （自带更大尺寸 Qwen 的 GGUF，或一个 OpenAI 兼容端点）。
   * 切换会停掉当前 llama-server 再起新的，所以按钮上要说清这一点。 */
  var PROVIDER_STATUS_VARIANT = {
    builtin_ready: 'ok', dlc_ready: 'ok', ready: 'ok',
    loading: 'warn', spawn: 'warn', weights: 'warn', slots: 'warn',
    error: 'err', failed: 'err', incompatible: 'warn'
  };

  function providerLiveCell(live) {
    if (!live || live === '—') return h('span', { class: 'hint', text: '—' });
    var v = PROVIDER_STATUS_VARIANT[live] || 'mono';
    return h('span', {}, U.badge(live, v));
  }

  async function renderProviders(host) {
    if (!U.live) {
      host.appendChild(U.card('模型提供者', 'DLC 接口只在服务打开时可用',
        U.empty('静态预览', '双击 启动.cmd 打开服务后，这里会列出内置母体与 dlc\\ 下的升级包。')));
      return;
    }

    async function load() {
      return Promise.all([U.get('api/providers'), U.get('api/dlc')]);
    }

    function pick(id, name) {
      var sure = window.confirm(
        '切换到「' + name + '」？\n\n' +
        '· 当前引擎会先停掉，再用这个提供者的模型重新加载（约 5–30 秒）\n' +
        '· 切换后规则引擎不受影响，只有「问一句」与规则里的 infer 会换模型\n' +
        '· 加载失败会自动回滚到原来的提供者');
      if (!sure) return;
      U.clear(host);
      var busy = U.notice(null, '正在切换提供者，等模型加载完成…');
      host.appendChild(busy);
      U.post('api/providers/activate', { provider: id }).then(function () {
        U.invalidate('agents');
        U.invalidate('handshake');
        return load();
      }).then(function (d) {
        paint(d[0], d[1]);
      }).catch(function (err) {
        U.clear(host);
        host.appendChild(U.notice('err', '切换失败：' + shortErr(err) + '（已尝试回滚到原提供者）'));
        var again = h('button', {
          type: 'button', class: 'btn btn-sm', text: '重新读取',
          on: { click: function () { U.clear(host); boot(); } }
        });
        host.appendChild(again);
      });
    }

    function paint(providers, dlc) {
      U.clear(host);
      var list = (providers && providers.providers) || [];
      var currentId = (providers && providers.current) || '';
      var entries = (dlc && (dlc.dlcs || dlc.providers)) || [];
      var dir = (dlc && dlc.dir) || 'dlc';

      var rows = h('tbody');
      if (!list.length) {
        rows.appendChild(h('tr', {}, h('td', { colspan: 6 },
          U.empty('没有可用的提供者（引擎可能被 --no-engine 关了）。'))));
      }
      list.forEach(function (p) {
        var cur = (p.id === currentId) || p.current;
        rows.appendChild(h('tr', {},
          h('td', {}, h('span', { class: 'mono', text: p.id || '—' })),
          h('td', {},
            h('span', { text: p.name || '—' }),
            p.builtin ? h('span', { class: 'hint', text: '（随包）' }) : null),
          h('td', {}, U.badge(p.kind || '—', 'mono')),
          h('td', {}, h('span', { class: 'mono', text: p.status || '—' }),
            providerLiveCell(p.live)),
          h('td', { class: 'mono provider-path', title: p.model || p.base_url || '',
            text: p.model ? p.model.split(/[\\/]/).pop() : (p.base_url || '—') }),
          h('td', {}, cur
            ? U.badge('当前', 'ok')
            : h('button', {
              type: 'button', class: 'btn btn-sm', text: '切换',
              on: { click: function () { pick(p.id, p.name || p.id); } }
            }))));
      });

      var providerCard = U.card('模型提供者',
        '一个服务同时只用一个：内置 0.8B，或 dlc\\ 下的升级包（更大的 Qwen / 兼容端点）',
        h('div', { class: 'table-wrap' }, h('table', { class: 'data-table' },
          h('thead', {}, h('tr', {}, ['id', '名称', '类型', '状态', '模型 / 端点', '操作'].map(function (t) {
            return h('th', { text: t });
          }))),
          rows)),
        { flush: true, headRight: U.badge('provider', 'mono') });

      var dlcRows = h('tbody');
      if (!entries.length) {
        dlcRows.appendChild(h('tr', {}, h('td', { colspan: 4 },
          U.empty('dlc\\ 下没有升级包。', '放一个 <id>\\dlc.json 进去，点「重新扫描」即可出现；清单格式见 dlc\\README.md。'))));
      }
      entries.forEach(function (e) {
        var ok = e.status === 'dlc_ready';
        dlcRows.appendChild(h('tr', {},
          h('td', {}, h('span', { class: 'mono', text: e.id || '—' })),
          h('td', { text: e.name || '—' }),
          h('td', {}, U.badge(e.status || '—', PROVIDER_STATUS_VARIANT[e.status] || 'mono')),
          h('td', {}, ok
            ? h('span', { class: 'hint', text: (e.capabilities || []).join(' / ') || '可直接切换' })
            : h('span', { class: 'hint', text: e.reason || '清单不完整' }))));
      });

      var rescan = h('button', {
        type: 'button', class: 'btn btn-sm', text: '重新扫描',
        on: {
          click: function () {
            U.clear(host);
            var waiting = U.notice(null, '正在重新扫描 dlc\\ …');
            host.appendChild(waiting);
            U.post('api/dlc/scan', {}).then(load).then(function (d) {
              paint(d[0], d[1]);
            }).catch(function (err) {
              U.clear(host);
              host.appendChild(U.notice('err', '扫描失败：' + shortErr(err)));
              boot();
            });
          }
        }
      });

      var dlcCard = U.card('DLC 升级包',
        '目录：' + dir + '（每个子目录一个 dlc.json；扫描只读清单，不读模型字节）',
        h('div', { class: 'table-wrap' }, h('table', { class: 'data-table' },
          h('thead', {}, h('tr', {}, ['id', '名称', '状态', '能力 / 原因'].map(function (t) {
            return h('th', { text: t });
          }))),
          dlcRows)),
        { flush: true, headRight: rescan });

      host.appendChild(h('div', { class: 'grid grid-2' }, providerCard, dlcCard));
      host.appendChild(U.notice(null, [
        h('b', {}, '为什么单列一个接口：'),
        ' 语言能力的上限由母体决定，0.8B 只适合把一句话粗分类。' +
        '以后换成 4B / 9B 时，不需要改规则、不需要改界面 —— 放一个 dlc.json 指到新模型，' +
        '在这里点「切换」即可；DLC 只是数据，不允许带代码。'
      ]));
    }

    function boot() {
      var waiting = U.notice(null, '正在读取提供者清单…');
      host.appendChild(waiting);
      load().then(function (d) {
        paint(d[0], d[1]);
      }).catch(function (err) {
        U.clear(host);
        host.appendChild(U.notice('err', '读取提供者失败：' + shortErr(err)));
      });
    }

    boot();
  }

  async function render(root) {
    var disposed = false;
    var refreshing = false;
    var refreshBtn = null;
    var refreshErr = null;

    function setBusy(busy) {
      refreshing = busy;
      if (!refreshBtn) return;
      refreshBtn.disabled = busy;
      refreshBtn.textContent = busy ? '刷新中…' : '刷新';
    }

    function onRefresh() {
      if (refreshing || disposed) return;   // in-flight：重复点击不并发堆积
      setBusy(true);
      if (refreshErr) { refreshErr.hidden = true; refreshErr.textContent = ''; }
      U.invalidate('agents');
      U.invalidate('handshake');
      Promise.all([U.load('agents'), U.load('handshake')]).then(function (d) {
        if (disposed) return;
        var fresh = buildPage(d[0], d[1]);
        U.clear(root);
        root.appendChild(fresh);
        setBusy(false);   // 新页面里的按钮已就绪，别让 refreshing 卡在 true
      }).catch(function (err) {
        if (disposed) return;
        setBusy(false);
        if (refreshErr) {
          refreshErr.textContent = '刷新失败：' + shortErr(err);
          refreshErr.hidden = false;
        }
      });
    }

    function buildPage(pack, hs) {
      var base = (pack && pack.base) || {};
      var agents = (pack && Array.isArray(pack.agents)) ? pack.agents : [];
      var curve = ((pack && pack.g_curve && Array.isArray(pack.g_curve.points)) ? pack.g_curve.points : [])
        .filter(function (p) { return p && isFinite(Number(p.g)); });
      var curveNote = (pack && pack.g_curve && pack.g_curve.note) || '';
      var engine = (hs && hs.engine) || {};
      var modelFile = (hs && hs.model && hs.model.file) || '—';
      var engineStatus = engine.status ? String(engine.status) : 'unknown';

      var page = h('div', { class: 'page' });

      refreshBtn = h('button', {
        type: 'button',
        class: 'btn btn-sm',
        title: '重新拉取 /api/ui/agents 与 /api/ui/handshake',
        text: '刷新',
        on: { click: onRefresh }
      });
      page.appendChild(U.pageHead(
        '能力面板',
        '母体 + 子体（scope）：权重共享，只换人格 / 解码 / 门控；g 曲线要等门控接入后由 trace 里的 g 与 spec_hash 生成',
        h('div', { class: 'inline' }, U.badge(agents.length + ' 个子体'), refreshBtn)
      ));

      refreshErr = U.notice('err', null);
      refreshErr.hidden = true;
      refreshErr.setAttribute('role', 'alert');
      page.appendChild(refreshErr);

      /* ---------- 顶部三卡 ---------- */
      var accSum = agents.reduce(function (s, a) {
        return s + (Number((((a.lineage || {}).eval || {}).acc)) || 0);
      }, 0);
      var gSum = agents.reduce(function (s, a) { return s + (Number(a.g) || 0); }, 0);
      var avgAcc = agents.length ? accSum / agents.length : 0;
      var avgG = agents.length ? gSum / agents.length : 0;
      var guarded = agents.filter(function (a) { return !!(a && a.guard); }).length;
      var firstThreshold = agents.map(function (a) {
        return a && a.guard ? a.guard.confidence_threshold : undefined;
      }).filter(function (v) { return num(v) != null; })[0];

      var baseCard = U.card('母体', '权重 + KV + 采样', U.kv([
        ['模型', h('span', { class: 'mono', text: base.model || '—' })],
        ['量化', h('span', { class: 'mono', text: base.quant || '—' })],
        ['上下文', h('span', {},
          h('span', { class: 'num', text: base.ctx == null ? '—' : String(base.ctx) }), ' tokens')],
        ['KV 类型', h('span', { class: 'mono', text: base.kv_type || '—' })],
        ['并发会话上限', h('span', {},
          h('span', { class: 'num', text: base.sessions_max == null ? '—' : String(base.sessions_max) }), ' 个')]
      ]), { headRight: U.badge('base', 'mono') });

      var overviewCard = U.card('子体总览', '一个包里每个 scope 都是独立子体，可单独评测', U.kv([
        ['子体数', h('span', { class: 'num', text: String(agents.length) })],
        ['平均 eval 准确率', h('span', { class: 'num', text: pct(avgAcc, 1) })],
        ['平均 g', h('span', { class: 'mono num', text: agents.length ? avgG.toFixed(3) : '—' })],
        ['有门控的子体', h('span', { class: 'num', text: guarded + ' / ' + agents.length })],
        ['默认置信度阈值', h('span', { class: 'mono num', text: num(firstThreshold) == null ? '—' : String(firstThreshold) })]
      ]), { headRight: U.badge('scope', 'mono') });

      /* handshake.engine.status 只有 ok / unavailable（老 mock 里还有 ready）。
         unavailable 不是故障：规则照常跑，只有 infer 降级成 skip。 */
      var engineOk = engineStatus === 'ready' || engineStatus === 'ok';
      var engineRows = [
        ['状态', h('span', { class: 'inline' },
          U.lamp(engineOk ? 'ok' : 'warn'),
          h('span', { class: 'mono', text: engineStatus }))],
        ['降级', engine.degraded || (engineOk ? '—' : 'infer 降级为 skip 并记入 trace，规则链不阻塞')],
        ['模型文件', h('span', { class: 'mono', text: modelFile })]
      ];
      if (!engineOk) engineRows.push(['按需下载', mixaiModelFetch()]);
      var engineCard = U.card('引擎', engineOk ? '引擎在线' : '规则可用 · AI 不可用', U.kv(engineRows),
        { headRight: U.badge('ENGINE: ' + engineStatus, engineOk ? 'ok' : 'warn') });

      /* ---------- g 曲线 ---------- */
      var chartCard;
      if (!curve.length) {
        chartCard = U.card('g 曲线', '门控尚未接入，这一格没有数据',
          U.empty('暂无 g 曲线数据' + (curveNote ? '：' + curveNote : ''),
            '接上 blended 族之后，这里显示每次评测的 g 值；不画假点，因为假曲线比空白更容易误导。'));
      } else {
        var bars = h('div', { class: 'gchart-bars' });
        curve.forEach(function (p, i) {
          bars.appendChild(h('div', {
            class: 'gchart-bar' + (i === curve.length - 1 ? ' is-last' : ''),
            style: { height: 'max(2px, ' + (Number(p.g) * 100).toFixed(2) + '%)' },
            title: 'step ' + p.step + ' · g ' + p.g
          }));
        });

        var first = curve[0];
        var last = curve[curve.length - 1];
        var meanG = curve.reduce(function (s, p) { return s + Number(p.g); }, 0) / curve.length;

        var plot = h('div', { class: 'gchart-plot' },
          bars,
          h('div', {
            class: 'gchart-mean',
            style: { bottom: (meanG * 100).toFixed(2) + '%' },
            title: '均值 ' + meanG.toFixed(3),
            'aria-hidden': 'true'
          }));

        chartCard = U.card('g 曲线', '每点 = 一次评测（mock）；g 越高表示门控越可信，低于置信度阈值的样本走 abstain',
          h('div', { class: 'stack' },
            h('div', { class: 'gchart' },
              h('div', { class: 'gchart-y' }, Y_TICKS.map(function (t) {
                return h('span', { text: t });
              })),
              h('div', {},
                plot,
                h('div', { class: 'gchart-x' }, [0, 1, 2, 3].map(function (i) {
                  var p = curve[Math.round(i * (curve.length - 1) / 3)];
                  return h('span', { text: 'step ' + p.step });
                })))),
            h('div', { class: 'glegend' },
              h('span', {}, '起点 ', h('b', { text: String(first.g) }), ' · step ' + first.step),
              h('span', {}, '最新 ', h('b', { text: String(last.g) }), ' · step ' + last.step),
              h('span', {}, '均值 ', h('b', { text: meanG.toFixed(3) })),
              h('span', {}, '点数 ', h('b', { text: String(curve.length) })),
              h('span', { class: 'hint', text: '纵轴 0 – 1' }))));
      }

      /* ---------- 子体表 ---------- */
      var thead = h('thead', {}, h('tr', {},
        ['子体 id', 'scope', '类型', '能力 kind', '置信度阈值', 'eval', 'g'].map(function (t) {
          return h('th', { text: t });
        })));

      var tbody = h('tbody');
      if (!agents.length) {
        tbody.appendChild(h('tr', {}, h('td', { colspan: 7 },
          U.empty('还没有子体：agents/*.json 里没有任何 scope。'))));
      }
      agents.forEach(function (a) {
        var guard = a.guard || {};
        var lineage = a.lineage || {};
        var ev = lineage.eval || {};
        var acc = num(ev.acc);
        var g = num(a.g);
        tbody.appendChild(h('tr', {},
          h('td', {}, h('span', { class: 'mono agents-id', text: a.id || '—' })),
          h('td', { class: 'mono', text: a.scope || '—' }),
          h('td', {}, U.badge(a.type || '—', TYPE_VARIANT[a.type] || 'mono')),
          h('td', { text: (a.capability && a.capability.kind) || '—' }),
          h('td', {}, confCell(num(guard.confidence_threshold))),
          h('td', { class: 'agents-eval' },
            h('div', { class: 'hint', text: 'created ' + (lineage.created || '—') }),
            h('div', { class: 'inline' },
              h('span', { class: 'num agents-acc', text: acc == null ? '—' : pct(acc, 1) }),
              h('span', { class: 'hint', text: (typeof ev.n === 'number' ? ev.n : '—') + ' 例' }))),
          h('td', {}, a.guard
            ? h('span', { class: 'mono num', text: g == null ? '—' : g.toFixed(2) })
            : h('span', { class: 'hint', text: '无门控' }))));
      });

      var tableCard = U.card('子体列表',
        'guard 三件套：max_delta 限制子体对母体输出的改动幅度，cooldown_steps 防止抖动，confidence_threshold 决定弃权',
        h('div', { class: 'table-wrap' }, h('table', { class: 'data-table agents-table' }, thead, tbody)),
        { flush: true, headRight: U.badge('agents/*.json', 'mono') });

      page.appendChild(h('div', { class: 'grid grid-3' }, baseCard, overviewCard, engineCard));
      page.appendChild(chartCard);
      page.appendChild(tableCard);

      /* ---------- 模型提供者 / DLC（2.1.0 新增） ---------- */
      var providerHost = h('div', { class: 'stack' });
      page.appendChild(providerHost);
      renderProviders(providerHost).catch(function (err) {
        U.clear(providerHost);
        providerHost.appendChild(U.notice('err', '模型提供者区加载失败：' + shortErr(err)));
      });

      page.appendChild(U.notice(null, [
        h('b', {}, '为什么阈值必须写进子体：'),
        ' 置信度阈值写在子体的 guard 里，不写在规则里 —— 改一条规则不会悄悄把某个子体放松。' +
        '置信度低于阈值的响应必须 abstain（→ skip，返回母体 / 规则兜底），而不是硬答。' +
        'eval.n 为 0 的子体不允许入库 —— 审核时只认 n>0 的准确率。'
      ]));
      return page;
    }

    var data = await Promise.all([U.load('agents'), U.load('handshake')]);
    var page = buildPage(data[0], data[1]);
    if (disposed) return function () { };
    root.appendChild(page);

    return function cleanup() { disposed = true; };
  }

  MX.register('agents', { title: '能力面板', render: render });
})(window);

/* 便携版不带模型：点一下同意后由后端拉取（支持断点续传），这里只做按钮与进度。
   本函数挂在 IIFE 外，因此只用原生 DOM，不依赖内部的 h/U。 */
function mixaiModelFetch() {
  var wrap = document.createElement('span');
  wrap.className = 'inline';
  var btn = document.createElement('button');
  btn.type = 'button';
  btn.className = 'btn btn-sm';
  btn.textContent = '下载模型（795 MB）';
  var tip = document.createElement('span');
  tip.className = 'hint mono';
  tip.textContent = '需联网 · 只下一次';
  var busy = false;

  function render(st) {
    if (!st) return;
    if (st.state === 'downloading' || st.state === 'verifying') {
      btn.disabled = true;
      btn.textContent = st.state === 'verifying' ? '校验中…' : '下载中 ' + (st.percent || 0).toFixed(1) + '%';
      tip.textContent = (st.message || '') + (st.source ? ' · ' + st.source : '');
      busy = true;
    } else if (st.present) {
      btn.disabled = true;
      btn.textContent = '模型已就位';
      tip.textContent = '刷新后引擎会在下一次推理时加载';
      busy = false;
    } else if (st.state === 'error') {
      btn.disabled = false;
      btn.textContent = '重试下载';
      tip.textContent = st.message || '下载失败';
      busy = false;
    } else if (st.state === 'canceled') {
      btn.disabled = false;
      btn.textContent = '继续下载';
      tip.textContent = st.message || '';
      busy = false;
    }
  }

  function poll() {
    fetch('api/models/status').then(function (r) { return r.json(); }).then(function (st) {
      render(st);
      if (st.state === 'downloading' || st.state === 'verifying') setTimeout(poll, 1500);
    }).catch(function () { busy = false; });
  }

  btn.addEventListener('click', function () {
    if (busy) return;
    var ok = window.confirm('下载 Qwen3.5-0.8B（Q8_0，795 MB）到本机 models 目录？\n\n· 只用于本机推理，不上传任何数据\n· 约 2–10 分钟，支持断点续传\n· 之后可离线使用「问一句」与三个子体');
    if (!ok) return;
    busy = true;
    btn.disabled = true;
    btn.textContent = '正在开始…';
    fetch('api/model/fetch', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' })
      .then(function () { poll(); })
      .catch(function () { busy = false; btn.disabled = false; btn.textContent = '重试下载'; });
  });

  wrap.appendChild(btn);
  wrap.appendChild(tip);
  poll();
  return wrap;
}
