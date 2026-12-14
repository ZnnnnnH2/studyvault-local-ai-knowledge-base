// Notion-style database table view: view tabs, filter/sort/search tools, filter chips,
// table with hover "打开", row selection with a bulk bar, count footer and "加载更多".
import {h, clear, icon, tag, menu, selectMenu, popover, closePopover, checkbox, spinner, toastError, colorFor} from './ui.js';

export class DbView {
  constructor(o) {
    this.o = Object.assign({size: 30, selectable: false, filters: [], tabs: null, search: true, sortable: true}, o);
    this.tab = o.tab ?? o.tabs?.[0]?.key;
    this.filters = Object.assign({}, o.initialFilters || {});
    this.shownFilters = new Set(Object.keys(this.filters).filter(k => this.filters[k] !== undefined && this.filters[k] !== ''));
    this.q = '';
    this.sort = null;
    this.items = [];
    this.total = 0;
    this.page = 0;
    this.selected = new Set();
    this.extra = null;
    this.el = h('div', {class: 'dbview'});
    this.bar = h('div', {class: 'dbbar'});
    this.chips = h('div', {class: 'dbchips'});
    this.selbar = h('div', {class: 'selbar', hidden: true});
    this.tableWrap = h('div', {class: 'dbtable-wrap'});
    this.foot = h('div', {class: 'dbfoot'});
    this.el.append(this.bar, this.chips, this.selbar, this.tableWrap, this.foot);
    this.drawBar();
    this.drawChips();
  }

  // ----- toolbar -----
  drawBar() {
    clear(this.bar);
    this.tabsEl = h('div', {class: 'dbtabs'});
    this.toolsEl = h('div', {class: 'dbtools'});
    this.bar.append(this.tabsEl, this.toolsEl);
    this.drawTabs();
    this.drawTools();
  }

  drawTabs() {
    const o = this.o;
    const tabs = clear(this.tabsEl);
    for (const t of o.tabs || [{key: 'all', label: '表格', icon: 'table'}]) {
      tabs.append(h('button', {class: 'dbtab' + (t.key === this.tab || !o.tabs ? ' active' : ''), onclick: () => {
        if (t.key === this.tab) return;
        this.tab = t.key;
        this.selected.clear();
        this.drawTabs();
        this.load();
      }}, icon(t.icon || 'table'), h('span', null, t.label), t.count ? h('span', {class: 'dbtab-count'}, t.count) : null));
    }
  }

  drawTools() {
    const o = this.o;
    const tools = clear(this.toolsEl);
    if (o.filters.length) {
      const fbtn = h('button', {class: 'tool' + (this.activeFilterCount() ? ' on' : ''), title: '筛选', 'aria-label': '筛选'}, icon('filter'));
      fbtn.onclick = () => menu(fbtn, o.filters.map(f => ({label: f.label, icon: f.icon || 'select', onClick: () => this.addFilter(f.key)})), {width: 220});
      tools.append(fbtn);
    }
    if (o.sortable && o.columns.some(c => c.sort)) {
      const sbtn = h('button', {class: 'tool' + (this.sort ? ' on' : ''), title: '排序', 'aria-label': '排序'}, icon('sort'));
      sbtn.onclick = () => menu(sbtn, o.columns.filter(c => c.sort).map(c => ({label: c.title, icon: c.icon,
        checked: this.sort?.key === c.key, onClick: () => { this.sort = {key: c.key, dir: 'asc', get: c.sort}; this.drawTools(); this.drawChips(); this.drawTable(); }})), {width: 220});
      tools.append(sbtn);
    }
    if (o.search) {
      const inp = h('input', {class: 'tool-search', placeholder: '输入以搜索…', value: this.q});
      const sbtn = h('button', {class: 'tool' + (this.q ? ' on' : ''), title: '搜索', 'aria-label': '搜索'}, icon('search'));
      const wrap = h('div', {class: 'tool-search-wrap' + (this.q ? ' open' : '')}, sbtn, inp);
      sbtn.onclick = () => { wrap.classList.add('open'); inp.focus(); };
      let timer;
      inp.addEventListener('input', () => { clearTimeout(timer); timer = setTimeout(() => { this.q = inp.value.trim(); this.load(); }, 280); });
      inp.addEventListener('blur', () => { if (!inp.value) wrap.classList.remove('open'); });
      inp.addEventListener('keydown', e => { if (e.key === 'Escape') { inp.value = ''; this.q = ''; inp.blur(); this.load(); } });
      tools.append(wrap);
    }
    if (o.tools) tools.append(...[].concat(o.tools(this)).filter(Boolean));
    if (o.newButton) {
      const nb = o.newButton;
      tools.append(h('div', {class: 'newbtn'},
        h('button', {class: 'newbtn-main', onclick: e => nb.onClick(e.currentTarget, this)}, nb.label || '新建'),
        nb.menu ? h('button', {class: 'newbtn-more', 'aria-label': '更多', onclick: e => nb.menu(e.currentTarget, this)}, icon('chevron-down')) : null));
    }
  }

  setTabCounts(counts) {
    if (!this.o.tabs) return;
    for (const t of this.o.tabs) if (t.countKey) t.count = counts[t.countKey] ?? '';
    this.drawTabs();
  }

  activeFilterCount() { return Object.values(this.filters).filter(v => v !== undefined && v !== null && v !== '').length; }

  addFilter(key) {
    this.shownFilters.add(key);
    this.drawChips();
    const chip = this.chips.querySelector(`[data-key="${key}"]`);
    if (chip) chip.click();
  }

  // ----- filter chips -----
  drawChips() {
    clear(this.chips);
    const shown = this.o.filters.filter(f => this.shownFilters.has(f.key));
    if (this.sort) {
      const col = this.o.columns.find(c => c.key === this.sort.key);
      const chip = h('button', {class: 'chip on'}, icon(this.sort.dir === 'asc' ? 'sort' : 'sort'), h('span', null, `${col.title} ${this.sort.dir === 'asc' ? '升序' : '降序'}`), icon('chevron-down'));
      chip.onclick = () => menu(chip, [
        {label: '升序', checked: this.sort.dir === 'asc', onClick: () => { this.sort.dir = 'asc'; this.drawChips(); this.drawTable(); }},
        {label: '降序', checked: this.sort.dir === 'desc', onClick: () => { this.sort.dir = 'desc'; this.drawChips(); this.drawTable(); }},
        {divider: true},
        {label: '删除排序', icon: 'trash', onClick: () => { this.sort = null; this.drawTools(); this.drawChips(); this.drawTable(); }},
      ], {width: 200});
      this.chips.append(chip);
      if (shown.length) this.chips.append(h('span', {class: 'chip-sep'}));
    }
    for (const f of shown) {
      const v = this.filters[f.key];
      const has = v !== undefined && v !== null && v !== '';
      const chip = h('button', {class: 'chip' + (has ? ' on' : ''), dataset: {key: f.key}},
        icon(f.icon || 'select'),
        h('span', null, has ? `${f.label}：${f.valueLabel ? f.valueLabel(v) : (this.labelCache?.[f.key + ':' + v] ?? v)}` : f.label),
        icon('chevron-down'));
      chip.onclick = async () => {
        let options;
        try { options = await f.options(this.filters); } catch (e) { toastError(e); return; }
        this.labelCache = this.labelCache || {};
        for (const op of options) this.labelCache[f.key + ':' + op.value] = op.label;
        selectMenu(chip, {
          options: options.map(op => ({...op, tag: op.tag || (f.plain ? h('span', {class: 'menu-label'}, op.label) : tag(op.label, op.color || colorFor(op.label)))})),
          value: v,
          onPick: val => this.setFilter(f.key, val),
          onClear: () => { this.shownFilters.delete(f.key); this.setFilter(f.key, undefined); },
        });
        // Always allow removing the chip even with no value.
      };
      this.chips.append(chip);
    }
    this.chips.hidden = !this.chips.childElementCount;
  }

  setFilter(key, val) {
    if (val === undefined || val === null || val === '') delete this.filters[key];
    else this.filters[key] = val;
    for (const f of this.o.filters) if (f.dependsOn === key) delete this.filters[f.key];
    this.drawTools();
    this.drawChips();
    this.load();
  }

  // ----- data -----
  async load(append = false) {
    const page = append ? this.page + 1 : 1;
    const token = this.token = Symbol();
    if (!append) {
      this.tableWrap.classList.add('loading');
      if (!this.items.length) { clear(this.tableWrap); this.tableWrap.append(h('div', {class: 'db-loading'}, spinner())); }
    }
    let res;
    try {
      res = await this.o.fetch({tab: this.tab, filters: {...this.filters}, q: this.q, page, size: this.o.size});
    } catch (e) {
      if (token !== this.token) return;
      this.tableWrap.classList.remove('loading');
      clear(this.tableWrap);
      this.tableWrap.append(h('div', {class: 'db-error'}, icon('alert'), h('span', null, e.message)));
      clear(this.foot);
      return;
    }
    if (token !== this.token) return;
    this.tableWrap.classList.remove('loading');
    const items = Array.isArray(res) ? res : res.items || [];
    this.total = Array.isArray(res) ? items.length : res.total ?? items.length;
    this.extra = res;
    this.page = page;
    this.items = append ? this.items.concat(items) : items;
    if (!append) {
      const keys = new Set(this.items.map(this.o.rowKey));
      for (const k of [...this.selected]) if (!keys.has(k)) this.selected.delete(k);
    }
    this.o.onLoaded?.(res, this);
    this.drawTable();
  }

  reload() { return this.load(); }

  removeRows(keys) {
    const set = new Set(keys);
    const before = this.items.length;
    this.items = this.items.filter(r => !set.has(this.o.rowKey(r)));
    this.total -= before - this.items.length;
    for (const k of keys) this.selected.delete(k);
    this.drawTable();
  }

  updateRow(row) {
    const k = this.o.rowKey(row);
    const i = this.items.findIndex(r => this.o.rowKey(r) === k);
    if (i >= 0) { this.items[i] = row; this.drawTable(); }
  }

  sortedItems() {
    if (!this.sort) return this.items;
    const {get, dir} = this.sort;
    const val = r => { const v = get(r); return v === null || v === undefined ? '' : v; };
    return [...this.items].sort((a, b) => {
      const x = val(a), y = val(b);
      const c = typeof x === 'number' && typeof y === 'number' ? x - y : String(x).localeCompare(String(y), 'zh-CN');
      return dir === 'asc' ? c : -c;
    });
  }

  // ----- table -----
  drawTable() {
    const o = this.o;
    clear(this.tableWrap);
    const sel = o.selectable;
    this.tableWrap.classList.toggle('selectable', !!sel);
    const table = h('table', {class: 'dbtable' + (sel ? ' selectable' : '') + (this.selected.size ? ' has-sel' : '')});
    const colgroup = h('colgroup');
    if (sel) colgroup.append(h('col', {style: {width: '32px'}}));
    for (const c of o.columns) colgroup.append(h('col', {style: {width: (c.width || 160) + 'px'}}));
    table.style.width = o.columns.reduce((n, c) => n + (c.width || 160), sel ? 32 : 0) + 'px';
    table.append(colgroup);
    const head = h('tr');
    if (sel) {
      const all = this.items.length > 0 && this.items.every(r => this.selected.has(o.rowKey(r)));
      head.append(h('th', {class: 'sel'}, checkbox(all, on => {
        for (const r of this.items) on ? this.selected.add(o.rowKey(r)) : this.selected.delete(o.rowKey(r));
        this.drawTable();
      })));
    }
    for (const c of o.columns) head.append(h('th', {class: c.align === 'right' ? 'num' : ''}, h('div', {class: 'th'}, c.icon === '' ? null : icon(c.icon || 'text'), h('span', null, c.title))));
    table.append(h('thead', null, head));
    const body = h('tbody');
    const rows = this.sortedItems();
    for (const r of rows) {
      const k = o.rowKey(r);
      const tr = h('tr', {class: this.selected.has(k) ? 'selected' : '', dataset: {key: k}});
      if (sel) tr.append(h('td', {class: 'sel'}, checkbox(this.selected.has(k), on => {
        on ? this.selected.add(k) : this.selected.delete(k);
        tr.classList.toggle('selected', on);
        table.classList.toggle('has-sel', this.selected.size > 0);
        this.drawSelbar();
        const hc = head.querySelector('.cb');
        const all = this.items.every(x => this.selected.has(o.rowKey(x)));
        hc.classList.toggle('on', all);
      })));
      for (const c of o.columns) {
        const v = c.render ? c.render(r, this) : r[c.key];
        const td = h('td', {class: [c.primary && 'primary', c.align === 'right' && 'num', c.wrap && 'wrap'].filter(Boolean).join(' ')});
        const inner = h('div', {class: 'cell'});
        if (v === null || v === undefined || v === '') inner.append('');
        else inner.append(v instanceof Node ? v : String(v));
        td.append(inner);
        if (c.primary && o.onOpen) {
          td.append(h('button', {class: 'open-btn', onclick: e => { e.stopPropagation(); o.onOpen(r, this); }}, icon('peek'), h('span', null, '打开')));
        }
        tr.append(td);
      }
      if (o.onOpen) tr.addEventListener('click', e => {
        if (e.target.closest('button,a,input,textarea,.cb,.no-open')) return;
        o.onOpen(r, this);
      });
      body.append(tr);
    }
    table.append(body);
    if (!rows.length) {
      this.tableWrap.append(table, h('div', {class: 'db-empty'}, this.q || this.activeFilterCount() ? '无匹配结果' : (o.emptyText || '暂无数据')));
    } else {
      this.tableWrap.append(table);
    }
    clear(this.foot);
    if (this.items.length < this.total) {
      const more = h('button', {class: 'loadmore', onclick: () => { more.prepend(spinner()); this.load(true); }}, icon('chevron-down'), h('span', null, '加载更多'));
      this.foot.append(more);
    }
    if (rows.length) this.foot.append(h('div', {class: 'dbcount' + (sel ? ' with-sel' : '')}, h('span', {class: 'dbcount-label'}, '计数'), h('span', null, String(this.total))));
    this.drawSelbar();
  }

  drawSelbar() {
    const o = this.o;
    clear(this.selbar);
    if (!o.selectable || !this.selected.size) { this.selbar.hidden = true; return; }
    this.selbar.hidden = false;
    this.selbar.append(h('span', {class: 'selcount'}, `已选择 ${this.selected.size} 项`));
    for (const a of o.bulkActions || []) {
      const b = h('button', {class: 'selaction' + (a.danger ? ' danger' : '')}, a.icon ? icon(a.icon) : null, h('span', null, a.label));
      b.onclick = () => a.onClick([...this.selected], this.items.filter(r => this.selected.has(o.rowKey(r))), b, this);
      this.selbar.append(b);
    }
    this.selbar.append(h('button', {class: 'selaction', title: '取消选择', onclick: () => { this.selected.clear(); this.drawTable(); }}, icon('x')));
  }

  get selectedRows() { return this.items.filter(r => this.selected.has(this.o.rowKey(r))); }
}
