'use strict';
// Boot, data loading, source status and updates, settings, theme and layout.

async function refreshStatus() {
  const st = await api('status');
  state.nowMs = toMs(st.now) || Date.now();
  state.settings = st.settings;
  state.fields = st.fields;
  const names = { ccfddl: 'CCFDDL', openaccept: 'OpenAccept' };
  const lines = [];
  let bad = false;
  for (const key of Object.keys(names)) {
    const s = st.sources[key];
    if (s && s.last_error) bad = true;
    lines.push(`${names[key]}：${s && s.last_success ? '更新于 ' + fmtBj(toMs(s.last_success), true) : '尚未采集'}${s && s.last_error ? '\n　最近一次失败：' + s.last_error : ''}`);
  }
  const main = st.sources.ccfddl && toMs(st.sources.ccfddl.last_success);
  const age = main ? -daysUntil(main) : null;
  const running = !!(st.update && st.update.running);
  const el = $('sourceInfo');
  el.className = 'data-state' + (running ? ' busy' : bad || age == null || age > 7 ? ' stale' : '');
  el.textContent = running ? '正在更新数据…' : age == null ? '尚未采集数据' : `会议数据：${age === 0 ? '今天更新' : age + ' 天前更新'}${bad ? '，最近一次更新有错误' : ''}`;
  el.dataset.tip = lines.join('\n');
  $('btnUpdate').disabled = running;
  return st;
}

async function loadItems() {
  const data = await api('opportunities');
  state.nowMs = toMs(data.now) || Date.now();
  state.items = data.items;
  state.items.forEach(derive);
  state.itemsById = new Map(state.items.map((it) => [it.id, it]));
}

function pollWhileRunning(wasRunning) {
  clearTimeout(state.pollTimer);
  state.pollTimer = setTimeout(async () => {
    try {
      const st = await refreshStatus();
      if (st.update.running) { pollWhileRunning(true); return; }
      if (wasRunning) {
        await loadItems();
        await Planner.refresh();
        refreshChanges();
        toast('会议数据已更新');
      }
    } catch (e) {
      $('sourceInfo').className = 'data-state stale';
      $('sourceInfo').textContent = '无法连接本地服务，请确认 run.py 仍在运行';
    }
  }, 2000);
}

async function triggerUpdate() {
  $('btnUpdate').disabled = true;
  try { await post('update'); } catch (e) { toast('更新请求失败：' + e.message); }
  await refreshStatus().catch(() => {});
  pollWhileRunning(true);
}

async function refreshChanges() {
  let data;
  try { data = await api('changes'); } catch (e) { return; }
  state.changes = data;
  const recent = data.at && state.nowMs - toMs(data.at) < 7 * DAY_MS && data.items.length;
  $('btnChanges').hidden = !recent;
  if (recent) $('btnChanges').textContent = `日期变化（${data.items.length}）`;
}

function openChanges() {
  const data = state.changes;
  if (!data) return;
  const val = (v, st) => (v ? esc(fmtBj(toMs(v), true)) : `<span class="muted">${esc(SOURCE_STATUS_LABEL[st] || st || '无')}</span>`);
  $('changesMeta').textContent = `更新时间 ${fmtBj(toMs(data.at), true)}（北京时间）。只列出来源数据的变化，手动修订不受影响。`;
  $('changesBody').innerHTML = `<table class="mini"><thead><tr><th>会议</th><th>节点</th><th>原值</th><th>新值</th></tr></thead><tbody>${
    data.items.map((c) => `<tr><td><button type="button" class="link-btn" data-open="${esc(c.opportunity_id)}">${esc(c.title || c.opportunity_id)} ${esc(c.year || '')}</button></td>
      <td>${esc(KIND_LABEL[c.kind] || c.kind)}</td><td>${val(c.old_utc, c.old_status)}</td><td>${val(c.new_utc, c.new_status)}</td></tr>`).join('')}</tbody></table>`;
  $('changesDialog').showModal();
}

async function saveSettings() {
  const range = bjDayRange($('sDdl').value);
  const hours = Number($('sInterval').value);
  if (!range || !(hours >= 1)) return;
  await post('settings', { default_ddl: toIso(range[1] - 999), update_interval_hours: hours }, 'PUT');
  await refreshStatus();
  toast('设置已保存');
}

// ------------------------------------------------------------------ theme & layout
function bindShell() {
  const names = { '': '自动', light: '浅色', dark: '深色' };
  const root = document.documentElement;
  const showTheme = () => { $('btnTheme').textContent = '主题：' + names[root.dataset.theme || '']; };
  showTheme();
  $('btnTheme').addEventListener('click', () => {
    const next = { '': 'light', light: 'dark', dark: '' }[root.dataset.theme || ''];
    if (next) root.dataset.theme = next; else delete root.dataset.theme;
    try { if (next) localStorage.setItem('planner.theme', next); else localStorage.removeItem('planner.theme'); } catch (e) { /* ignore */ }
    showTheme();
  });

  const side = (open) => { $('sidebar').classList.toggle('closed', !open); };
  side(prefs.get('sidebar', innerWidth >= 1100));
  $('btnSidebar').addEventListener('click', () => {
    const open = $('sidebar').classList.contains('closed');
    side(open);
    prefs.set('sidebar', open);
  });

  // Timeline / library split
  const ws = $('workspace');
  const setSplit = (px) => {
    const h = Math.round(Math.min(Math.max(px, 220), Math.max(260, ws.clientHeight - 300)));
    ws.style.setProperty('--tl-h', h + 'px');
    return h;
  };
  const saved = prefs.get('split', null);
  if (saved) setSplit(saved);
  const sp = $('splitter');
  sp.addEventListener('pointerdown', (e) => {
    e.preventDefault();
    sp.setPointerCapture(e.pointerId);
    const h0 = $('timelinePanel').offsetHeight;
    const move = (ev) => prefs.set('split', setSplit(h0 + ev.clientY - e.clientY));
    sp.addEventListener('pointermove', move);
    sp.addEventListener('lostpointercapture', () => sp.removeEventListener('pointermove', move), { once: true });
  });
  sp.addEventListener('keydown', (e) => {
    const d = { ArrowUp: -24, ArrowDown: 24 }[e.key];
    if (d) { e.preventDefault(); prefs.set('split', setSplit($('timelinePanel').offsetHeight + d)); }
  });

  // Popovers close on outside click, and menus close after a choice.
  document.addEventListener('click', (e) => {
    document.querySelectorAll('details.pop[open]').forEach((d) => {
      if (!d.contains(e.target) || e.target.closest('.menu button')) d.open = false;
    });
  }, true);
  document.addEventListener('keydown', (e) => {
    if (document.querySelector('dialog[open]')) return;
    if (e.key === 'Escape') {
      const pop = document.querySelector('details.pop[open]');
      if (pop) pop.open = false; else if (!$('drawer').hidden) Drawer.close();
    } else if (e.key === '/' && !e.target.matches('input, select, textarea')) {
      e.preventDefault();
      $('fSearch').focus();
    }
  });
}

async function boot() {
  bindTips();
  bindShell();
  Explorer.init();
  Drawer.bind();
  $('btnUpdate').addEventListener('click', triggerUpdate);
  $('btnChanges').addEventListener('click', openChanges);
  $('changesBody').addEventListener('click', (e) => {
    const b = e.target.closest('button[data-open]');
    if (b) { $('changesDialog').close(); Drawer.open(b.dataset.open); }
  });
  $('btnSettings').addEventListener('click', () => {
    const s = state.settings || {};
    $('sDdl').value = s.default_ddl ? fmtBj(toMs(s.default_ddl)) : '';
    $('sInterval').value = s.update_interval_hours || 24;
    $('settingsDialog').showModal();
  });
  $('settingsForm').addEventListener('submit', (e) => {
    if (e.submitter && e.submitter.value === 'save') saveSettings().catch((err) => toast('保存失败：' + err.message));
  });
  try {
    const [st] = await Promise.all([refreshStatus(), loadItems()]);
    await Planner.init();
    refreshChanges();
    if (st.update.running) pollWhileRunning(true);
  } catch (e) {
    $('sourceInfo').className = 'data-state stale';
    $('sourceInfo').textContent = '无法连接本地服务：' + e.message;
  }
}

document.addEventListener('DOMContentLoaded', boot);
