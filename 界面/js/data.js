/* data.js —— 03 数据面板
 * 表格展示 records（表 → 行 → 列），点表头三态排序、按列过滤；列与列类型来自 tables.schema。
 */
(function (global) {
  'use strict';

  var MX = global.MX;
  var U = MX.util;
  var h = U.h, clear = U.clear;
  var badge = U.badge, pageHead = U.pageHead, card = U.card;
  var seg = U.seg, empty = U.empty, notice = U.notice;

  /* 行结构是 [{id, table_id, data}]；容忍一层包装，免得后端返回 {records:[…]} 时整页空白。 */
  function pick(json, key) {
    if (Array.isArray(json)) return json;
    if (json && Array.isArray(json[key])) return json[key];
    return [];
  }

  // 只在声明类型内比较：类型不符的两个值不给先后（返回 0，稳定排序保留它们原本的相对顺序），
  // 这样 number 与 text 永远不会被塞进同一个比较里。
  function compareByType(type, va, vb) {
    if (type === 'number') {
      if (typeof va !== 'number' || typeof vb !== 'number') return 0;
      return va - vb;
    }
    if (type === 'bool') {
      if (typeof va !== 'boolean' || typeof vb !== 'boolean') return 0;
      return (va ? 1 : 0) - (vb ? 1 : 0);
    }
    return String(va).localeCompare(String(vb), 'zh-CN');
  }

  // 单元格的可见文本：过滤要按用户看到的字面来比，而不是按 JSON 原值
  function cellText(col, value) {
    if (value === null || value === undefined || value === '') return '';
    if (col.type === 'bool') return value ? '是' : '否';
    if (col.type === 'number') return U.fmtInt(value);
    return String(value);
  }

  function matches(col, value, q) {
    if (value === null || value === undefined || value === '') return false;
    var parts = [String(value), cellText(col, value)];
    // bool 两种写法都认：显示是/否，数据里是 true/false
    if (col.type === 'bool') parts.push(value ? 'true' : 'false');
    return parts.some(function (s) { return s.toLowerCase().indexOf(q) >= 0; });
  }

  async function render(root) {
    var tables = pick(await (U.live ? U.get('api/ui/tables') : U.load('tables')), 'tables');
    // 离线一次取全量，切表只是重新过滤；live 按表取，见 refresh()
    var offlineRows = U.live ? null : pick(await U.load('records'), 'records');

    var page = h('div', { class: 'page' });
    var count = h('span', { class: 'badge badge-mono' });
    function setCount(n) { count.textContent = n + ' 行 / ' + tables.length + ' 表'; }
    setCount(offlineRows ? offlineRows.length : 0);

    page.appendChild(pageHead(
      '数据面板',
      'records 表 · 数据对应 SQLite 的 records.data_json，列类型来自 tables.schema',
      count));

    if (!tables.length) {
      page.appendChild(card('records', '还没有可展示的数据表',
        empty('没有数据表', 'tables 为空：先运行一次写入或检查内容包的 schema.sql。')));
      root.appendChild(page);
      return;
    }

    var state = {
      tableId: tables[0].id,
      sortKey: null,
      dir: 1,
      q: '',
      rows: [],
      loading: false,
      error: ''
    };

    function currentTable() {
      for (var i = 0; i < tables.length; i++) if (tables[i].id === state.tableId) return tables[i];
      return tables[0];
    }

    function schemaOf(t) { return t.schema || []; }

    var search = h('input', {
      class: 'input',
      type: 'search',
      placeholder: '过滤本表列…（bool 可搜 是 / 否）',
      'aria-label': '过滤本表列',
      // 点浏览器自带的清除叉（search 事件）与手删（input）都要恢复全量
      on: { input: applyFilter, search: applyFilter }
    });

    var tabs = seg(tables.map(function (t) {
      return { id: t.id, label: t.id + ' · ' + t.name, title: '表 ' + t.id + '（' + t.name + '）' };
    }), state.tableId, switchTable);

    var thead = h('thead');
    var tbody = h('tbody');
    var table = h('table', { class: 'data-table data-records' }, thead, tbody);
    var bodyHost = h('div', { class: 'table-wrap rounded' }, table);
    var caption = h('span');
    var sortInfo = h('span');

    function applyFilter() {
      state.q = search.value.trim();
      drawBody();
    }

    function clearFilter() {
      search.value = '';
      state.q = '';
      drawBody();
      search.focus();
    }

    function toggleSort(key) {
      // 三态：升序 → 降序 → 取消（回到 records 的原始顺序）
      if (state.sortKey !== key) { state.sortKey = key; state.dir = 1; }
      else if (state.dir === 1) { state.dir = -1; }
      else { state.sortKey = null; state.dir = 1; }
      drawBody();
    }

    function switchTable(id) {
      // 切表必须清掉上一张表的过滤与排序，否则看到的是"被隐藏的行"
      state.tableId = id;
      state.sortKey = null;
      state.dir = 1;
      state.q = '';
      state.rows = [];
      search.value = '';
      refresh();
    }

    function refresh() {
      var id = state.tableId;
      if (!U.live) {
        state.rows = offlineRows.filter(function (r) { return r.table_id === id; });
        drawBody();
        return Promise.resolve();
      }
      state.loading = true;
      state.error = '';
      drawBody();
      return U.get('api/ui/records?table=' + encodeURIComponent(id))
        .then(function (json) { return pick(json, 'records'); })
        .then(function (rows) {
          if (state.tableId !== id || !page.isConnected) return;
          state.loading = false;
          state.rows = rows;
          setCount(rows.length);
          drawBody();
        }, function (err) {
          if (state.tableId !== id || !page.isConnected) return;
          state.loading = false;
          state.error = (err && err.message) ? err.message : String(err);
          drawBody();
        });
    }

    function rows() {
      var schema = schemaOf(currentTable());
      var list = state.rows;

      if (state.q) {
        var q = state.q.toLowerCase();
        // 只比表里真实显示出来的列：隐藏字段若命中，会出现"过滤到却看不见为什么"的行
        list = list.filter(function (r) {
          var data = r.data || {};
          return schema.some(function (col) { return matches(col, data[col.key], q); });
        });
      }

      if (state.sortKey) {
        var key = state.sortKey;
        var col = schema.filter(function (c) { return c.key === key; })[0] || { type: 'text' };
        list = list.slice().sort(function (a, b) {
          var va = (a.data || {})[key], vb = (b.data || {})[key];
          // null / 缺失永远排最后：不参与类型比较，也不随升降序翻转
          if (va == null && vb == null) return 0;
          if (va == null) return 1;
          if (vb == null) return -1;
          return compareByType(col.type, va, vb) * state.dir;
        });
      }
      return list;
    }

    /* 三种"没有值"在规则里语义不同，界面上也要分开：
       缺键 / null = 没落库（规则用 missing 或 eq null 判断）→ 未填
       ""          = 填了空串（规则用 eq "" 判断）        → 空 */
    function cell(col, value, has) {
      var sorted = state.sortKey === col.key ? ' data-col-sorted' : '';
      if (!has || value === null || value === undefined) {
        return h('td', { class: 'muted is-absent' + sorted, title: '这个字段没有值（缺键或 null）', text: '未填' });
      }
      if (value === '') {
        return h('td', { class: 'muted is-empty' + sorted, title: '这个字段是空字符串 ""，与「未填」不同', text: '空' });
      }
      if (col.type === 'number') return h('td', { class: 'num' + sorted, text: U.fmtInt(value) });
      if (col.type === 'bool') return h('td', { class: sorted, text: value ? '是' : '否' });
      return h('td', { class: sorted, text: String(value) });
    }

    function drawHead() {
      clear(thead);
      var tr = h('tr');
      schemaOf(currentTable()).forEach(function (col) {
        var sorted = state.sortKey === col.key;
        tr.appendChild(h('th', {
          class: 'sortable' + (sorted ? ' is-sorted data-col-sorted' : ''),
          title: col.key + ' · ' + col.type + ' · 点击切换：升序 → 降序 → 取消',
          'aria-sort': sorted ? (state.dir === 1 ? 'ascending' : 'descending') : 'none',
          tabindex: '0',
          on: {
            click: function () { toggleSort(col.key); },
            keydown: function (ev) {
              if (ev.key !== 'Enter' && ev.key !== ' ') return;
              ev.preventDefault();
              toggleSort(col.key);
            }
          }
        },
          col.label,
          h('span', { class: 'sort-mark', 'aria-hidden': 'true', text: sorted ? (state.dir === 1 ? '▲' : '▼') : '↕' })));
      });
      thead.appendChild(tr);
    }

    function emptyRow(t, span) {
      var td = h('td', { class: 'data-empty-cell', colspan: span });
      if (!state.rows.length) {
        td.appendChild(empty('这张表还没有记录',
          'records 里没有 table_id = ' + t.id + ' 的行；换一张表或先运行一次写入。'));
      } else {
        td.appendChild(empty('没有匹配「' + state.q + '」的行',
          '清空过滤词即可恢复全部 ' + state.rows.length + ' 行。',
          h('button', { class: 'btn btn-sm', type: 'button', text: '清空过滤', on: { click: clearFilter } })));
      }
      return td;
    }

    function drawBody() {
      var t = currentTable();
      var schema = schemaOf(t);
      var span = schema.length || 1;
      var list = state.loading ? [] : rows();

      drawHead();
      clear(tbody);

      if (state.loading) {
        tbody.appendChild(h('tr', {}, h('td', { class: 'data-empty-cell', colspan: span },
          h('div', { class: 'data-loading' }, '正在读取表 ', h('span', { class: 'mono', text: t.id }), ' …'))));
      } else if (state.error) {
        tbody.appendChild(h('tr', {}, h('td', { class: 'data-empty-cell', colspan: span },
          notice('err', [h('b', {}, '读取失败：'), '表 ' + t.id + ' · ' + state.error]))));
      } else if (!list.length) {
        tbody.appendChild(h('tr', {}, emptyRow(t, span)));
      } else {
        list.forEach(function (r) {
          var data = r.data || {};
          var tr = h('tr');
          schema.forEach(function (col) {
            tr.appendChild(cell(col, data[col.key],
              Object.prototype.hasOwnProperty.call(data, col.key)));
          });
          tbody.appendChild(tr);
        });
      }

      caption.textContent = state.loading
        ? '表 ' + t.id + '（' + t.name + '）· 读取中…'
        : '表 ' + t.id + '（' + t.name + '）· 共 ' + state.rows.length + ' 行' +
          (state.q ? ' · 过滤后 ' + list.length + ' 行' : '');

      // 文案要和表头的三态一致：升序的下一击是降序，只有降序的下一击才是取消
      var sortCol = state.sortKey && schema.filter(function (c) { return c.key === state.sortKey; })[0];
      sortInfo.textContent = state.sortKey
        ? '排序：' + (sortCol ? sortCol.label : state.sortKey) +
          (state.dir === 1 ? ' ↑ 升序 · 再点一次切到降序' : ' ↓ 降序 · 再点一次取消')
        : '排序：原始顺序 · 点表头开始升序';
    }

    page.appendChild(card(
      'records',
      '点表头：升序 → 降序 → 取消（回到原始顺序）；null 永远排在最后',
      h('div', { class: 'stack' },
        h('div', { class: 'data-toolbar' },
          tabs.el,
          h('div', { class: 'data-toolbar-right' },
            h('div', { class: 'search' }, search),
            badge(U.live ? '只读' : '只读 mock'))),
        bodyHost,
        h('div', { class: 'hint', text: '排序只在同列类型内比较：number 按数值、text 按中文区域、bool 按 false<true；不做隐式类型转换。' })),
      { foot: h('div', { class: 'split data-foot' }, caption, sortInfo) }));

    page.appendChild(notice(null, [
      h('b', {}, '与契约的关系：'),
      '每一行就是 records.data_json 的一个记录体，列与列类型来自 tables.schema；' +
      '值只有 number / bool / text / ndarray / table / graph / null。' +
      '表里的「未填」是缺键或 null（规则用 missing / eq null 判断），「空」是空字符串（规则用 eq "" 判断），' +
      '两者不能混：把 number 与 text 放进同一个比较会报 INVALID。'
    ]));

    root.appendChild(page);
    await refresh();
  }

  MX.register('data', { title: '数据面板', render: render });
})(window);
