'use strict';
// Paper header, plan tabs, timeline (plan tree + candidates) and the planning section of
// the drawer. Timing verdicts come from the server; this file only draws them.

(function () {
  const GUTTER = 148;
  const ROW_H = 58;        // plan row: label line + 16px bar
  const BAR_Y = 38;        // center of the bar inside a plan row
  const MIN_SPAN = 14 * DAY_MS;
  const MAX_SPAN = 5 * 365 * DAY_MS;
  const OPEN_END = 64;     // px drawn past the deadline when the notification is unknown
  const TINY = 1000;

  const P = {
    ws: null, view: null, candSet: new Set(), insertCache: new Map(), drag: null, justDragged: false,
    raf: 0, viewTimer: 0, sectionToken: 0, fitToken: 0, previewId: null, anim: 0,
  };

  const paper = () => P.ws && P.ws.paper;
  const currentPlan = () => { const p = paper(); return p ? p.plans.find((x) => x.id === p.current_plan_id) : null; };
  const planEval = (id) => P.ws.evaluation.plans[id] || { status: 'empty', checks: [], notes: [] };
  const candEval = (id) => P.ws.evaluation.candidates[id];

  // ---------------------------------------------------------------- server
  function apply(ws) {
    const switched = !P.ws || P.ws.paper.id !== ws.paper.id;
    P.ws = ws;
    P.candSet = new Set(ws.paper.candidates);
    P.insertCache.clear();
    state.nowMs = toMs(ws.now) || state.nowMs;
    if (switched) {
      const v = ws.paper.view;
      P.view = clampView(v && v.start && v.end ? v : defaultView());
      state.fit = null;
    }
    if (ws.notices && ws.notices.length) toast(ws.notices.join('；'), { ms: 8000 });
    renderAll();
    loadFit();
  }
  async function loadFit() {
    const token = ++P.fitToken;
    try {
      const r = await api('fit?paper=' + paper().id);
      if (token !== P.fitToken) return;
      state.fit = r.items;
    } catch (e) {
      if (token !== P.fitToken) return;
      state.fit = {};
      toast('无法判断会议衔接：' + e.message);
    }
    Explorer.render(true);
  }
  async function act(path, body) {
    try { apply(await post(path, body)); return true; } catch (e) { toast('操作失败：' + e.message, { ms: 6000 }); return false; }
  }

  // ---------------------------------------------------------------- view window
  function defaultView() {
    const ddl = toMs(paper().ddl) || state.nowMs + 300 * DAY_MS;
    return { start: state.nowMs - 30 * DAY_MS, end: Math.max(ddl, state.nowMs + 90 * DAY_MS) + 60 * DAY_MS };
  }
  function clampView(v) {
    const span = Math.min(Math.max(v.end - v.start, MIN_SPAN), MAX_SPAN);
    const mid = (v.start + v.end) / 2;
    return { start: mid - span / 2, end: mid + span / 2 };
  }
  function setView(v) {
    P.view = clampView(v);
    scheduleRender();
    clearTimeout(P.viewTimer);
    const id = paper().id;
    P.viewTimer = setTimeout(() => {
      if (paper().id !== id) return;
      post('paper/update', { paper_id: id, view: { start: Math.round(P.view.start), end: Math.round(P.view.end) } })
        .catch(() => { /* view state is a convenience */ });
    }, 800);
  }
  function animateTo(target) {
    const a = P.view;
    const b = clampView(target);
    cancelAnimationFrame(P.anim);
    if (matchMedia('(prefers-reduced-motion: reduce)').matches) { setView(b); return; }
    const t0 = performance.now();
    const step = (t) => {
      const k = Math.min(1, (t - t0) / 220);
      const q = 1 - (1 - k) ** 3;
      setView({ start: a.start + (b.start - a.start) * q, end: a.end + (b.end - a.end) * q });
      if (k < 1) P.anim = requestAnimationFrame(step);
    };
    P.anim = requestAnimationFrame(step);
  }
  function zoomed(factor, anchor) {
    const v = P.view;
    const a = anchor == null ? (v.start + v.end) / 2 : anchor;
    const span = v.end - v.start;
    const f = Math.min(Math.max(span * factor, MIN_SPAN), MAX_SPAN) / span; // keep the anchor fixed at the limits
    return { start: a - (a - v.start) * f, end: a + (v.end - a) * f };
  }
  function fitPlan() {
    const cur = currentPlan();
    const ts = (cur ? cur.items : []).map((id) => span(itemOf(id))).filter(Boolean).flatMap((s) => [s.start, s.end || s.full || s.start]);
    if (!ts.length) { toast('当前方案还没有可定位的会议'); return; }
    const a = Math.min(...ts);
    const b = Math.max(...ts);
    const pad = Math.max((b - a) * 0.12, 10 * DAY_MS);
    animateTo({ start: a - pad, end: b + pad });
  }
  function scheduleRender() {
    if (!P.raf) P.raf = requestAnimationFrame(() => { P.raf = 0; renderTimeline(); });
  }

  // ---------------------------------------------------------------- geometry
  function geom() {
    const w = Math.max(200, $('timeline').clientWidth - GUTTER);
    const len = P.view.end - P.view.start;
    return { w, x: (ms) => ((ms - P.view.start) / len) * w, ms: (px) => P.view.start + (px / w) * len };
  }
  function span(it) {
    if (!it) return null;
    const t = it._t;
    const start = t.abstractGate != null ? t.abstractGate : t.full;
    if (start == null) return null;
    return { start, full: t.full != null ? t.full : start, end: t.notification };
  }
  function gateOf(it, mode) { return mode === 'full' ? it._t.full : it._t.abstractGate; }

  // The two phases of one opportunity: abstract -> full (light) and full -> notification (solid).
  function bar(it, s, g, cy, thick, cls, maxRight) {
    const x0 = g.x(s.start);
    const xf = g.x(s.full);
    let x1 = s.end != null ? g.x(s.end) : xf + OPEN_END;
    if (s.end == null && maxRight != null) x1 = Math.max(xf + 12, Math.min(x1, maxRight - 4));
    x1 = Math.max(x1, x0 + 6);
    const est = (k) => (it.dates[k].v && isEst(it.dates[k]) ? ' hatch' : '');
    const two = s.full > s.start + TINY && xf - x0 > 3;
    const head = two ? `<i class="ph1${est('abstract') || est('full')}" style="width:${(xf - x0 - 2).toFixed(1)}px"></i>` : '';
    const h2 = two ? xf : x0;
    const tail = `<i class="ph2${s.end == null ? ' fade' : est('notification') || est('full')}" style="left:${(h2 - x0).toFixed(1)}px;width:${Math.max(x1 - h2, 4).toFixed(1)}px"></i>`;
    return { x0, x1, html: `<div class="bar ${rankCls(it)} ${cls}" data-id="${esc(it.id)}" style="left:${x0.toFixed(1)}px;width:${(x1 - x0).toFixed(1)}px;top:${cy - thick / 2}px;height:${thick}px">${head}${tail}</div>` };
  }
  let measureCtx = null;
  const widths = new Map();
  function textW(s, bold) {
    const key = (bold ? 'b' : 'n') + s;
    if (!widths.has(key)) {
      if (!measureCtx) measureCtx = document.createElement('canvas').getContext('2d');
      measureCtx.font = `${bold ? '600 13px' : '500 12px'} ${getComputedStyle(document.body).fontFamily}`;
      widths.set(key, measureCtx.measureText(s).width);
    }
    return widths.get(key);
  }

  // ---------------------------------------------------------------- plan tree
  // Shared prefixes merge into one node. A child continues on its parent's row unless the two
  // overlap in time or the row is taken by an earlier branch.
  function buildTree(plans) {
    const root = { children: [] };
    const paths = new Map();
    const nodes = [];
    for (const pl of plans) {
      let node = root;
      const path = [];
      pl.items.forEach((oid, depth) => {
        let ch = node.children.find((c) => c.oid === oid);
        if (!ch) {
          ch = { oid, depth, children: [], plans: [], ends: false, parent: node === root ? null : node, s: span(itemOf(oid)) };
          node.children.push(ch);
          nodes.push(ch);
        }
        ch.plans.push(pl.id);
        path.push(ch);
        node = ch;
      });
      if (path.length) node.ends = true;
      paths.set(pl.id, path);
    }
    let rows = 0;
    const place = (n, row) => {
      n.row = row;
      let free = !n.ends; // a plan that ends here keeps the rest of the row for its own label
      for (const c of n.children) {
        const pe = n.s && (n.s.end != null ? n.s.end : n.s.full);
        const clear = n.s && c.s && c.s.start >= pe;
        if (free && clear) { free = false; place(c, row); } else place(c, rows++);
      }
    };
    root.children.forEach((c) => place(c, rows++));
    const labels = new Map(); // row -> plan ids
    const pathRows = (id) => Array.from(new Set(paths.get(id).map((n) => n.row)));
    plans.filter((p) => p.items.length).map((p) => ({ id: p.id, rows: pathRows(p.id) }))
      .sort((a, b) => a.rows.length - b.rows.length)
      .forEach(({ id, rows: rs }) => {
        const r = rs.find((x) => !labels.has(x));
        const row = r == null ? rs[rs.length - 1] : r;
        labels.set(row, (labels.get(row) || []).concat(id));
      });
    const empties = new Set();
    plans.filter((p) => !p.items.length).forEach((p) => { empties.add(rows); labels.set(rows++, [p.id]); });
    return { nodes, rows, labels, empties };
  }

  const days = (ms) => Math.floor(Math.abs(ms) / DAY_MS);
  function pill(x, y, status, text, tip, align) {
    return `<div class="gap" data-tip="${esc(tip || '')}" style="left:${x.toFixed(1)}px;top:${y}px;${align === 'mid' ? 'transform:translate(-50%,-50%)' : 'transform:translate(0,-50%)'}">${fitIcon(status)}${esc(text)}</div>`;
  }

  function renderPlans(g) {
    const pp = paper();
    const cur = currentPlan();
    const tree = buildTree(pp.plans);
    const checks = cur ? planEval(cur.id).checks : [];
    const ddl = toMs(pp.ddl);
    let labels = '';
    let marks = '';
    let texts = '';
    let paths = '';
    for (let r = 0; r < tree.rows; r++) {
      const ids = tree.labels.get(r) || [];
      labels += `<div class="tl-label" style="top:${r * ROW_H}px;height:${ROW_H}px"><div>${ids.map((pid) => {
        const pl = pp.plans.find((x) => x.id === pid);
        const st = planEval(pid).status;
        return `<button type="button" data-plan="${pid}" aria-current="${pid === pp.current_plan_id}" data-tip="${esc(`${pl.name}：${FIT[st].label}`)}">${fitIcon(st)}<span>${esc(pl.name)}</span></button>`;
      }).join('')}</div></div>`;
      if (tree.empties.has(r)) {
        const isCur = cur && ids[0] === cur.id;
        texts += `<div class="tl-hintline" style="top:${r * ROW_H}px;height:${ROW_H}px">${isCur ? '<button type="button" class="btn btn-sm btn-quiet" data-cta="fit">查看能赶上 DDL 的会议</button> 或把下方候选拖到这里' : '空方案'}</div>`;
      }
    }
    const byRow = new Map();
    for (const n of tree.nodes) if (n.s) byRow.set(n.row, (byRow.get(n.row) || []).concat(n));
    byRow.forEach((l) => l.sort((a, b) => a.s.start - b.s.start));
    for (const n of tree.nodes) {
      const it = itemOf(n.oid);
      const onCur = !!cur && n.plans.includes(cur.id);
      const top = n.row * ROW_H;
      if (!n.s) {
        texts += `<button type="button" class="tl-undated" data-id="${esc(n.oid)}" style="left:${8 + n.depth * 150}px;top:${top + 26}px">${esc(oppName(n.oid))}：日期待定</button>`;
        continue;
      }
      const row = byRow.get(n.row);
      const next = row[row.indexOf(n) + 1];
      const b = bar(it, n.s, g, top + BAR_Y, 16, 'plan' + (onCur ? '' : ' other') + (n.oid === state.selectedId ? ' selected' : ''), next && g.x(next.s.start));
      n.b = b;
      marks += b.html;
      // Label above the bar; sticks to the left edge while the bar is partly scrolled out.
      const left = Math.max(b.x0, Math.min(6, b.x1 - 60));
      const room = (next ? g.x(next.s.start) : g.w + 400) - left - 8;
      const name = oppName(n.oid);
      const range = `${bjParts(n.s.start).date.slice(5).replace('-', '/')} – ${n.s.end ? bjParts(n.s.end).date.slice(5).replace('-', '/') : '未知'}`;
      const wName = 22 + textW(name, true);
      const shown = room >= wName + 10 + textW(range) ? 2 : room >= wName ? 1 : 0;
      if (b.x1 > 0 && b.x0 < g.w) {
        texts += `<div class="tl-name${onCur ? '' : ' other'}" style="left:${left.toFixed(1)}px;top:${top + 8}px">${rankBadge(it)}${shown ? `<b>${esc(name)}</b>` : ''}${shown > 1 ? `<span>${range}</span>` : ''}</div>`;
      }
    }
    for (const n of tree.nodes) {
      const p = n.parent;
      if (!p || !n.b || !p.b) continue;
      const onCur = !!cur && n.plans.includes(cur.id);
      const ck = onCur ? checks[n.depth - 1] : null;
      const st = ck ? ck.status : 'neutral';
      const gate = gateOf(itemOf(n.oid), onCur ? cur.mode : 'abstract');
      const gx = gate != null ? g.x(gate) : n.b.x0;
      const px = p.b.x1;
      const py = p.row * ROW_H + BAR_Y;
      const cy = n.row * ROW_H + BAR_Y;
      const gap = p.s.end != null && gate != null ? gate - p.s.end : null;
      if (gap != null && gap < -DAY_MS) {
        // Overlap: shade the days that clash instead of drawing a backwards arrow.
        if (onCur) marks = `<div class="clash" style="left:${gx.toFixed(1)}px;width:${(px - gx).toFixed(1)}px;top:${Math.min(py, cy) - 8}px;height:${Math.abs(cy - py) + 16}px"></div>` + marks;
        else paths += `<path class="conn conn-neutral" d="M${gx},${py + 8} V${cy - 8}"/>`;
        if (onCur) texts += pill(px + 8, py, st, `通知晚 ${days(gap)} 天`, ck.message);
        continue;
      }
      paths += `<path class="conn conn-${st}" d="${cy === py ? `M${px + 2},${py} H${gx - 2}` : `M${px + 2},${py} H${Math.min(px + 8, Math.max(gx, px + 2))} V${cy} H${Math.max(gx - 2, px + 4)}`}"/>`;
      if (onCur && gap != null && gx - px > 66) texts += pill((px + gx) / 2, cy, st, `${days(gap)} 天`, `${ck.message}\n间隔 ${days(gap)} 天`, 'mid');
      else if (onCur && gap == null) texts += pill(Math.max(px + 6, 6), py, 'unknown', '', ck.message);
    }
    // Slack between the last notification and the paper's DDL.
    if (cur && cur.items.length && ddl) {
      const last = tree.nodes.find((n) => n.depth === cur.items.length - 1 && n.plans.includes(cur.id) && n.oid === cur.items[n.depth]);
      const ck = checks[checks.length - 1];
      if (last && last.b && last.s.end != null) {
        const y = last.row * ROW_H + BAR_Y;
        const dx = g.x(ddl);
        const slack = ddl - last.s.end;
        if (slack >= 0) {
          paths += `<path class="conn conn-slack" d="M${last.b.x1 + 4},${y} H${dx - 3}"/>`;
          if (dx - last.b.x1 > 96) texts += pill((last.b.x1 + dx) / 2, y, ck.status, `余 ${days(slack)} 天`, ck.message, 'mid');
        } else texts += pill(last.b.x1 + 8, y, ck.status, `超 DDL ${days(slack)} 天`, ck.message);
      } else if (last && last.b) texts += pill(last.b.x1 + 4, last.row * ROW_H + BAR_Y, 'unknown', '通知未知', ck.message);
    }
    const h = Math.max(1, tree.rows) * ROW_H;
    $('tlPlans').innerHTML = `<div class="tl-inner" style="height:${h}px">${labels}<div class="tl-track"><svg width="${g.w}" height="${h}">${paths}</svg>${marks}${texts}</div></div>`;
  }

  // ---------------------------------------------------------------- candidates
  function isVisible(id) {
    const pp = paper();
    if (!pp.smart_filter) return true;
    if (pp.visibility[id]) return pp.visibility[id] === 'show';
    const ce = candEval(id);
    return !(ce && ce.status === 'conflict');
  }
  function othersOf(id) {
    return paper().plans.filter((p) => p.id !== paper().current_plan_id && p.items.includes(id)).map((p) => p.name);
  }

  function renderCandidates(g) {
    const pp = paper();
    const pool = P.ws.pool;
    const shown = [];
    const undated = [];
    let hidden = 0;
    for (const id of pool) {
      const it = itemOf(id);
      const s = span(it);
      if (!s) undated.push(id);
      else if (!isVisible(id)) hidden++;
      else shown.push({ it, s });
    }
    // Greedy lane packing; each slot is as wide as its bar or its label, whichever is larger.
    const LANE = 34;
    for (const v of shown) {
      v.st = (candEval(v.it.id) || { status: 'unknown' }).status;
      v.name = oppName(v.it.id);
      v.round = v.it.round_label ? shortRound(v.it.round_label, 12) : '';
      v.others = othersOf(v.it.id);
      v.extra = v.others.length ? `已在 ${shortRound(v.others[0], 10)}` : v.round;
      v.w = 40 + textW(v.name) + (v.extra ? 6 + textW(v.extra) : 0);
      v.x0 = g.x(v.s.start);
      v.x1 = v.s.end != null ? g.x(v.s.end) : g.x(v.s.full) + OPEN_END;
    }
    // Usable candidates get the top lanes, then undecidable ones, then conflicts.
    const tier = (v) => (isGood(v.st) ? 0 : v.st === 'unknown' ? 1 : 2);
    shown.sort((a, b) => tier(a) - tier(b) || a.x0 - b.x0);
    const ends = [];
    let base = 0;
    let prevTier = 0;
    let html = '';
    for (const v of shown) {
      if (tier(v) !== prevTier) { prevTier = tier(v); base = ends.length; }
      let lane = ends.findIndex((e, i) => i >= base && e <= v.x0);
      if (lane < 0) lane = ends.length;
      ends[lane] = Math.max(v.x1, v.x0 + v.w) + 10;
      if (ends[lane] < 0 || v.x0 > g.w) continue;
      const forced = pp.smart_filter && pp.visibility[v.it.id] === 'show' && v.st === 'conflict';
      const cls = ` cand${v.st === 'conflict' ? ' dim' : ''}${v.others.length ? ' faded' : ''}`;
      const b = bar(v.it, v.s, g, 25, 8, '');
      const left = Math.max(v.x0, Math.min(6, Math.max(v.x1, v.x0 + v.w) - v.w));
      html += `<div class="cand-slot${cls}${v.it.id === state.selectedId ? ' selected' : ''}" data-id="${esc(v.it.id)}" tabindex="0" role="button" aria-label="${esc(`${oppLabel(v.it.id)}，${FIT[v.st].label}`)}" style="top:${lane * LANE + 2}px">
        ${b.html}<div class="tl-name" style="left:${left.toFixed(1)}px;top:0">${fitIcon(v.st)}${rankBadge(v.it)}<b>${esc(v.name)}</b>${v.extra ? `<span>${esc(v.extra)}</span>` : ''}${forced ? '<span>（手动显示）</span>' : ''}</div></div>`;
    }
    const box = $('tlCands');
    if (shown.length) {
      box.innerHTML = `<div class="tl-inner" style="height:${ends.length * LANE + 6}px"><div class="tl-track">${html}</div></div>`;
    } else if (pool.length) {
      box.innerHTML = `<div class="tl-empty">${hidden ? `${hidden} 个候选都与当前方案冲突，已隐藏。关闭“隐藏冲突候选”可查看。` : '候选会议的日期待定，暂时无法定位。'}</div>`;
    } else if (!box.querySelector('.starter')) {
      box.innerHTML = `<div class="starter"><b>你的研究方向是？</b><span>选一个领域，把其中能接上当前方案的 CCF A / B 类会议放到时间轴上。</span>
        <div class="chips">${state.fields.map((f) => `<button type="button" class="chip" data-start="${esc(f.sub)}" data-tip="${esc(f.name)}">${esc(FIELD_SHORT[f.sub] || f.sub)}</button>`).join('')}</div>
        <span>也可以直接在下方会议库里勾选。</span></div>`;
    }
    const n = (s) => shown.filter((v) => v.st === s).length;
    const good = shown.filter((v) => isGood(v.st)).length;
    $('candInfo').innerHTML = pool.length ? [`${good} 个可衔接`, n('unknown') && `${n('unknown')} 个无法判断`, n('conflict') && `${n('conflict')} 个冲突`, hidden && `${hidden} 个已隐藏`]
      .filter(Boolean).join(' · ') + (undated.length ? ` · 日期待定：${undated.map((id) => `<button type="button" class="link-btn" data-open="${esc(id)}">${esc(oppName(id))}</button>`).join('、')}` : '') : '';
  }

  // ---------------------------------------------------------------- axis, grid, markers
  function renderAxis(g) {
    const pxDay = g.w / ((P.view.end - P.view.start) / DAY_MS);
    const unit = pxDay >= 30 ? 'day' : pxDay * 7 >= 50 ? 'week' : pxDay * 30 >= 40 ? 'month' : 'quarter';
    const p0 = bjParts(P.view.start);
    const at = (y, m, d) => Date.UTC(y, m, d) - BJ_OFFSET_MS;
    const ticks = [];
    const groups = [];
    // Upper line: years over months/quarters, months over weeks/days.
    const byYear = unit === 'month' || unit === 'quarter';
    for (let i = 0; i < 80; i++) {
      const t = byYear ? at(p0.year + i, 0, 1) : at(p0.year, p0.month + i, 1);
      const t2 = byYear ? at(p0.year + i + 1, 0, 1) : at(p0.year, p0.month + i + 1, 1);
      if (t > P.view.end) break;
      const p = bjParts(t);
      groups.push({ x: Math.max(0, g.x(t)), x2: g.x(t2), line: t >= P.view.start, label: byYear ? `${p.year} 年` : `${p.year} 年 ${p.month + 1} 月` });
    }
    if (byYear) {
      const step = unit === 'quarter' ? 3 : 1;
      for (let m = p0.month - (p0.month % step), i = 0; i < 200; i++, m += step) {
        const t = at(p0.year, m, 1);
        if (t > P.view.end) break;
        ticks.push({ t, major: bjParts(t).month === 0, label: `${bjParts(t).month + 1}月` });
      }
    } else {
      let t = at(p0.year, p0.month, p0.day);
      if (unit === 'week') t += ((8 - new Date(t + BJ_OFFSET_MS).getUTCDay()) % 7) * DAY_MS; // Mondays
      for (; t <= P.view.end; t += (unit === 'week' ? 7 : 1) * DAY_MS) {
        const p = bjParts(t);
        ticks.push({ t, major: p.day === 1, label: unit === 'day' ? String(p.day) : `${p.month + 1}/${p.day}` });
      }
    }
    const ddl = toMs(paper().ddl);
    const nx = g.x(state.nowMs);
    const dx = g.x(ddl);
    const flag = (x, cls, text) => (x > -10 && x < g.w + 10 ? `<div class="flag ${cls}" style="left:${x.toFixed(1)}px">${text}</div>` : '');
    $('tlAxis').innerHTML = `<div class="tl-label"><span class="muted">北京时间</span></div><div class="tl-track">${
      groups.map((k) => (k.x2 - k.x > 70 && ![[nx, 20], [dx, 40]].some(([f, w]) => k.x < f + w && k.x + (byYear ? 52 : 78) > f - w) ? `<div class="grp" style="left:${k.x.toFixed(1)}px">${k.label}</div>` : '')).join('')}${
      ticks.map((k) => (g.x(k.t) > -4 ? `<div class="tick" style="left:${g.x(k.t).toFixed(1)}px">${k.label}</div>` : '')).join('')}${
      flag(nx, 'now', '今天')}${flag(dx, 'ddl', `DDL ${fmtBj(ddl).slice(5).replace('-', '/')}`)}</div>`;
    $('tlMarkers').innerHTML = `${nx > 0 ? `<div class="shade" style="left:0;width:${Math.min(nx, g.w).toFixed(1)}px"></div>` : ''}${
      dx < g.w ? `<div class="shade late" style="left:${Math.max(0, dx).toFixed(1)}px;right:0"></div>` : ''}${
      ticks.map((k) => `<div class="grid-line${k.major ? ' major' : ''}" style="left:${g.x(k.t).toFixed(1)}px"></div>`).join('')
    }<div class="marker now" style="left:${nx.toFixed(1)}px"></div><div class="marker ddl" style="left:${dx.toFixed(1)}px"></div>`;
  }

  function renderPreview() {
    const el = $('tlPreview');
    const it = P.previewId && itemOf(P.previewId);
    const s = span(it);
    el.hidden = !s;
    if (!s) return;
    const g = geom();
    const a = Math.max(0, Math.min(g.w, g.x(s.start)));
    const b = Math.max(0, Math.min(g.w, s.end != null ? g.x(s.end) : g.x(s.full) + OPEN_END));
    el.className = 'tl-preview ' + rankCls(it);
    el.style.left = GUTTER + a + 'px';
    el.style.width = Math.max(2, b - a) + 'px';
    el.classList.toggle('flip', a > g.w * 0.75);
    el.firstElementChild.textContent = oppName(it.id);
  }

  function renderTimeline() {
    if (!P.ws || !P.view) return;
    const g = geom();
    renderAxis(g);
    renderPlans(g);
    renderCandidates(g);
    renderPreview();
  }

  // ---------------------------------------------------------------- header, tabs, sidebar
  function upcoming() {
    const pp = paper();
    const cur = currentPlan();
    const ids = new Set(pp.candidates.concat(...pp.plans.map((p) => p.items)));
    const out = [];
    ids.forEach((id) => {
      const it = itemOf(id);
      if (!it) return;
      for (const k of ['abstract', 'full', 'notification']) {
        const t = it._t[k];
        if (t == null || t < state.nowMs) continue;
        const inPlan = !!cur && cur.items.includes(id);
        if (k === 'notification' && !inPlan) continue; // results only matter for planned stations
        out.push({ it, k, t, inPlan, est: isEst(it.dates[k]) });
      }
    });
    return out.sort((a, b) => a.t - b.t);
  }

  function renderHead() {
    const pp = paper();
    const cur = currentPlan();
    const ev = cur ? planEval(cur.id) : { status: 'empty' };
    const ddl = toMs(pp.ddl);
    const up = upcoming();
    $('paperName').textContent = pp.name;
    document.title = `${pp.name} · 投稿规划`;
    const next = up.find((u) => u.inPlan) || (cur && cur.items.length ? null : up[0]);
    const lastIt = cur && cur.items.length ? itemOf(cur.items[cur.items.length - 1]) : null;
    const lastN = lastIt && lastIt._t.notification;
    const stat = (label, value, sub) => `<div><dt>${label}</dt><dd>${value}${sub ? `<span>${sub}</span>` : ''}</dd></div>`;
    $('stats').innerHTML =
      stat('<label for="paperDdl">录用 DDL</label>', `<input type="date" id="paperDdl" value="${fmtBj(ddl)}" required>`, ddl > state.nowMs ? `还有 ${daysUntil(ddl)} 天` : '已过')
      + stat('当前方案', fitTag(ev.status), cur && cur.items.length ? `${cur.items.length} 站` : '')
      + stat('下一个节点', next ? esc(countdown(next.t)) : '—', next ? esc(`${oppName(next.it.id)} ${KIND_LABEL[next.k]}${next.est ? '（估）' : ''}`) : '')
      + stat('末站通知后余量', !lastIt ? '—' : lastN == null ? '未知' : lastN <= ddl ? `${days(ddl - lastN)} 天` : `超出 ${days(ddl - lastN)} 天`, lastN ? `${fmtBj(lastN)}${isEst(lastIt.dates.notification) ? '（估）' : ''}` : '');
    $('upcoming').innerHTML = up.length ? up.slice(0, 7).map((u) => `<button type="button" data-open="${esc(u.it.id)}">
        <span class="up-days${daysUntil(u.t) <= 14 ? ' late' : ''}">${countdown(u.t)}</span>
        <span class="up-name">${esc(oppName(u.it.id))}<em>${KIND_LABEL[u.k]}${u.est ? ' · 估' : ''}${u.inPlan ? ' · 方案内' : ''}</em></span></button>`).join('')
      : '<p class="note">加入候选或方案后，这里会列出最近的截止和通知。</p>';
    $('paperList').innerHTML = P.ws.papers.map((p) => `<li><button type="button" data-paper="${p.id}" aria-current="${p.id === pp.id}">${esc(p.name)}<span>DDL ${fmtBj(toMs(p.ddl))}</span></button></li>`).join('');
  }

  function renderPlanBar() {
    const pp = paper();
    const cur = currentPlan();
    $('planTabs').innerHTML = pp.plans.map((pl) => {
      const st = planEval(pl.id).status;
      return `<button type="button" role="tab" class="plan-tab" data-plan="${pl.id}" aria-selected="${pl.id === pp.current_plan_id}" data-tip="${esc(FIT[st].label)}">${fitIcon(st)}${esc(pl.name)}<span>${pl.items.length} 站</span></button>`;
    }).join('');
    document.querySelectorAll('#modeSeg button').forEach((b) => b.setAttribute('aria-pressed', String(!!cur && b.dataset.mode === cur.mode)));
    $('btnUndo').disabled = !cur || !cur.can_undo;
    $('smartFilter').checked = pp.smart_filter;
    $('btnClearVis').hidden = !pp.smart_filter || !Object.keys(pp.visibility).length;
  }

  function renderAll() {
    renderHead();
    renderPlanBar();
    renderTimeline();
    Explorer.render(true);
    if (state.selectedId && !$('drawer').hidden) renderPlanSection(state.selectedId);
  }

  // ---------------------------------------------------------------- drawer: planning section
  const checkList = (checks) => (checks.length ? `<ul class="checks">${checks.map((c) => `<li>${fitIcon(c.status)}<span>${esc(c.message)}</span></li>`).join('')}</ul>` : '');
  function positionText(pos, items) {
    if (!items.length) return '作为第一站';
    return pos === 0 ? `排在 ${oppName(items[0])} 之前` : `排在 ${oppName(items[pos - 1])} 之后`;
  }
  async function options(id) {
    if (!P.insertCache.has(id)) {
      const ws = P.ws;
      const res = await api(`insert-options?paper=${paper().id}&opp=${encodeURIComponent(id)}`);
      if (ws !== P.ws) return options(id); // the plan changed while waiting
      P.insertCache.set(id, res);
    }
    return P.insertCache.get(id);
  }

  async function renderPlanSection(id) {
    const sec = $('planSection');
    const cur = currentPlan();
    if (!sec || !cur) return;
    const token = ++P.sectionToken;
    const pp = paper();
    const idx = cur.items.indexOf(id);
    const btn = (actName, label, attrs, cls) => `<button type="button" class="btn btn-sm ${cls || 'btn-quiet'}" data-act="${actName}" ${attrs || ''}>${esc(label)}</button>`;
    let html = `<h3>与「${esc(cur.name)}」的关系</h3>`;
    if (idx >= 0) {
      const ck = planEval(cur.id).checks;
      const rel = (idx > 0 ? [ck[idx - 1]] : []).concat(ck[idx]).filter(Boolean);
      html += `<p>第 <b>${idx + 1}</b> 站，共 ${cur.items.length} 站</p>${checkList(rel)}<div class="acts">
        ${idx > 0 ? btn('move', '前移一站', `data-pos="${idx - 1}"`) : ''}${idx < cur.items.length - 1 ? btn('move', '后移一站', `data-pos="${idx + 1}"`) : ''}${btn('remove', '移出方案')}</div>`;
    } else {
      let res;
      try { res = await options(id); } catch (e) {
        if (token === P.sectionToken) sec.innerHTML = html + `<p class="note">无法计算衔接：${esc(e.message)}</p>`;
        return;
      }
      if (token !== P.sectionToken || !$('planSection')) return;
      const sum = res.summary;
      const good = isGood(sum.status);
      html += `<p>${fitTag(sum.status)}</p>${sum.message ? `<p class="note">${esc(sum.message)}</p>` : ''}`;
      const opt = (o) => {
        const issue = o.plan_status !== o.status && !isGood(o.plan_status) ? [{ status: o.plan_status, message: '方案中其他衔接仍有问题' }] : [];
        return `<div class="opt"><div class="opt-head"><span>${esc(positionText(o.position, cur.items))}</span>${btn('insert', '插入', `data-pos="${o.position}"`, good && sum.best_positions.includes(o.position) ? '' : 'btn-quiet')}</div>${checkList(o.checks.concat(issue))}</div>`;
      };
      const best = good ? res.options.filter((o) => sum.best_positions.includes(o.position)) : [];
      const rest = res.options.filter((o) => !best.includes(o));
      html += best.map(opt).join('');
      if (rest.length) html += `<details><summary>${best.length ? '其他位置' : '仍要加入（用于比较）'}</summary>${rest.map(opt).join('')}</details>`;
      if (cur.items.length) {
        html += `<div class="acts"><select id="replaceTarget" aria-label="要替换的站">${cur.items.map((oid, i) => `<option value="${esc(oid)}">第 ${i + 1} 站 ${esc(oppName(oid))}</option>`).join('')}</select>${btn('replace', '用它替换')}</div>`;
      }
      const isCand = P.candSet.has(id);
      html += `<div class="acts">${btn(isCand ? 'uncand' : 'cand', isCand ? '移出候选' : '加为候选')}`;
      if (pp.smart_filter && P.ws.pool.includes(id)) html += isVisible(id) ? btn('hide', '在时间轴隐藏') : btn('show', '仍然显示');
      html += '</div>';
    }
    const others = othersOf(id);
    if (others.length) html += `<p class="note">也在：${esc(others.join('、'))}</p>`;
    if (cur.mode === 'full') html += '<p class="note">按全文截止判断时，假设已满足提前注册摘要等前置要求。</p>';
    sec.innerHTML = html;
    sec.onclick = (e) => onAction(e, id);
  }

  function onAction(e, id) {
    const b = e.target.closest('button[data-act]');
    if (!b) return;
    const pp = paper();
    const cur = currentPlan();
    const pos = Number(b.dataset.pos);
    const items = (extra) => Object.assign({ plan_id: cur.id, opportunity_id: id }, extra);
    switch (b.dataset.act) {
      case 'insert': insertAt(id, pos); break;
      case 'remove': removeFromPlan(id); break;
      case 'move': act('plan/items', items({ op: 'move', position: pos })); break;
      case 'replace': act('plan/items', items({ op: 'replace', target: $('replaceTarget').value })); break;
      case 'cand': setCandidates([id], []); break;
      case 'uncand': setCandidates([], [id]); break;
      default: act('visibility', { paper_id: pp.id, opportunity_id: id, mode: b.dataset.act });
    }
  }

  // ---------------------------------------------------------------- actions
  const setCandidates = (add, remove) => act('candidates', { paper_id: paper().id, add, remove });
  function undoToast(msg) {
    const plan = currentPlan().id;
    toast(msg, { action: '撤销', fn: () => act('plan/undo', { plan_id: plan }) });
  }
  async function insertAt(id, pos) {
    const cur = currentPlan();
    if (await act('plan/items', { plan_id: cur.id, op: 'insert', opportunity_id: id, position: pos })) undoToast(`${oppName(id)} 已加入「${cur.name}」第 ${pos + 1} 站`);
  }
  async function removeFromPlan(id) {
    const cur = currentPlan();
    if (await act('plan/items', { plan_id: cur.id, op: 'remove', opportunity_id: id })) undoToast(`${oppName(id)} 已移出「${cur.name}」`);
  }
  // One clear position: insert it. Several, or none that works: open the drawer and let the user decide.
  async function quickAdd(id) {
    if (currentPlan().items.includes(id)) return;
    let res;
    try { res = await options(id); } catch (e) { toast('无法计算衔接：' + e.message); return; }
    const s = res.summary;
    if (isGood(s.status) && s.best_positions.length === 1) { insertAt(id, s.best_positions[0]); return; }
    Drawer.open(id);
    toast(isGood(s.status) ? '有多个可插入的位置，请在右侧选择' : `${FIT[s.status].label}：${s.message || '请在右侧查看原因'}`, { ms: 5000 });
  }
  async function startWith(sub) {
    if (!state.fit) { toast('正在判断衔接，请稍候再试'); return; }
    Explorer.setFilters(Object.assign(Explorer.defaults(), { scope: 'fit', fields: [sub], ranks: ['A', 'B'] }));
    const ids = Explorer.rows.slice(0, 40).map((it) => it.id);
    if (!ids.length) { toast('这个领域暂时没有能赶上 DDL 的 A / B 类会议，可在下方放宽筛选'); return; }
    if (await setCandidates(ids, [])) toast(`已加入 ${ids.length} 个候选`, { action: '撤销', fn: () => setCandidates([], ids) });
  }

  function exportIcs() {
    const cur = currentPlan();
    const pad = (s) => s.replace(/[-:]/g, '');
    const txt = (s) => String(s).replace(/\\/g, '\\\\').replace(/([,;])/g, '\\$1').replace(/\n/g, '\\n');
    const ev = [];
    for (const id of cur.items) {
      const it = itemOf(id);
      if (!it) continue;
      for (const k of ['abstract', 'full', 'notification']) {
        const d = it.dates[k];
        if (!d.v) continue;
        const ms = toMs(d.v);
        const day = pad(fmtBj(ms));
        const allDay = d.p === 'date';
        ev.push('BEGIN:VEVENT', `UID:${encodeURIComponent(id)}-${k}@submission-planner`, `DTSTAMP:${pad(toIso(state.nowMs))}`,
          allDay ? `DTSTART;VALUE=DATE:${day}` : `DTSTART:${pad(d.v)}`,
          `SUMMARY:${txt(`${isEst(d) ? '[估算] ' : ''}${oppName(id)} ${KIND_LABEL[k]}`)}`,
          `DESCRIPTION:${txt(`${it.full_name || ''}${it.round_label ? '\n' + it.round_label : ''}\n投稿规划：${paper().name} / ${cur.name}`)}`,
          ...(k === 'notification' ? [] : ['BEGIN:VALARM', 'ACTION:DISPLAY', `DESCRIPTION:${txt(oppName(id) + ' ' + KIND_LABEL[k])}`, 'TRIGGER:-P7D', 'END:VALARM']), 'END:VEVENT');
      }
    }
    if (!ev.length) { toast('当前方案没有可导出的日期'); return; }
    // RFC 5545: lines are at most 75 octets, continuation lines start with a space.
    const enc = new TextEncoder();
    const fold = (line) => {
      const out = [];
      let part = '';
      for (const ch of line) { if (enc.encode(part + ch).length > 73) { out.push(part); part = ''; } part += ch; }
      return out.concat(part).join('\r\n ');
    };
    const body = ['BEGIN:VCALENDAR', 'VERSION:2.0', 'PRODID:-//submission-planner//CN', ...ev, 'END:VCALENDAR', ''].map(fold).join('\r\n');
    const a = document.createElement('a');
    a.href = URL.createObjectURL(new Blob([body], { type: 'text/calendar' }));
    a.download = `${paper().name}-${cur.name}.ics`.replace(/[\\/:*?"<>|]/g, '_');
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  }

  // ---------------------------------------------------------------- timeline interaction
  const idAt = (e) => { const el = e.target.closest && e.target.closest('#timeline [data-id]'); return el ? el.dataset.id : null; };
  function barTip(id) {
    const cur = currentPlan();
    const it = itemOf(id);
    if (!it) return esc(id);
    const i = cur ? cur.items.indexOf(id) : -1;
    if (i >= 0) {
      const ck = planEval(cur.id).checks;
      const rel = (i > 0 ? [ck[i - 1]] : []).concat(ck[i]).filter(Boolean);
      return oppTip(it, `当前方案第 ${i + 1} 站${rel.map((c) => `<div>${fitIcon(c.status)} ${esc(c.message)}</div>`).join('')}`);
    }
    const ce = candEval(id);
    return oppTip(it, ce ? fitTag(ce.status) + (ce.message ? `<div>${esc(ce.message)}</div>` : '') + (ce.plan_issue ? '<div>插入后方案中其他衔接仍有问题</div>' : '') : '');
  }
  function dropZone(e, d) {
    const r = $(d.from === 'cand' ? 'tlPlans' : 'tlCands').getBoundingClientRect();
    return e.clientY >= r.top && e.clientY <= r.bottom && e.clientX >= r.left && e.clientX <= r.right;
  }
  function bindTimeline() {
    const tl = $('timeline');
    const zoneEl = (d) => $(d.from === 'cand' ? 'tlPlans' : 'tlCands');
    tl.addEventListener('pointerdown', (e) => {
      if (e.button !== 0 || e.target.closest('button, .tl-label')) return;
      cancelAnimationFrame(P.anim);
      const id = idAt(e);
      const cur = currentPlan();
      const from = !id ? null : e.target.closest('#tlCands') ? 'cand' : cur && cur.items.includes(id) ? 'plan' : null;
      P.drag = { x0: e.clientX, y0: e.clientY, view0: P.view, mode: null, pid: e.pointerId, id, from };
    });
    tl.addEventListener('pointermove', (e) => {
      const d = P.drag;
      const cross = $('tlCross');
      if (!d) {
        const px = e.clientX - tl.getBoundingClientRect().left - GUTTER;
        cross.hidden = px < 0 || e.pointerType === 'touch';
        if (px >= 0) {
          cross.style.left = GUTTER + px + 'px';
          cross.firstElementChild.textContent = fmtBj(geom().ms(px)).slice(5).replace('-', '/');
        }
        const id = idAt(e);
        if (id) { Tip.show(barTip(id), e.clientX, e.clientY); P.tipOn = true; } else if (P.tipOn) { P.tipOn = false; if (!e.target.closest('[data-tip]')) Tip.hide(); }
        return;
      }
      if (e.pointerId !== d.pid) return;
      const dx = e.clientX - d.x0;
      const dy = e.clientY - d.y0;
      if (!d.mode) {
        if (Math.hypot(dx, dy) < 5) return;
        d.mode = d.from && Math.abs(dy) > Math.abs(dx) ? 'move' : 'pan';
        try { tl.setPointerCapture(e.pointerId); } catch (err) { /* ignore */ }
        cross.hidden = true;
        tl.classList.add(d.mode === 'pan' ? 'panning' : 'moving');
        if (d.mode === 'move') zoneEl(d).dataset.drop = d.from === 'cand' ? '松开以加入当前方案' : '松开以移出方案';
      }
      if (d.mode === 'pan') {
        const shift = (-dx / geom().w) * (d.view0.end - d.view0.start);
        setView({ start: d.view0.start + shift, end: d.view0.end + shift });
      } else {
        zoneEl(d).classList.toggle('drop-on', dropZone(e, d));
        Tip.show(`<b>${esc(oppName(d.id))}</b>`, e.clientX, e.clientY);
      }
    });
    const end = (e) => {
      const d = P.drag;
      if (!d || e.pointerId !== d.pid) return;
      P.drag = null;
      tl.classList.remove('panning', 'moving');
      if (d.mode) { P.justDragged = true; setTimeout(() => { P.justDragged = false; }, 0); }
      if (d.mode !== 'move') return;
      Tip.hide();
      delete zoneEl(d).dataset.drop;
      zoneEl(d).classList.remove('drop-on');
      if (e.type === 'pointerup' && dropZone(e, d)) { if (d.from === 'cand') quickAdd(d.id); else removeFromPlan(d.id); }
    };
    tl.addEventListener('pointerup', end);
    tl.addEventListener('pointercancel', end);
    tl.addEventListener('pointerleave', () => { $('tlCross').hidden = true; if (P.tipOn) { P.tipOn = false; Tip.hide(); } });
    tl.addEventListener('wheel', (e) => {
      const g = geom();
      if (e.ctrlKey || e.metaKey) {
        e.preventDefault();
        const px = e.clientX - tl.getBoundingClientRect().left - GUTTER;
        setView(zoomed(Math.exp(Math.max(-60, Math.min(60, e.deltaY)) * 0.006), px >= 0 ? g.ms(px) : null));
      } else if (e.shiftKey || Math.abs(e.deltaX) > Math.abs(e.deltaY)) {
        e.preventDefault();
        const shift = ((e.deltaX || e.deltaY) / g.w) * (P.view.end - P.view.start);
        setView({ start: P.view.start + shift, end: P.view.end + shift });
      }
    }, { passive: false });
    tl.addEventListener('click', (e) => {
      if (P.justDragged) return;
      const t = e.target.closest('[data-plan], [data-cta], [data-start], [data-open]');
      if (t) {
        if (t.dataset.plan) switchPlan(Number(t.dataset.plan));
        else if (t.dataset.cta) Explorer.setFilters({ scope: 'fit' });
        else if (t.dataset.start) startWith(t.dataset.start);
        else Drawer.open(t.dataset.open);
        return;
      }
      const id = idAt(e);
      if (id) Drawer.open(id);
    });
    tl.addEventListener('keydown', (e) => {
      const slot = e.target.closest('.cand-slot');
      if (slot && (e.key === 'Enter' || e.key === ' ')) { e.preventDefault(); Drawer.open(slot.dataset.id); }
    });
    let lastW = 0;
    new ResizeObserver(() => { if (tl.clientWidth !== lastW) { lastW = tl.clientWidth; scheduleRender(); } }).observe(tl);
  }

  function switchPlan(id) {
    if (id !== paper().current_plan_id) act('paper/update', { paper_id: paper().id, current_plan_id: id });
  }

  function bindUi() {
    bindTimeline();
    const on = (id, fn) => $(id).addEventListener('click', fn);
    $('planTabs').addEventListener('click', (e) => { const b = e.target.closest('[data-plan]'); if (b) switchPlan(Number(b.dataset.plan)); });
    $('modeSeg').addEventListener('click', (e) => {
      const b = e.target.closest('button');
      const cur = currentPlan();
      if (b && cur.mode !== b.dataset.mode) act('plan/update', { plan_id: cur.id, mode: b.dataset.mode });
    });
    $('smartFilter').addEventListener('change', (e) => act('paper/update', { paper_id: paper().id, smart_filter: e.target.checked }));
    on('btnClearVis', () => act('visibility/clear', { paper_id: paper().id }));
    on('btnNewPlan', async () => {
      const name = await ask({ title: '新建方案', value: `方案 ${paper().plans.length + 1}`, ok: '新建' });
      if (name) act('plan/create', { paper_id: paper().id, name });
    });
    on('btnCopyPlan', async () => {
      const cur = currentPlan();
      const name = await ask({ title: '复制为新方案', value: `${cur.name} 副本`, ok: '复制' });
      if (name) act('plan/create', { paper_id: paper().id, name, copy_from: cur.id });
    });
    on('btnRenamePlan', async () => {
      const cur = currentPlan();
      const name = await ask({ title: '重命名方案', value: cur.name, ok: '保存' });
      if (name && name !== cur.name) act('plan/update', { plan_id: cur.id, name });
    });
    on('btnDeletePlan', async () => {
      const cur = currentPlan();
      if (await ask({ title: `删除方案「${cur.name}」？`, text: '此操作不能撤销。', ok: '删除', danger: true })) act('plan/delete', { plan_id: cur.id });
    });
    on('btnUndo', () => act('plan/undo', { plan_id: currentPlan().id }));
    on('btnExportIcs', exportIcs);
    on('btnRenamePaper', async () => {
      const pp = paper();
      const name = await ask({ title: '重命名论文', value: pp.name, ok: '保存' });
      if (name && name !== pp.name) act('paper/update', { paper_id: pp.id, name });
    });
    on('btnDeletePaper', async () => {
      const pp = paper();
      if (await ask({ title: `删除论文「${pp.name}」？`, text: '它的全部方案和候选会一起删除，不能撤销。', ok: '删除', danger: true })) act('paper/delete', { paper_id: pp.id });
    });
    on('btnNewPaper', async () => {
      const name = await ask({ title: '新建论文', text: '录用 DDL 先使用全局默认值，之后可单独修改。', value: `论文 ${P.ws.papers.length + 1}`, ok: '新建' });
      if (name) act('paper/create', { name });
    });
    $('stats').addEventListener('change', (e) => {
      const range = e.target.id === 'paperDdl' && bjDayRange(e.target.value);
      if (range && Number(e.target.value.slice(0, 4)) >= 2000) act('paper/update', { paper_id: paper().id, ddl: toIso(range[1] - 999) });
    });
    $('paperList').addEventListener('click', (e) => {
      const b = e.target.closest('[data-paper]');
      if (b && Number(b.dataset.paper) !== paper().id) { Drawer.close(); act('paper/switch', { paper_id: Number(b.dataset.paper) }); }
    });
    $('upcoming').addEventListener('click', (e) => { const b = e.target.closest('[data-open]'); if (b) Drawer.open(b.dataset.open); });
    on('btnZoomIn', () => animateTo(zoomed(1 / 1.6)));
    on('btnZoomOut', () => animateTo(zoomed(1.6)));
    on('btnZoomPlan', fitPlan);
    on('btnZoomReset', () => animateTo(defaultView()));
  }

  window.Planner = {
    async init() { const ws = await api('workspace'); bindUi(); apply(ws); },
    async refresh() { apply(await api('workspace?paper=' + paper().id)); },
    ready: () => !!P.ws,
    paperDdl: () => (P.ws ? P.ws.paper.ddl : null),
    isCandidate: (id) => P.candSet.has(id),
    inCurrentPlan(id) { const c = currentPlan(); return c ? c.items.indexOf(id) + 1 : 0; }, // 1-based station, 0 = not in plan
    inAnyPlan: (id) => paper().plans.some((p) => p.items.includes(id)),
    setCandidates, quickAdd, renderPlanSection,
    preview(id) { if (id !== P.previewId) { P.previewId = id; if (P.ws) renderPreview(); } },
    highlight() { if (P.ws) scheduleRender(); },
  };
})();
