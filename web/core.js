'use strict';
// Shared state, formatting helpers, tooltip, toast and dialogs. Loaded first.

const BJ_OFFSET_MS = 8 * 3600 * 1000; // display timezone: Beijing (UTC+8, no DST)
const DAY_MS = 24 * 3600 * 1000;
const FIELD_SHORT = {
  DS: '体系结构', NW: '网络', SC: '安全', SE: '软件工程', DB: '数据库',
  CT: '理论', CG: '图形多媒体', AI: '人工智能', HI: '人机交互', MX: '交叉综合',
};
const KIND_LABEL = { abstract: '摘要截止', full: '全文截止', rebuttal: 'Rebuttal', notification: '结果通知' };
const SOURCE_STATUS_LABEL = { published: '已公布', tbd: '来源标注 TBD', missing: '来源未提供', invalid: '来源格式无法解析' };
// Fit of an opportunity (or a hop) with the current plan. Color always comes with a glyph and a label.
const FIT = {
  ok: { label: '可衔接', glyph: '✓' },
  sameday: { label: '可衔接（同日）', glyph: '✓' },
  estimated: { label: '按估算可衔接', glyph: '≈' },
  unknown: { label: '无法判断', glyph: '?' },
  conflict: { label: '冲突', glyph: '✕' },
  empty: { label: '空方案', glyph: '–' },
};
// How papers are reviewed. "Reciprocal" = submitting authors have to review as well.
const REVIEW_MODE = {
  reciprocal: { label: '作者互评', short: '互评', tip: '投稿作者必须参与审稿，或须提名一位作者当审稿人；通常与受邀审稿人一起审稿。' },
  may_ask: { label: '可能要求作者审稿', short: '或需审稿', tip: '官网说明投稿作者可能会被邀请或要求审稿，但不是投稿的硬性条件。' },
  invited: { label: '邀请审稿', short: '邀请', tip: '由程序委员会成员或受邀专家审稿，官网未见要求投稿作者审稿。' },
  unknown: { label: '未查到', short: '未查到', tip: '没有找到官网对审稿人来源的明确说明。' },
};
const BLIND = { double: '双盲', single: '单盲', open: '非匿名', mixed: '因 Track 或阶段而异' };
const FIT_ORDER = { ok: 0, sameday: 1, estimated: 2, unknown: 3, conflict: 4 };
const isGood = (s) => s === 'ok' || s === 'sameday' || s === 'estimated';

const state = {
  items: [], itemsById: new Map(), nowMs: Date.now(), settings: null, fields: [],
  filters: null, sort: { key: 'full', dir: 1 }, view: 'table',
  selectedId: null, detail: null, detailToken: 0, pollTimer: null,
  fit: null, // {id: {s, p, m}} from /api/fit, null while loading
};

const $ = (id) => document.getElementById(id);

function esc(v) {
  return String(v == null ? '' : v)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}
const safeUrl = (u) => (/^https?:\/\//i.test(u || '') ? u : null);
const toMs = (iso) => (iso ? Date.parse(iso) : null);
const toIso = (ms) => new Date(ms).toISOString().replace(/\.\d{3}Z$/, 'Z');

function bjParts(ms) {
  const d = new Date(ms + BJ_OFFSET_MS);
  const p = (n) => String(n).padStart(2, '0');
  return {
    date: `${d.getUTCFullYear()}-${p(d.getUTCMonth() + 1)}-${p(d.getUTCDate())}`,
    time: `${p(d.getUTCHours())}:${p(d.getUTCMinutes())}`,
    year: d.getUTCFullYear(), month: d.getUTCMonth(), day: d.getUTCDate(),
  };
}
function fmtBj(ms, withTime) {
  if (ms == null) return '';
  const p = bjParts(ms);
  return withTime ? `${p.date} ${p.time}` : p.date;
}
// "YYYY-MM-DD" (Beijing) -> [startMs, endMs] of that Beijing day
function bjDayRange(s) {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(s || '');
  if (!m) return null;
  const start = Date.UTC(+m[1], +m[2] - 1, +m[3]) - BJ_OFFSET_MS;
  return [start, start + DAY_MS - 1];
}
// Calendar days between now and a moment, counted in Beijing days ("明天" means tomorrow's date).
function daysUntil(ms) {
  const day = (t) => Math.floor((t + BJ_OFFSET_MS) / DAY_MS);
  return day(ms) - day(state.nowMs);
}
function countdown(ms) {
  if (ms < state.nowMs) return '已过';
  const n = daysUntil(ms);
  return n === 0 ? '今天' : n === 1 ? '明天' : `${n} 天后`;
}

async function api(path, options) {
  const res = await fetch('/api/' + path, options);
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
  return data;
}
const post = (path, body, method) => api(path, {
  method: method || 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body || {}),
});

const prefs = {
  get(key, fallback) {
    try { const v = localStorage.getItem('planner.' + key); return v == null ? fallback : JSON.parse(v); } catch (e) { return fallback; }
  },
  set(key, v) { try { localStorage.setItem('planner.' + key, JSON.stringify(v)); } catch (e) { /* ignore */ } },
};

// ------------------------------------------------------------------ opportunity helpers
const itemOf = (id) => state.itemsById.get(id);
const rankCls = (it) => 'rk-' + ((it && it.ccf) || 'N');

function rankBadge(it) {
  return `<span class="rank ${rankCls(it)}">${esc((it && it.ccf) || '–')}</span>`;
}
function fitIcon(status) {
  const f = FIT[status] || FIT.unknown;
  return `<span class="fit fit-${esc(status)}" role="img" aria-label="${esc(f.label)}">${f.glyph}</span>`;
}
const fitTag = (status) => `<span class="fit-tag">${fitIcon(status)}${esc((FIT[status] || FIT.unknown).label)}</span>`;

// CCFDDL round notes can be whole sentences; keep labels short (the drawer shows the full text).
function shortRound(rl, n) {
  const max = n || 14;
  return !rl ? '' : rl.length > max ? rl.slice(0, max - 1) + '…' : rl;
}
function oppName(id) {
  const it = itemOf(id);
  return it ? `${it.title} ${it.year}` : id;
}
function oppLabel(id, n) {
  const it = itemOf(id);
  return it && it.round_label ? `${oppName(id)} · ${shortRound(it.round_label, n || 18)}` : oppName(id);
}

function derive(item) {
  const t = {};
  for (const k of ['abstract', 'full', 'rebuttal', 'notification']) t[k] = toMs(item.dates[k].v);
  const ds = item.dates;
  // A TBD deadline counts as upcoming for editions of this year and later.
  item._closed = t.full != null ? t.full < state.nowMs : item.year < bjParts(state.nowMs).year;
  if (item.predicted) item._status = 'predicted';
  else if (t.full == null || t.notification == null) item._status = 'missing';
  else if (['abstract', 'full', 'notification'].some((k) => ds[k].v && ds[k].s === 'estimated')) item._status = 'estimated';
  else item._status = 'published';
  // Abstract-side threshold: the full deadline when the source lists no abstract deadline.
  t.abstractGate = t.abstract != null ? t.abstract : (ds.abstract.s === 'none' ? t.full : null);
  item._t = t;
  item._abstractPassed = t.abstract != null && t.abstract < state.nowMs && !item._closed;
  item._search = `${item.title} ${item.full_name || ''} ${item.round_label || ''}`.toLowerCase();
}

function ddlMs() {
  return toMs((window.Planner && Planner.paperDdl()) || (state.settings && state.settings.default_ddl));
}
const isEst = (d) => d.s === 'estimated' && !d.m;

// Tooltip shared by timeline bars and the map.
function oppTip(it, extra) {
  const row = (k) => {
    const d = it.dates[k];
    let v;
    if (d.v) v = `${fmtBj(toMs(d.v), d.p !== 'date')}${isEst(d) ? ' <em>估算</em>' : ''}${d.m ? ' <em>手动</em>' : ''}`;
    else if (k === 'abstract' && d.s === 'none') v = '<em>无（按全文截止算）</em>';
    else v = `<em>${d.r === 'tbd' ? '待定' : '未知'}</em>`;
    return `<tr><th>${KIND_LABEL[k]}</th><td>${v}</td></tr>`;
  };
  const rate = it.rate ? `${(it.rate.rate * 100).toFixed(1)}% <em>${esc(it.rate.year)}</em>` : '<em>未知</em>';
  return `<div class="tip-title">${rankBadge(it)} ${esc(oppLabel(it.id, 40))}</div>
    <table>${row('abstract')}${row('full')}${row('notification')}<tr><th>录用率</th><td>${rate}</td></tr><tr><th>审稿</th><td>${REVIEW_MODE[it.review.mode].label}${it.review.blind ? ' · ' + BLIND[it.review.blind] : ''}</td></tr></table>
    ${extra ? `<div class="tip-extra">${extra}</div>` : ''}`;
}

// ------------------------------------------------------------------ tooltip
const Tip = {
  show(html, x, y) {
    const t = $('tip');
    t.innerHTML = html;
    t.hidden = false;
    const r = t.getBoundingClientRect();
    let left = x + 14;
    let top = y + 16;
    if (left + r.width > innerWidth - 8) left = Math.max(8, x - r.width - 14);
    if (top + r.height > innerHeight - 8) top = Math.max(8, y - r.height - 12);
    t.style.left = left + 'px';
    t.style.top = top + 'px';
  },
  hide() { $('tip').hidden = true; },
};
// Any element with data-tip gets a plain-text tooltip, on hover and on keyboard focus.
function bindTips() {
  const html = (el) => esc(el.dataset.tip).replace(/\n/g, '<br>');
  let owned = false;
  document.addEventListener('pointermove', (e) => {
    const el = e.target.closest && e.target.closest('[data-tip]');
    if (el && !e.buttons) { owned = true; Tip.show(html(el), e.clientX, e.clientY); }
    else if (owned) { owned = false; Tip.hide(); }
  });
  document.addEventListener('focusin', (e) => {
    const el = e.target.closest('[data-tip]');
    if (el && el.matches(':focus-visible')) { const r = el.getBoundingClientRect(); Tip.show(html(el), r.left, r.bottom - 8); }
  });
  document.addEventListener('focusout', Tip.hide);
  document.addEventListener('pointerdown', Tip.hide);
}

// ------------------------------------------------------------------ toast & dialogs
function toast(msg, opts) {
  const o = opts || {};
  const t = $('toast');
  t.textContent = msg;
  if (o.action) {
    const b = document.createElement('button');
    b.type = 'button';
    b.textContent = o.action;
    b.onclick = () => { t.hidden = true; o.fn(); };
    t.appendChild(b);
  }
  t.hidden = false;
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => { t.hidden = true; }, o.ms || (o.action ? 7000 : 3500));
}

// ask({title, text, value, ok, danger}) -> string (with value), true, or null when cancelled
function ask(o) {
  const d = $('askDialog');
  const input = $('askInput');
  const wantsText = o.value != null;
  $('askTitle').textContent = o.title;
  $('askText').textContent = o.text || '';
  $('askText').hidden = !o.text;
  input.hidden = !wantsText;
  input.required = wantsText;
  input.value = wantsText ? o.value : '';
  $('askOk').textContent = o.ok || '确定';
  $('askOk').classList.toggle('btn-danger', !!o.danger);
  return new Promise((resolve) => {
    let result = null;
    $('askForm').onsubmit = (e) => {
      if (e.submitter && e.submitter.value === 'cancel') return;
      result = wantsText ? (input.value.trim() || null) : true;
    };
    d.onclose = () => resolve(result);
    // Enter in the text field would otherwise activate the first submit button (cancel).
    input.onkeydown = (e) => { if (e.key === 'Enter' && !e.isComposing) { e.preventDefault(); $('askOk').click(); } };
    d.showModal();
    if (wantsText) input.select(); else $('askOk').focus();
  });
}
