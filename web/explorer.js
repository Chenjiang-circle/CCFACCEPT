'use strict';
// Conference library: filters, table and the deadline / acceptance-rate map.

const ROW_STATUS = { published: '已公布', estimated: '含估算', missing: '信息缺失', predicted: '预测届次' };
const NO_ABSTRACT_TIP = '来源未列出摘要截止，按“没有独立摘要截止”处理，以全文截止判断衔接。\n如果该会议实际要求摘要，可在详情中手动补充日期。';
const SCOPES = [
  ['all', '全部', '所有符合筛选条件的投稿机会'],
  ['fit', '可衔接', '能插入当前方案，且最后能赶上 DDL（含按估算判断）'],
  ['soon', '30 天内', '摘要或全文将在 30 天内截止'],
  ['cand', '已选', '已加为候选，或已在本论文的某个方案中'],
];
const PAGE = 120;

const Explorer = {
  limit: PAGE,
  rows: [],
  points: [],

  defaults: () => ({
    scope: 'all', search: '', ranks: [], fields: [], statuses: [], reviews: [], dateKind: 'full', dateFrom: '', dateTo: '',
    notif: '', rateMin: '', rateMax: '', rateUnknown: true, past: false,
  }),
  save() { prefs.set('explorer', { filters: state.filters, sort: state.sort, view: state.view }); },

  init() {
    const saved = prefs.get('explorer', null) || {};
    state.filters = Object.assign(this.defaults(), saved.filters);
    if (saved.sort) state.sort = saved.sort;
    if (saved.view) state.view = saved.view;
    this.bind();
  },

  // ---------------------------------------------------------------- filtering
  notifVsDdl(it) {
    const ddl = ddlMs();
    if (it._t.notification == null || ddl == null) return 'unknown';
    return it._t.notification <= ddl ? 'yes' : 'no';
  },
  inScope(it, scope) {
    if (scope === 'cand') return Planner.isCandidate(it.id) || Planner.inAnyPlan(it.id);
    if (scope === 'fit') { const f = state.fit && state.fit[it.id]; return !!f && isGood(f.s); }
    if (scope === 'soon') {
      return [it._t.abstract, it._t.full].some((t) => t != null && t >= state.nowMs && t <= state.nowMs + 30 * DAY_MS);
    }
    return true;
  },
  passes(it, f) {
    if (f.scope !== 'cand' && !f.past && (it._closed || !it.active)) return false;
    if (f.search && !f.search.toLowerCase().split(/\s+/).filter(Boolean).every((w) => it._search.includes(w))) return false;
    if (f.ranks.length && !f.ranks.includes(it.ccf || '')) return false;
    if (f.fields.length && !f.fields.includes(it.sub)) return false;
    if (f.statuses.length && !f.statuses.includes(it._status)) return false;
    if (f.reviews.length && !f.reviews.includes(it.review.mode)) return false;
    if (f.dateFrom || f.dateTo) {
      const v = f.dateKind === 'abstract' ? it._t.abstractGate : it._t.full;
      const from = bjDayRange(f.dateFrom);
      const to = bjDayRange(f.dateTo);
      if (v == null || (from && v < from[0]) || (to && v > to[1])) return false;
    }
    if (f.notif && this.notifVsDdl(it) !== f.notif) return false;
    if (!it.rate) return f.rateUnknown;
    if (f.rateMin !== '' && it.rate.rate < Number(f.rateMin) / 100) return false;
    if (f.rateMax !== '' && it.rate.rate > Number(f.rateMax) / 100) return false;
    return true;
  },
  sortValue(it, key) {
    switch (key) {
      case 'title': return `${it.title.toLowerCase()} ${it.year} ${String(it.round).padStart(2, '0')}`;
      case 'ccf': return it.ccf;
      case 'rate': return it.rate ? it.rate.rate : null;
      case 'abstract': return it._t.abstractGate;
      case 'fit': { const f = state.fit && state.fit[it.id]; return f ? FIT_ORDER[f.s] : null; }
      default: return it._t[key];
    }
  },
  sorted(list) {
    const { key, dir } = state.sort;
    return list.map((it) => [this.sortValue(it, key), it]).sort(([va, a], [vb, b]) => {
      if (va != null && vb != null && va !== vb) return va < vb ? -dir : dir;
      if ((va == null) !== (vb == null)) return va == null ? 1 : -1; // unknown values always last
      return (a._t.full || Infinity) - (b._t.full || Infinity) || a.title.localeCompare(b.title);
    }).map((x) => x[1]);
  },

  // ---------------------------------------------------------------- rendering
  render(keepLimit) {
    if (!state.filters || !window.Planner || !Planner.ready()) return;
    if (!keepLimit) this.limit = PAGE;
    const f = state.filters;
    const base = state.items.filter((it) => this.passes(it, f));
    this.rows = this.sorted(base.filter((it) => this.inScope(it, f.scope)));
    this.renderFilters();
    const map = state.view === 'map';
    $('tableWrap').hidden = map;
    $('mapWrap').hidden = !map;
    const waiting = f.scope === 'fit' && !state.fit;
    $('resultCount').textContent = waiting ? '正在判断衔接…' : `${this.rows.length} 个投稿机会`;
    const cands = this.rows.filter((it) => Planner.isCandidate(it.id)).length;
    $('btnCheckAll').hidden = cands === this.rows.length;
    $('btnUncheckAll').hidden = !cands;
    if (map) this.renderMap(); else this.renderTable(waiting);
  },

  renderFilters() {
    const f = state.filters;
    const chip = (v, label, on, tip) => `<button type="button" class="chip" data-value="${esc(v)}" aria-pressed="${on}"${tip ? ` data-tip="${esc(tip)}"` : ''}>${label}</button>`;
    $('fScope').innerHTML = SCOPES.map(([v, l, tip]) =>
      `<button type="button" data-value="${v}" aria-pressed="${f.scope === v}" data-tip="${esc(tip)}">${l}</button>`).join('');
    $('fRank').innerHTML = ['A', 'B', 'C', ''].map((r) =>
      chip(r, `<i class="sw rk-${r || 'N'}"></i>${r || '未列入'}`, f.ranks.includes(r))).join('');
    $('fField').innerHTML = state.fields.map((x) => chip(x.sub, esc(FIELD_SHORT[x.sub] || x.sub), f.fields.includes(x.sub), x.name)).join('');
    $('fStatus').innerHTML = Object.keys(ROW_STATUS).map((k) => chip(k, ROW_STATUS[k], f.statuses.includes(k))).join('');
    $('fReview').innerHTML = Object.keys(REVIEW_MODE).map((k) => chip(k, REVIEW_MODE[k].label, f.reviews.includes(k), REVIEW_MODE[k].tip)).join('');
    const vals = { fSearch: 'search', fDateKind: 'dateKind', fDateFrom: 'dateFrom', fDateTo: 'dateTo', fNotif: 'notif', fRateMin: 'rateMin', fRateMax: 'rateMax' };
    for (const id of Object.keys(vals)) if (document.activeElement !== $(id)) $(id).value = f[vals[id]];
    $('fRateUnknown').checked = f.rateUnknown;
    $('fPast').checked = f.past;
    $('fieldCount').textContent = f.fields.length ? `：${f.fields.map((x) => FIELD_SHORT[x] || x).slice(0, 2).join('、')}${f.fields.length > 2 ? ` 等 ${f.fields.length} 个` : ''}` : '';
    const more = f.statuses.length + f.reviews.length + !!(f.dateFrom || f.dateTo) + !!f.notif + !!(f.rateMin !== '' || f.rateMax !== '' || !f.rateUnknown) + !!f.past;
    $('moreCount').textContent = more ? `（${more}）` : '';
    $('btnReset').hidden = !(more || f.search || f.ranks.length || f.fields.length || f.scope !== 'all');
    document.querySelectorAll('#viewSeg button').forEach((b) => b.setAttribute('aria-pressed', String(b.dataset.view === state.view)));
  },

  dateCell(it, kind) {
    const d = it.dates[kind];
    const ms = it._t[kind];
    if (ms == null) {
      if (d.r === 'tbd') return '<td class="date"><span class="muted">待定</span></td>';
      if (kind === 'abstract' && d.s === 'none') return `<td class="date"><span class="muted" data-tip="${esc(NO_ABSTRACT_TIP)}">无</span></td>`;
      return '<td class="date"><span class="muted">未知</span></td>';
    }
    const p = bjParts(ms);
    const tags = (isEst(d) ? '<span class="tag tag-est" data-tip="估算日期，依据见详情">估</span>' : '')
      + (d.m ? '<span class="tag tag-manual" data-tip="手动修订">改</span>' : '');
    let hint = '';
    if (kind === 'notification') hint = this.notifVsDdl(it) === 'no' ? '<span class="late">晚于 DDL</span>' : '';
    else if (ms < state.nowMs) hint = kind === 'abstract' && it._abstractPassed ? '<span class="late">已过，需已注册</span>' : '已截止';
    else hint = `<span class="${daysUntil(ms) <= 14 ? 'late' : ''}">${countdown(ms)}</span>`;
    return `<td class="date"><span data-tip="北京时间 ${esc(fmtBj(ms, d.p !== 'date'))}">${p.date}</span>${tags}<span class="hint">${hint}</span></td>`;
  },

  renderTable(waiting) {
    const rows = this.rows.slice(0, this.limit);
    $('gridBody').innerHTML = rows.map((it) => {
      const round = it.round_label ? it.round_label : (it.round > 0 ? `第 ${it.round + 1} 轮` : '');
      const inPlan = Planner.inCurrentPlan(it.id);
      const fit = state.fit && state.fit[it.id];
      const past = it._closed || !it.active;
      const fitCell = inPlan ? `<span class="fit-tag"><b>第 ${inPlan} 站</b></span>`
        : fit ? `<span${fit.m ? ` data-tip="${esc(fit.m)}"` : ''}>${fitTag(fit.s)}</span>`
          : `<span class="muted">${past ? '已截稿' : '…'}</span>`;
      const rate = it.rate ? `${(it.rate.rate * 100).toFixed(1)}%<span class="meter"><i style="width:${Math.min(100, it.rate.rate * 200).toFixed(0)}%"></i></span>` : '<span class="muted">未知</span>';
      const rateTip = it.rate ? `${it.rate.year} 年 · ${it.rate.source === 'ccfddl' ? 'CCFDDL' : 'OpenAccept'}${it.rate.track && it.rate.source !== 'ccfddl' ? ' · ' + it.rate.track : ''}\n横条满格为 50%` : '';
      return `<tr data-id="${esc(it.id)}" tabindex="0" class="${past ? 'past' : ''}${it.id === state.selectedId ? ' selected' : ''}">
        <td class="c-cand"><input type="checkbox" class="cand" data-id="${esc(it.id)}" aria-label="把 ${esc(oppName(it.id))} 加为候选"${Planner.isCandidate(it.id) ? ' checked' : ''}></td>
        <td class="c-conf"><div class="conf-title">${esc(it.title)} ${esc(it.year)}${it.predicted ? '<span class="tag tag-est" data-tip="来源尚未列出，按上一届日期推算">预测</span>' : ''}${it.active ? '' : '<span class="tag">来源已移除</span>'}${round ? `<span class="round" data-tip="${esc(round)}">${esc(shortRound(round, 30))}</span>` : ''}</div>
          <div class="conf-sub">${esc(it.full_name)}</div></td>
        <td>${rankBadge(it)}</td>
        <td class="nowrap">${esc(FIELD_SHORT[it.sub] || it.sub)}</td>
        ${this.dateCell(it, 'abstract')}${this.dateCell(it, 'full')}${this.dateCell(it, 'notification')}
        <td class="rate"${rateTip ? ` data-tip="${esc(rateTip)}"` : ''}>${rate}</td>
        <td class="nowrap"><span class="${it.review.mode === 'unknown' ? 'muted' : ''}" data-tip="${esc(REVIEW_MODE[it.review.mode].tip)}">${REVIEW_MODE[it.review.mode].short}</span>${it.review.blind ? `<span class="hint">${it.review.blind === 'mixed' ? '匿名方式不一' : BLIND[it.review.blind]}</span>` : ''}</td>
        <td class="nowrap">${fitCell}</td>
        <td class="c-act">${inPlan || past ? '' : `<button type="button" class="btn btn-sm btn-quiet" data-add="${esc(it.id)}">加入方案</button>`}</td>
      </tr>`;
    }).join('');
    const empty = $('emptyState');
    empty.hidden = this.rows.length > 0;
    if (!this.rows.length) {
      const f = state.filters;
      empty.textContent = waiting ? '正在判断哪些会议能接上当前方案…'
        : !state.items.length ? '会议库为空，点击右上角“更新数据”开始采集。'
          : f.scope === 'cand' ? '还没有候选。勾选任意会议，它就会出现在时间轴上。'
            : f.scope === 'fit' ? '没有能接上当前方案的会议。可以放宽等级、领域，或把衔接方式切到“按全文截止”。'
              : '没有符合条件的会议，试试清除筛选。';
    }
    document.querySelectorAll('#grid th[data-sort]').forEach((th) => {
      const on = th.dataset.sort === state.sort.key;
      th.setAttribute('aria-sort', on ? (state.sort.dir > 0 ? 'ascending' : 'descending') : 'none');
      th.tabIndex = 0;
    });
  },

  // x: full-paper deadline, y: latest acceptance rate, color: CCF rank.
  renderMap() {
    const wrap = $('mapWrap');
    const W = wrap.clientWidth;
    const H = Math.max(wrap.clientHeight, 260);
    const M = { l: 48, r: 20, t: 26, b: 28 };
    const dated = this.rows.filter((it) => it._t.full != null);
    const undated = this.rows.length - dated.length;
    if (!dated.length) { wrap.innerHTML = '<div class="empty">当前筛选下没有带截止日期的会议。</div>'; this.points = []; return; }
    const ddl = ddlMs();
    let x0 = Infinity; let x1 = -Infinity; let maxR = 0;
    for (const it of dated) {
      x0 = Math.min(x0, it._t.full); x1 = Math.max(x1, it._t.full);
      if (it.rate) maxR = Math.max(maxR, it.rate.rate);
    }
    const pad = Math.max((x1 - x0) * 0.02, 5 * DAY_MS, (100 * DAY_MS - (x1 - x0)) / 2);
    x0 -= pad; x1 += pad;
    const top = Math.min(1, Math.max(0.2, Math.ceil(maxR * 10 + 0.01) / 10));
    const unkY = H - M.b - 10;           // lane for unknown rates
    const y0 = unkY - 26;
    const x = (t) => M.l + ((t - x0) / (x1 - x0)) * (W - M.l - M.r);
    const y = (r) => y0 - (r / top) * (y0 - M.t);
    let svg = '';
    const yStep = top <= 0.4 ? 0.1 : 0.2;
    for (let r = 0; r <= top + 1e-9; r += yStep) {
      svg += `<line class="gl" x1="${M.l}" x2="${W - M.r}" y1="${y(r)}" y2="${y(r)}"/><text class="ax" x="${M.l - 8}" y="${y(r) + 4}" text-anchor="end">${Math.round(r * 100)}%</text>`;
    }
    svg += `<text class="ax" x="${M.l - 8}" y="${unkY + 4}" text-anchor="end">未知</text><text class="ax" x="${M.l}" y="14">历史录用率（最近一年）× 全文截止日期</text>`;
    const months = (x1 - x0) / DAY_MS / 30;
    const step = [1, 2, 3, 6, 12].find((s) => (W - M.l - M.r) / (months / s) >= 52) || 12;
    const p0 = bjParts(x0);
    for (let m = Math.ceil((p0.month + 1) / step) * step, i = 0; i < 80; i++, m += step) {
      const t = Date.UTC(p0.year, m, 1) - BJ_OFFSET_MS;
      if (t > x1) break;
      const p = bjParts(t);
      svg += `<line class="gl" x1="${x(t)}" x2="${x(t)}" y1="${M.t}" y2="${H - M.b}"/><text class="ax" x="${x(t)}" y="${H - 10}" text-anchor="middle">${p.month === 0 ? p.year + '年' : p.month + 1 + '月'}</text>`;
    }
    if (ddl > x0 && ddl < x1) {
      svg += `<line class="ref" x1="${x(ddl)}" x2="${x(ddl)}" y1="${M.t - 6}" y2="${H - M.b}"/><text class="ax strong" x="${x(ddl) + 5}" y="${M.t + 2}">录用 DDL ${fmtBj(ddl).slice(5)}</text>`;
    }
    this.points = dated.map((it) => ({
      it, x: x(it._t.full), y: it.rate ? y(it.rate.rate) : unkY,
      mine: Planner.isCandidate(it.id) || !!Planner.inCurrentPlan(it.id),
    })).sort((a, b) => a.mine - b.mine);
    svg += this.points.map((p) => `<circle class="pt ${rankCls(p.it)}${p.mine ? ' mine' : ''}" cx="${p.x.toFixed(1)}" cy="${p.y.toFixed(1)}" r="${p.mine ? 6 : 4.5}"/>`).join('');
    // Direct labels: the user's own picks first, then others while there is free space.
    const placed = [];
    const few = this.points.length <= 60;
    for (const p of this.points.slice().reverse()) {
      if (!p.mine && !few) break;
      const w = (p.it.title.length + 3) * 6.6;
      const box = { l: p.x + 8, r: p.x + 8 + w, t: p.y - 7, b: p.y + 7 };
      if (box.r > W - 4 || placed.some((q) => box.l < q.r && box.r > q.l && box.t < q.b && box.b > q.t)
        || this.points.some((q) => q !== p && q.x > box.l - 4 && q.x < box.r && q.y > box.t - 4 && q.y < box.b + 4)) continue;
      placed.push(box);
      svg += `<text class="pl" x="${box.l + 1}" y="${p.y + 4}">${esc(p.it.title)} ’${String(p.it.year).slice(2)}</text>`;
    }
    wrap.innerHTML = `<svg width="${W}" height="${H}" role="img" aria-label="全文截止日期与录用率分布，共 ${dated.length} 个投稿机会；相同数据见表格视图">${svg}<circle class="halo" id="mapHalo" r="9" visibility="hidden"/></svg>
      ${undated ? `<div class="map-note">${undated} 个截止日期待定，未画出</div>` : ''}`;
  },
  nearest(e) {
    const r = $('mapWrap').getBoundingClientRect();
    const px = e.clientX - r.left;
    const py = e.clientY - r.top + $('mapWrap').scrollTop;
    let best = null;
    let bd = 20 * 20;
    for (const p of this.points) {
      const d = (p.x - px) ** 2 + (p.y - py) ** 2;
      if (d <= bd) { bd = d; best = p; }
    }
    return best;
  },

  setFilters(changes) {
    Object.assign(state.filters, changes);
    this.save();
    $('tableWrap').scrollTop = 0;
    this.render();
  },

  // ---------------------------------------------------------------- events
  bind() {
    const f = () => state.filters;
    const toggle = (id, key) => $(id).addEventListener('click', (e) => {
      const b = e.target.closest('.chip');
      if (!b) return;
      const v = b.dataset.value;
      this.setFilters({ [key]: f()[key].includes(v) ? f()[key].filter((x) => x !== v) : f()[key].concat(v) });
    });
    toggle('fRank', 'ranks'); toggle('fField', 'fields'); toggle('fStatus', 'statuses'); toggle('fReview', 'reviews');
    $('fScope').addEventListener('click', (e) => { const b = e.target.closest('button'); if (b) this.setFilters({ scope: b.dataset.value }); });
    const input = (id, ev, key, get) => $(id).addEventListener(ev, () => this.setFilters({ [key]: get ? get($(id)) : $(id).value }));
    input('fSearch', 'input', 'search', (el) => el.value.trim());
    input('fDateKind', 'change', 'dateKind'); input('fDateFrom', 'change', 'dateFrom'); input('fDateTo', 'change', 'dateTo');
    input('fNotif', 'change', 'notif'); input('fRateMin', 'input', 'rateMin'); input('fRateMax', 'input', 'rateMax');
    input('fRateUnknown', 'change', 'rateUnknown', (el) => el.checked); input('fPast', 'change', 'past', (el) => el.checked);
    $('btnReset').addEventListener('click', () => { $('fSearch').value = ''; this.setFilters(this.defaults()); });
    $('viewSeg').addEventListener('click', (e) => {
      const b = e.target.closest('button');
      if (b) { state.view = b.dataset.view; this.save(); this.render(); }
    });

    const head = document.querySelector('#grid thead');
    const sort = (th) => {
      if (!th) return;
      const key = th.dataset.sort;
      state.sort = state.sort.key === key ? { key, dir: -state.sort.dir } : { key, dir: 1 };
      this.save();
      this.render();
    };
    head.addEventListener('click', (e) => sort(e.target.closest('th[data-sort]')));
    head.addEventListener('keydown', (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); sort(e.target.closest('th[data-sort]')); } });

    const body = $('gridBody');
    body.addEventListener('click', (e) => {
      const box = e.target.closest('input.cand');
      if (box) { Planner.setCandidates(box.checked ? [box.dataset.id] : [], box.checked ? [] : [box.dataset.id]); return; }
      if (e.target.closest('td.c-cand')) return;
      const add = e.target.closest('button[data-add]');
      if (add) { Planner.quickAdd(add.dataset.add); return; }
      const tr = e.target.closest('tr[data-id]');
      if (tr) Drawer.open(tr.dataset.id);
    });
    body.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && e.target.matches('tr[data-id]')) Drawer.open(e.target.dataset.id);
    });
    // Hovering a row previews its dates on the timeline above.
    body.addEventListener('pointerover', (e) => { const tr = e.target.closest('tr[data-id]'); Planner.preview(tr && tr.dataset.id); });
    body.addEventListener('pointerleave', () => Planner.preview(null));
    $('tableWrap').addEventListener('scroll', () => {
      const w = $('tableWrap');
      if (this.limit < this.rows.length && w.scrollTop + w.clientHeight > w.scrollHeight - 600) { this.limit += PAGE; this.renderTable(); }
    });

    $('btnCheckAll').addEventListener('click', async () => {
      const ids = this.rows.map((it) => it.id).filter((id) => !Planner.isCandidate(id));
      if (ids.length > 60 && !await ask({ title: `把 ${ids.length} 个投稿机会加为候选？`, text: '时间轴会比较拥挤。可以先按领域、等级或“可衔接”缩小范围。', ok: '全部加入' })) return;
      if (ids.length) Planner.setCandidates(ids, []);
    });
    $('btnUncheckAll').addEventListener('click', async () => {
      const ids = this.rows.map((it) => it.id).filter((id) => Planner.isCandidate(id));
      if (ids.length && await Planner.setCandidates([], ids)) toast(`已移出 ${ids.length} 个候选`, { action: '撤销', fn: () => Planner.setCandidates(ids, []) });
    });

    const map = $('mapWrap');
    map.addEventListener('pointermove', (e) => {
      const p = this.nearest(e);
      const halo = $('mapHalo');
      map.style.cursor = p ? 'pointer' : '';
      if (!halo) return;
      halo.setAttribute('visibility', p ? 'visible' : 'hidden');
      if (!p) { Tip.hide(); Planner.preview(null); return; }
      halo.setAttribute('cx', p.x); halo.setAttribute('cy', p.y);
      const fit = state.fit && state.fit[p.it.id];
      Tip.show(oppTip(p.it, fit ? fitTag(fit.s) : ''), e.clientX, e.clientY);
      Planner.preview(p.it.id);
    });
    map.addEventListener('pointerleave', () => { Tip.hide(); Planner.preview(null); const h = $('mapHalo'); if (h) h.setAttribute('visibility', 'hidden'); });
    map.addEventListener('click', (e) => { const p = this.nearest(e); if (p) Drawer.open(p.it.id); });
    new ResizeObserver(() => { if (state.view === 'map' && this.rows.length) requestAnimationFrame(() => this.renderMap()); }).observe($('explorer'));
  },
};
