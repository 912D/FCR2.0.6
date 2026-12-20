/* doc.js —— 02 读文档（core 2.5.0 新增）
 *
 * 一段流水线：上传 PDF / DOCX / TXT / MD
 *   → 本地解析成文本（pypdf / zip+xml，不出本机）
 *   → 4B 逐块抽取六问 + 泄漏/基准/划分的候选值（每个候选带逐字引用与页号）
 *   → 你在表里确认/修改
 *   → 写入 cases（现有 /api/records）→ 现有 /api/run → 规则 verdict 与问题清单
 *
 * 红线：模型只抽字段（可留空），问题只由规则给；没有新的判定逻辑。
 */
(function (global) {
  'use strict';

  var MX = global.MX;
  if (!MX || !MX.util) return;
  var U = MX.util;
  var h = U.h;
  var clear = U.clear;
  var pageHead = U.pageHead;
  var card = U.card;
  var badge = U.badge;

  var FIELDS = [
    'goal_type', 'modality', 'metric', 'task_use', 'sample_unit',
    'n_eff', 'prior', 'leakage', 'benchmark_level', 'split_rule',
    'delivery', 'data_provenance'
  ];
  var LABEL = {
    goal_type: 'goal_type · 任务类型',
    modality: 'modality · 主模态',
    metric: 'metric · 指标与口径',
    task_use: 'task_use · 谁用、怎么用',
    sample_unit: 'sample_unit · 独立样本单位',
    n_eff: 'n_eff · 有效样本数',
    prior: 'prior · 结构先验',
    leakage: 'leakage · 泄漏情况',
    benchmark_level: 'benchmark_level · 基准层级',
    split_rule: 'split_rule · 划分规则',
    delivery: 'delivery · 交付物',
    data_provenance: 'data_provenance · 数据来源/标注'
  };

  function readBase64(file) {
    return new Promise(function (resolve, reject) {
      var reader = new FileReader();
      reader.onload = function () {
        var s = String(reader.result || '');
        var i = s.indexOf(',');
        resolve(i >= 0 ? s.slice(i + 1) : s);
      };
      reader.onerror = function () { reject(reader.error || new Error('读取文件失败')); };
      reader.readAsDataURL(file);
    });
  }

  function short(text, n) {
    text = String(text == null ? '' : text);
    return text.length > n ? text.slice(0, n) + '…' : text;
  }

  async function render(root) {
    var page = h('div', { class: 'page doc-page' });
    page.appendChild(pageHead(
      '读文档',
      '上传 PDF / Word → 本地解析 → 4B 预填字段候选（带逐字引用）→ 你确认 → 写入 cases → 现有规则判定',
      badge(U.live ? 'live · 2.5.0' : '需本地服务', U.live ? 'ok' : 'pri')));
    root.appendChild(page);

    if (!U.live) {
      page.appendChild(card('读文档', 'file:// 离线预览不能解析文档', U.empty(
        '需要本地服务', '读文档要用后端的解析与模型，请双击「启动 MixAI2.0.cmd」后从 http://127.0.0.1:8765/ 打开。')));
      return;
    }

    var state = { doc: null, extraction: null, busy: false, note: '', last: null };
    var noteEl = h('div', { class: 'doc-note' });
    var bodyHost = h('div', { class: 'doc-body' });
    page.appendChild(noteEl);
    page.appendChild(bodyHost);

    function setNote(text, kind) {
      noteEl.textContent = text || '';
      noteEl.className = 'doc-note' + (kind ? ' is-' + kind : '');
    }

    async function onUpload() {
      var file = fileInput.files && fileInput.files[0];
      if (!file) { setNote('先选一个 PDF / DOCX / TXT / MD 文件。', 'warn'); return; }
      if (file.size > 20 * 1024 * 1024) { setNote('文件超过 20 MB 上限。', 'err'); return; }
      state.busy = true; setNote('正在本地解析 ' + file.name + ' …');
      try {
        var b64 = await readBase64(file);
        var res = await U.post('api/docs/upload', { name: file.name, data_b64: b64 });
        if (!res || !res.ok) {
          setNote((res && (res.message || res.error)) || '解析失败', 'err');
          state.busy = false;
          return;
        }
        state.doc = res.doc;
        state.extraction = null;
        state.last = null;
        setNote('已解析：' + res.doc.name + '（' + res.doc.chars + ' 字，' + res.doc.pages.length + ' 页）');
      } catch (e) {
        setNote('上传失败：' + e.message, 'err');
      }
      state.busy = false;
      renderBody();
      refreshList();
    }

    async function onExtract() {
      if (!state.doc) return;
      state.busy = true;
      setNote('正在用当前默认提供者逐块抽取（最多 8 块；4B 可能要 1–3 分钟，请勿关页面）…', 'warn');
      renderBody();
      try {
        var res = await U.post('api/docs/extract', { id: state.doc.id });
        if (!res || !res.ok) {
          setNote((res && (res.message || res.error)) || '抽取失败', 'err');
        } else {
          state.extraction = res.extraction;
          state.doc.extraction = res.extraction;
          var meta = res.extraction.meta || {};
          setNote('抽取完成：' + meta.calls + ' 次调用，用了 ' + meta.elapsed_s + ' 秒；丢弃无逐字引用的候选 '
            + meta.dropped_unquoted + ' 条' + (meta.errors && meta.errors.length ? '；有 ' + meta.errors.length + ' 条提示' : ''));
        }
      } catch (e) {
        setNote('抽取失败：' + e.message, 'err');
      }
      state.busy = false;
      renderBody();
    }

    async function onWriteAndRun() {
      if (!state.doc) return;
      var inputs = bodyHost.querySelectorAll('[data-field]');
      var data = { title: short(state.doc.name, 120) };
      inputs.forEach(function (el) {
        var key = el.getAttribute('data-field');
        var v = String(el.value || '').trim();
        if (!v) return;
        if (key === 'n_eff') {
          var n = Number(v);
          if (isFinite(n) && n > 0) data[key] = Math.round(n);
        } else {
          data[key] = v;
        }
      });
      if (Object.keys(data).length < 2) { setNote('一个字段都没确认，先填/选至少一个再写入。', 'warn'); return; }
      state.busy = true; setNote('正在写入 cases 并运行现有规则…', 'warn');
      try {
        var saved = await U.post('api/records', { table: 'cases', data: data });
        if (!saved || !saved.ok) { setNote('写入失败：' + ((saved && (saved.message || saved.error)) || '?'), 'err'); state.busy = false; return; }
        var run = await U.post('api/run', { table: 'cases' });
        var rec = null;
        (run.records || []).forEach(function (r) { if (r.record_id === saved.id) rec = r; });
        state.last = rec || (run.records || [])[run.records.length - 1] || null;
        state.lastId = saved.id;
        setNote('已写入 cases 第 ' + saved.id + ' 条并运行规则。');
        U.invalidate('records');
        U.invalidate('steps');
      } catch (e) {
        setNote('写入/运行失败：' + e.message, 'err');
      }
      state.busy = false;
      renderBody();
    }

    function docSummary(doc) {
      var rows = [
        ['文件', doc.name + ' · ' + doc.kind + ' · ' + U.fmtBytes(doc.size || 0)],
        ['解析', doc.chars + ' 字 · ' + doc.pages.length + ' 页' + (doc.uploaded_at ? ' · ' + doc.uploaded_at : '')],
        ['sha256', short(doc.sha256 || '', 24)]
      ];
      return h('div', { class: 'doc-meta' }, rows.map(function (r) {
        return h('div', { class: 'doc-metarow' }, h('b', { text: r[0] + '：' }), r[1]);
      }));
    }

    function docPreview(doc) {
      var first = (doc.pages && doc.pages[0] && doc.pages[0].text) || '';
      return h('details', { class: 'doc-preview' },
        h('summary', { text: '预览文本（第 1 页，前 600 字）' }),
        h('pre', { class: 'doc-pre', text: short(first, 600) }));
    }

    function extractionTable(ext) {
      var fields = (ext && ext.fields) || {};
      var wrap = h('div', { class: 'table-wrap rounded doc-fields' });
      var table = h('table', { class: 'data-table data-records' });
      var thead = h('thead', {}, h('tr', {},
        h('th', { text: '字段（可改）' }),
        h('th', { text: '候选值（确认/修改）' }),
        h('th', { text: '原文引用 · 页' })));
      var tbody = h('tbody');
      FIELDS.forEach(function (name) {
        var list = fields[name] || [];
        var first = list[0] || null;
        var input = h('input', {
          class: 'input', 'data-field': name, value: first ? String(first.value) : '',
          placeholder: '（文档没抽到；留空 = 规则会说缺）'
        });
        var quoteEl = h('div', { class: 'doc-quote', text: first ? ('「' + first.quote + '」 · p.' + first.page) : '—（没找到带原文的候选）' });
        var picker = null;
        if (list.length > 1) {
          picker = h('select', { class: 'input doc-picker' }, list.map(function (c, i) {
            return h('option', { value: String(i) }, String(c.value) + ' — ' + short(c.quote, 28));
          }));
          picker.addEventListener('change', function () {
            var c = list[Number(picker.value)] || list[0];
            if (!c) return;
            input.value = String(c.value);
            quoteEl.textContent = '「' + c.quote + '」 · p.' + c.page;
          });
        }
        tbody.appendChild(h('tr', {},
          h('td', { class: 'doc-fieldname', text: LABEL[name] || name }),
          h('td', {}, input, picker),
          h('td', {}, quoteEl)));
      });
      table.appendChild(thead); table.appendChild(tbody);
      wrap.appendChild(table);
      return wrap;
    }

    function verdictView() {
      var rec = state.last;
      if (!rec) return null;
      var st = rec.state || {};
      var rows = [
        ['verdict', st.verdict || st.verdict_code || '（空）'],
        ['missing_inputs', st.missing_inputs || '（无）'],
        ['red_flags', st.red_flags || '（无）'],
        ['required_checks', st.required_checks || '（无）'],
        ['next_action', st.next_action || '（无）']
      ];
      var box = h('div', { class: 'doc-verdict' });
      box.appendChild(h('div', { class: 'doc-verdict-title' }, '规则判定（cases 第 ' + (state.lastId || '?') + ' 条）'));
      rows.forEach(function (r) {
        box.appendChild(h('div', { class: 'doc-vrow' },
          h('b', { text: r[0] + '：' }),
          h('span', { class: 'doc-vtext', text: String(r[1]) })));
      });
      box.appendChild(h('div', { class: 'hint', text: '这是规则给出的结果；模型只负责抽字段。要看每条规则怎么一步步改的，去「运行面板」展开这张 cases 的 steps。' }));
      return box;
    }

    function renderBody() {
      clear(bodyHost);
      var doc = state.doc;
      if (!doc) {
        bodyHost.appendChild(card('① 上传文档',
          'PDF / Word / TXT / MD · 全程本地解析，不出本机 · 上限 20 MB',
          h('div', { class: 'stack' },
            h('div', { class: 'doc-toolbar' }, fileInput, uploadBtn),
            h('div', { class: 'hint', text: '扫描版 PDF（没有文本层）不会读；旧版 .doc 请另存为 .docx。' }))));
      } else {
        bodyHost.appendChild(card('① 已解析的文档', '解析结果与摘要', h('div', { class: 'stack' },
          docSummary(doc), docPreview(doc),
          (doc.notes && doc.notes.length) ? h('div', { class: 'hint', text: doc.notes.join(' ') }) : null)));
        if (!state.extraction) {
          bodyHost.appendChild(card('② 让 4B 预填字段候选',
            '逐块读取、只抽文档里写了的字段；每个候选都必须带逐字引用与页号，抽不到就留空',
            h('div', { class: 'stack' },
              h('button', { class: 'btn btn-primary', type: 'button', text: state.busy ? '抽取中…' : '让模型预填字段', disabled: state.busy, on: { click: onExtract } }),
              h('div', { class: 'hint', text: '这一步不写库、不下结论；只生成候选，确认由你点。' }))));
        } else {
          var ext = state.extraction;
          var meta = ext.meta || {};
          bodyHost.appendChild(card('② 字段候选（可改）',
            '模型抽到的只是候选：每个都有「逐字引用 · 页」；没抽到的留空，规则会在 missing_inputs 里说缺什么',
            h('div', { class: 'stack' },
              h('div', { class: 'hint', text: '提供者 ' + (meta.provider || '?') + ' · 调用 ' + (meta.calls || 0) + ' 次 · '
                + (meta.elapsed_s || 0) + ' 秒' + (meta.more_chunks ? ' · 文档较长，只处理了前 8 块（还有 ' + meta.more_chunks + ' 块未处理）' : '')
                + ((meta.errors && meta.errors.length) ? ' · 提示：' + meta.errors.slice(0, 3).join(' ／ ') : '') }),
              extractionTable(ext),
              h('button', { class: 'btn btn-primary', type: 'button', text: state.busy ? '处理中…' : '写入 cases 并运行规则', disabled: state.busy, on: { click: onWriteAndRun } }))));
        }
        bodyHost.appendChild(card('换一份文档', '', h('div', { class: 'doc-toolbar' }, fileInput, uploadBtn)));
      }
      var v = verdictView();
      if (v) bodyHost.appendChild(card('③ 规则结果', 'verdict 与问题清单', v));
    }

    var fileInput = h('input', { class: 'doc-file', type: 'file', accept: '.pdf,.docx,.txt,.md' });
    var uploadBtn = h('button', { class: 'btn btn-primary', type: 'button', text: '上传并解析', on: { click: onUpload } });

    var listHost = h('div', { class: 'doc-list' });

    async function refreshList() {
      try {
        var res = await U.get('api/docs');
        clear(listHost);
        var docs = (res && res.docs) || [];
        if (!docs.length) { listHost.appendChild(h('div', { class: 'hint', text: '还没有上传过文档。' })); return; }
        docs.slice(0, 8).forEach(function (d) {
          var btn = h('button', { class: 'btn btn-sm', type: 'button', text: d.name + '（' + d.chars + ' 字）',
            title: d.id + ' · ' + (d.uploaded_at || '') });
          btn.addEventListener('click', async function () {
            var one = await U.get('api/docs/' + d.id);
            if (one && one.ok) {
              state.doc = one.doc; state.extraction = one.doc.extraction || null; state.last = null;
              setNote('已载入：' + one.doc.name); renderBody();
            }
          });
          listHost.appendChild(btn);
        });
      } catch (e) { /* 列表失败不影响上传 */ }
    }

    renderBody();
    page.appendChild(card('最近上传', '点一份可以回到它的解析与候选', listHost));
    refreshList();
  }

  if (typeof MX.register === 'function') MX.register('doc', { title: '读文档', render: render });
})(window);
