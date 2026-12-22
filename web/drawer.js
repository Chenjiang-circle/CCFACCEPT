'use strict';
// Detail drawer: dates, planning actions (filled by planner.js), acceptance-rate history, manual edits.

const Drawer = {
  async open(id) {
    state.selectedId = id;
    const token = ++state.detailToken;
    this.mark(id);
    $('drawer').hidden = false;
    if (!state.detail || state.detail.id !== id) {
      $('drawerTitle').innerHTML = `<h2>${esc(oppName(id))}</h2>`;
      $('drawerBody').innerHTML = '<p class="note">加载中…</p>';
    }
    try {
      const d = await api('opportunity?id=' + encodeURIComponent(id));
      if (token === state.detailToken) this.render(d);
    } catch (e) {
      if (token === state.detailToken) $('drawerBody').innerHTML = `<p class="note">无法加载详情：${esc(e.message)}</p>`;
    }
  },
  close() {
    state.selectedId = null;
    state.detail = null;
    state.detailToken++;
    $('drawer').hidden = true;
    this.mark(null);
  },
  mark(id) {
    document.querySelectorAll('#gridBody tr').forEach((tr) => tr.classList.toggle('selected', tr.dataset.id === id));
    Planner.highlight(id);
  },

  link(u, text) {
    const s = safeUrl(u);
    return s ? `<a href="${esc(s)}" target="_blank" rel="noopener noreferrer">${esc(text || s)}</a>` : '<span class="muted">暂无数据</span>';
  },

  dateRow(kind, d) {
    const ms = toMs(d.v);
    let value;
    let cls = 'none';
    if (ms != null) {
      value = `<b>${esc(fmtBj(ms, d.p !== 'date'))}</b> <span class="muted">${countdown(ms)}</span>`;
      cls = ms < state.nowMs ? 'past' : 'next';
    } else if (d.s === 'none') value = '<span class="muted">无独立摘要截止</span>';
    else value = `<span class="muted">${d.source_status === 'tbd' ? '待定（来源标注 TBD）' : '暂无数据'}</span>`;
    const tags = (ms != null && isEst(d) ? '<span class="tag tag-est">估算</span>' : '') + (d.m ? '<span class="tag tag-manual">手动修订</span>' : '');
    let note = '';
    if (isEst(d) && d.est_method) {
      const ref = safeUrl(d.est_ref) ? ` ${this.link(d.est_ref, '来源页面')}` : (d.est_ref ? `（${esc(d.est_ref)}）` : '');
      note = `<div class="note">${esc(d.est_method)}${ref}</div>`;
    } else if (d.s === 'none') note = '<div class="note">来源未列出，衔接判断使用全文截止。</div>';
    const raw = d.raw ? `来源原值：${d.raw} ${d.tz || ''}` : SOURCE_STATUS_LABEL[d.source_status] || '';
    return `<li class="${cls}" data-kind="${kind}"><div class="d-label" data-tip="${esc(raw)}">${KIND_LABEL[kind]}</div>
      <div class="d-val">${value}${tags}${note}</div>
      <div class="d-act"><button type="button" class="link-btn" data-edit="${kind}">修改</button>${d.m ? `<button type="button" class="link-btn" data-restore="${kind}">恢复采集值</button>` : ''}</div></li>`;
  },

  // One line, one series: the source/track with the longest history.
  rateChart(rates) {
    let best = null;
    for (const src of ['ccfddl', 'openaccept']) {
      for (const [track, rows] of Object.entries(rates[src] || {})) {
        const pts = rows.filter((r) => r.rate != null && r.year != null);
        if (!best || pts.length > best.pts.length) best = { src, track, pts };
      }
    }
    if (!best || best.pts.length < 2) return '';
    const byYear = new Map();
    best.pts.forEach((r) => { if (!byYear.has(r.year)) byYear.set(r.year, r); });
    const pts = Array.from(byYear.values()).sort((a, b) => a.year - b.year);
    if (pts.length < 2) return '';
    const W = 380; const H = 132; const L = 36; const R = 44; const T = 14; const B = 22;
    const top = Math.max(0.1, Math.ceil(Math.max(...pts.map((p) => p.rate)) * 10 + 0.01) / 10);
    const ya = pts[0].year; const yb = pts[pts.length - 1].year;
    const x = (v) => L + ((v - ya) / (yb - ya)) * (W - L - R);
    const y = (v) => H - B - (v / top) * (H - T - B);
    const last = pts[pts.length - 1];
    const grid = [0, top / 2, top].map((v) => `<line class="gl" x1="${L}" x2="${W - R}" y1="${y(v)}" y2="${y(v)}"/><text class="ax" x="${L - 6}" y="${y(v) + 4}" text-anchor="end">${Math.round(v * 100)}%</text>`).join('');
    const every = Math.ceil(pts.length / 6);
    const xs = pts.filter((p, i) => (pts.length - 1 - i) % every === 0).map((p) => `<text class="ax" x="${x(p.year)}" y="${H - 5}" text-anchor="middle">${p.year}</text>`).join('');
    const dots = pts.map((p) => `<g data-tip="${esc(`${p.year} 年 ${(p.rate * 100).toFixed(1)}%${p.submitted ? `\n录用 ${p.accepted == null ? '?' : p.accepted} / 投稿 ${p.submitted}` : ''}`)}"><circle r="11" fill="transparent" cx="${x(p.year)}" cy="${y(p.rate)}"/><circle class="ln-dot" r="4" cx="${x(p.year)}" cy="${y(p.rate)}"/></g>`).join('');
    return `<svg class="rate-chart" viewBox="0 0 ${W} ${H}" role="img" aria-label="历年录用率">${grid}${xs}
      <path class="ln" d="M${pts.map((p) => `${x(p.year).toFixed(1)},${y(p.rate).toFixed(1)}`).join('L')}"/>${dots}
      <text class="pl" x="${x(last.year) + 8}" y="${y(last.rate) + 4}">${(last.rate * 100).toFixed(1)}%</text></svg>
      <p class="note">${best.src === 'ccfddl' ? 'CCFDDL' : 'OpenAccept'}${best.track ? ' · ' + esc(best.track) : ''}。历史录用率不代表单篇论文的录用概率。</p>`;
  },
  rateTables(rates) {
    return [['CCFDDL', rates.ccfddl], ['OpenAccept', rates.openaccept]].map(([name, tracks]) => {
      const keys = Object.keys(tracks || {});
      if (!keys.length) return `<h4>${name}</h4><p class="note">暂无数据</p>`;
      return keys.map((t) => `<h4>${name}${t ? ' · ' + esc(t) : ''}</h4><table class="mini"><thead><tr><th>年份</th><th>投稿</th><th>录用</th><th>录用率</th><th>来源</th></tr></thead><tbody>${
        tracks[t].map((r) => `<tr><td>${esc(r.year)}</td><td>${r.submitted == null ? '—' : r.submitted.toLocaleString()}</td><td>${r.accepted == null ? '—' : r.accepted.toLocaleString()}</td>
          <td>${r.rate == null ? '未知' : (r.rate * 100).toFixed(1) + '%'}</td><td>${safeUrl(r.url) ? this.link(r.url, '链接') : '—'}</td></tr>`).join('')}</tbody></table>`).join('');
    }).join('');
  },

  reviewSection(r) {
    const m = REVIEW_MODE[(r && r.mode) || 'unknown'] || REVIEW_MODE.unknown;
    if (!r) return `<section><h3>审稿机制</h3><p>${m.label}</p><p class="note">${m.tip}</p></section>`;
    const fact = (k, v) => (v ? `<div><span>${k}</span> ${esc(v)}</div>` : '');
    const old = r.year && state.detail.year && r.year < state.detail.year ? `<p class="note">依据来自 ${esc(r.year)} 届，本届政策可能调整，投稿前请核对官网。</p>` : '';
    return `<section><h3>审稿机制</h3><div class="rv-head">${m.label}</div><p class="note">${m.tip}</p>
      <div class="rv-facts">${fact('匿名方式', BLIND[r.blind])}${fact('每篇审稿人', r.reviewers)}${fact('作者回复', r.rebuttal ? '有 rebuttal / 作者回复' : '')}</div>
      ${r.note ? `<p>${esc(r.note)}</p>` : ''}
      ${(r.evidence || []).map((e) => `<blockquote class="quote">${esc(e.quote)}<footer>${this.link(e.url, e.year ? `${e.year} 届官网` : '来源页面')}${e.via === 'search' ? '（原页无法自动读取，以上为搜索结果摘要）' : ''}</footer></blockquote>`).join('')}${old}</section>`;
  },

  render(d) {
    const keepScroll = state.detail && state.detail.id === d.id ? $('drawerBody').scrollTop : 0;
    const openSecs = new Set(Array.from($('drawerBody').querySelectorAll('details[data-sec][open]')).map((x) => x.dataset.sec));
    state.detail = d;
    const many = (y) => d.siblings.filter((s) => s.year === y).length > 1;
    const round = d.round_label || (many(d.year) ? `第 ${d.round + 1} 轮` : '');
    $('drawerTitle').innerHTML = `<h2>${rankBadge(d)} ${esc(d.title)} ${esc(d.year)}${d.predicted ? '<span class="tag tag-est">预测届次</span>' : ''}${d.active ? '' : '<span class="tag">已从来源移除</span>'}</h2>
      <div class="sub">${esc(d.full_name || '')}</div>${round ? `<div class="sub"><b>${esc(round)}</b></div>` : ''}
      ${safeUrl(d.link) ? `<div class="sub">${this.link(d.link, '打开会议官网 ↗')}</div>` : ''}`;
    const chart = this.rateChart(d.rates);
    const hasRates = Object.keys(d.rates.ccfddl).length + Object.keys(d.rates.openaccept).length > 0;
    const sec = (key, title, body) => `<details data-sec="${key}"${openSecs.has(key) ? ' open' : ''}><summary>${title}</summary>${body}</details>`;
    const text = (v) => (v ? esc(v) : '<span class="muted">暂无数据</span>');
    const kinds = d.dates.rebuttal.v || d.dates.rebuttal.m ? ['abstract', 'full', 'rebuttal', 'notification'] : ['abstract', 'full', 'notification'];
    $('drawerBody').innerHTML = `
      <section id="planSection"></section>
      <section><h3>关键日期（北京时间）</h3><ol class="dates">${kinds.map((k) => this.dateRow(k, d.dates[k])).join('')}</ol></section>
      ${this.reviewSection(d.review)}
      <section><h3>历史录用率</h3>${chart || `<p class="note">${hasRates ? '记录不足两年，见下方明细。' : '暂无数据'}</p>`}
        ${hasRates ? sec('rates', '全部录用率记录', this.rateTables(d.rates)) : ''}</section>
      ${d.siblings.length > 1 ? `<section><h3>其他届次与轮次</h3><div class="chips siblings">${d.siblings.slice(0, 24).map((s) =>
        `<button type="button" class="chip" data-id="${esc(s.id)}" aria-pressed="${s.id === d.id}" ${s.round_label ? `data-tip="${esc(s.round_label)}"` : ''}>${s.year}${many(s.year) ? ` · ${s.round_index + 1}` : ''}</button>`).join('')}</div></section>` : ''}
      <section>${sec('info', '会议信息与数据来源', `<dl class="kv">
        <dt>研究领域</dt><dd>${text(d.field_name || d.sub)}</dd>
        <dt>等级</dt><dd>${['CCF ' + (d.ccf || '未列入'), d.core && 'CORE ' + d.core, d.thcpl && '清华 ' + d.thcpl].filter(Boolean).map(esc).join(' · ')}</dd>
        <dt>举办日期</dt><dd>${text(d.date_text)}</dd><dt>地点</dt><dd>${text(d.place)}</dd>
        <dt>原始时区</dt><dd>${esc(d.timezone || '未知')}${d.timezone === 'AoE' ? '（AoE 当天 23:59 = 北京时间次日 19:59）' : ''}</dd>
        <dt>CCFDDL</dt><dd>${this.link(d.sources.ccfddl_file, '查看来源文件')}</dd>
        <dt>OpenAccept</dt><dd>${d.sources.openaccept_pages.length ? d.sources.openaccept_pages.map((u) => this.link(u)).join('<br>') : text('')}</dd>
        <dt>最近采集</dt><dd>${d.collected_at ? esc(fmtBj(toMs(d.collected_at), true)) : text('')}</dd></dl>
        <p class="note">手动修订保存在本地，优先于采集值和估算值，更新数据不会覆盖。</p>`)}</section>`;
    $('drawerBody').scrollTop = keepScroll;
    Planner.renderPlanSection(d.id);
  },

  // ---------------------------------------------------------------- manual date edits
  editForm(kind) {
    const d = state.detail.dates[kind];
    const ms = toMs(d.v);
    const p = ms != null ? bjParts(ms) : null;
    const dateOnly = ms != null ? d.p === 'date' : kind === 'notification';
    return `<li class="edit-row"><div class="edit-form">
      <input type="date" class="e-date" value="${p ? p.date : ''}" aria-label="日期">
      <input type="time" class="e-time" value="${p && !dateOnly ? p.time : '23:59'}" aria-label="时刻"${dateOnly ? ' disabled' : ''}>
      <label class="check"><input type="checkbox" class="e-dateonly"${dateOnly ? ' checked' : ''}> 仅日期</label>
      <button type="button" class="btn btn-sm" data-save="${kind}">保存</button>
      <button type="button" class="btn btn-quiet btn-sm" data-cancel="1">取消</button></div></li>`;
  },
  async saveManual(kind, value, precision) {
    const { id, title, year } = state.detail;
    let refs = [];
    try { refs = (await api('date/impact?opp=' + encodeURIComponent(id))).references; } catch (e) { /* show without impact */ }
    const what = `${title} ${year} ${KIND_LABEL[kind]}`;
    const used = refs.map((r) => `· ${r.paper}${r.plans.length ? '：' + r.plans.join('、') : '（候选）'}`).join('\n');
    const ok = await ask({
      title: value ? `修订${KIND_LABEL[kind]}？` : `恢复${KIND_LABEL[kind]}的采集值？`,
      text: (value ? `${what} 改为 ${fmtBj(toMs(value), precision !== 'date')}（北京时间）。` : `${what} 将改回最新的公布值或估算值。`)
        + (used ? `\n\n以下论文会同步更新：\n${used}` : ''),
      ok: value ? '保存修订' : '恢复',
    });
    if (!ok) return;
    try { await post('date/manual', { opportunity_id: id, kind, value, precision }); } catch (e) { toast('保存失败：' + e.message, { ms: 6000 }); return; }
    await loadItems();
    await Planner.refresh();
    this.open(id);
    toast(value ? '已保存修订' : '已恢复采集值');
  },
  onClick(e) {
    const sib = e.target.closest('.siblings button[data-id]');
    if (sib) { this.open(sib.dataset.id); return; }
    const edit = e.target.closest('button[data-edit]');
    if (edit) {
      document.querySelectorAll('#drawerBody .edit-row').forEach((r) => r.remove());
      edit.closest('li').insertAdjacentHTML('afterend', this.editForm(edit.dataset.edit));
      document.querySelector('#drawerBody .e-date').focus();
      return;
    }
    if (e.target.closest('button[data-cancel]')) { e.target.closest('.edit-row').remove(); return; }
    const restore = e.target.closest('button[data-restore]');
    if (restore) { this.saveManual(restore.dataset.restore, null, null); return; }
    const save = e.target.closest('button[data-save]');
    if (!save) return;
    const row = save.closest('.edit-row');
    const day = bjDayRange(row.querySelector('.e-date').value);
    if (!day) { toast('请先填写日期'); return; }
    const dateOnly = row.querySelector('.e-dateonly').checked;
    let ms = day[1] - 999; // 23:59:59 Beijing
    if (!dateOnly) {
      const m = /^(\d{2}):(\d{2})$/.exec(row.querySelector('.e-time').value || '');
      if (!m) { toast('请先填写时刻'); return; }
      ms = day[0] + (Number(m[1]) * 60 + Number(m[2])) * 60000;
    }
    this.saveManual(save.dataset.save, toIso(ms), dateOnly ? 'date' : 'datetime');
  },
  bind() {
    $('btnCloseDrawer').addEventListener('click', () => this.close());
    $('drawerBody').addEventListener('click', (e) => this.onClick(e));
    $('drawerBody').addEventListener('change', (e) => {
      if (e.target.classList.contains('e-dateonly')) e.target.closest('.edit-form').querySelector('.e-time').disabled = e.target.checked;
    });
  },
};
