const $ = (s, el = document) => el.querySelector(s);
const state = {
  month: null,          // "YYYY-MM"
  day: null,            // "YYYY-MM-DD"
  status: null,
  pos: null,            // 현재 열린 포지션 상세
  interval: '15m',
  chart: null,
  rating: 0,
  trader: '',           // 열린 포지션의 매매자
  traderFilter: localStorage.getItem('traderFilter') || '',
  accountFilter: localStorage.getItem('accountFilter') ?? '*',
};
const TRADER_NONE = '__none__';
const multi = () => (state.status?.traders || []).length > 1;
const multiAcc = () => (state.status?.accounts || []).length > 1;
const tq = () => [
  state.traderFilter && multi() ? `trader=${encodeURIComponent(state.traderFilter)}` : '',
  multiAcc() && state.accountFilter !== '*' ? `account=${encodeURIComponent(state.accountFilter)}` : '',
].filter(Boolean).join('&');
const accTag = (p) => (multiAcc() && p.account_name ? `<span class="acct">${esc(p.account_name)}</span>` : '');

// ---------- 유틸 ----------
async function api(path, opts = {}) {
  const res = await fetch(path, {
    headers: { 'Content-Type': 'application/json' },
    ...opts,
    body: opts.body !== undefined ? JSON.stringify(opts.body) : undefined,
  });
  if (res.status === 401 && path !== '/api/settings/password') { location.href = '/login'; throw new Error('로그인이 필요합니다'); }
  if (!res.ok) {
    let msg = res.statusText;
    try { msg = (await res.json()).detail || msg; } catch {}
    throw new Error(msg);
  }
  const ct = res.headers.get('content-type') || '';
  return ct.includes('json') ? res.json() : res.text();
}
const pad = (n) => String(n).padStart(2, '0');
const ymd = (d) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
// 시간은 서버 설정 시간대(기본 Asia/Seoul)로 표시 — 캘린더 날짜 묶음과 맞추기 위해
let fmt = null;
function tzParts(ts) {
  if (!fmt) fmt = new Intl.DateTimeFormat('en-US', { timeZone: state.status?.timezone || undefined, hourCycle: 'h23',
    year: 'numeric', month: 'numeric', day: 'numeric', hour: 'numeric', minute: 'numeric', second: 'numeric' });
  const o = {};
  for (const p of fmt.formatToParts(new Date(ts * 1000))) o[p.type] = Number(p.value);
  return o;
}
const hm = (ts) => { const p = tzParts(ts); return `${pad(p.hour)}:${pad(p.minute)}`; };
const mdhm = (ts) => { const p = tzParts(ts); return `${p.month}/${p.day} ${pad(p.hour)}:${pad(p.minute)}`; };
const todayKey = () => { const p = tzParts(Date.now() / 1000); return `${p.year}-${pad(p.month)}-${pad(p.day)}`; };
const cls = (v) => (v > 0 ? 'up' : v < 0 ? 'down' : 'muted');
const signed = (v, digits = 2) => (v > 0 ? '+' : '') + v.toLocaleString('ko-KR', { minimumFractionDigits: digits, maximumFractionDigits: digits });
const short = (v) => { const a = Math.abs(v); const t = a >= 1000 ? (a / 1000).toFixed(1) + 'k' : a >= 100 ? a.toFixed(0) : a.toFixed(1); return (v > 0 ? '+' : v < 0 ? '-' : '') + t; };
const arrow = (v) => (v > 0 ? '▲ ' : v < 0 ? '▼ ' : '');  // 색만으로 구분하지 않도록
const pct = (v) => (v === null || v === undefined ? '' : signed(v, 2) + '%');
const price = (v) => v >= 1000 ? v.toLocaleString('ko-KR', { maximumFractionDigits: 2 }) : v >= 1 ? v.toFixed(4).replace(/0+$/, '').replace(/\.$/, '') : v.toPrecision(5);
const sideKo = (s) => (s === 'long' ? '롱' : '숏');
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
function duration(sec) {
  const m = Math.round(sec / 60);
  if (m < 60) return `${m}분`;
  const h = Math.floor(m / 60);
  if (h < 48) return `${h}시간 ${m % 60}분`;
  return `${Math.floor(h / 24)}일 ${h % 24}시간`;
}
function toast(msg, error = false) {
  const t = $('#toast');
  t.textContent = msg;
  t.className = 'toast' + (error ? ' error' : '');
  t.hidden = false;
  clearTimeout(toast._t);
  toast._t = setTimeout(() => (t.hidden = true), error ? 6000 : 2500);
}
function cssVar(name) { return getComputedStyle(document.body).getPropertyValue(name).trim(); }

// 아주 작은 마크다운 렌더러 (리뷰 표시용)
function md(src) {
  const lines = esc(src).split('\n');
  let html = '', list = null;
  const inline = (s) => s.replace(/\*\*(.+?)\*\*/g, '<b>$1</b>').replace(/`(.+?)`/g, '<code>$1</code>');
  const close = () => { if (list) { html += `</${list}>`; list = null; } };
  for (const raw of lines) {
    const l = raw.trimEnd();
    let m;
    if ((m = l.match(/^#{1,4}\s+(.*)/))) { close(); html += `<h3>${inline(m[1])}</h3>`; }
    else if ((m = l.match(/^\s*[-*]\s+(.*)/))) { if (list !== 'ul') { close(); html += '<ul>'; list = 'ul'; } html += `<li>${inline(m[1])}</li>`; }
    else if ((m = l.match(/^\s*\d+[.)]\s+(.*)/))) { if (list !== 'ol') { close(); html += '<ol>'; list = 'ol'; } html += `<li>${inline(m[1])}</li>`; }
    else if (!l.trim()) { close(); }
    else { close(); html += `<p>${inline(l)}</p>`; }
  }
  close();
  return html;
}

// ---------- 상태 / 상단 ----------
async function loadStatus() {
  state.status = await api('/api/status');
  const s = state.status;
  const last = s.last_sync ? `동기화 ${mdhm(s.last_sync)}` : '아직 동기화 안 함';
  const auto = s.auto_sync_minutes ? ` · 자동 ${s.auto_sync_minutes >= 60 ? s.auto_sync_minutes / 60 + '시간' : s.auto_sync_minutes + '분'}마다` : '';
  const autoErr = s.auto_sync?.last_error ? ' · ⚠ 자동 동기화 오류' : '';
  $('#status-line').textContent = `포지션 ${s.positions}건 · ${last}${auto}${autoErr}`;
  $('#status-line').title = s.auto_sync?.last_error || '';
  $('#review-hint').textContent = s.has_claude
    ? `리뷰 생성 시 ${s.model} 를 사용합니다 (1건당 대략 0.05~0.1달러).`
    : 'Claude API 키가 없어서 리뷰 생성 버튼은 꺼져 있습니다. "프롬프트 복사" → claude.ai 대화창에 붙여넣기 → 받은 리뷰를 아래에 붙여넣어 저장하세요.';
  $('#btn-review').disabled = !s.has_claude;
  document.body.classList.toggle('member', !s.me.owner);
  if (!multi() || (state.traderFilter && state.traderFilter !== TRADER_NONE && !s.traders.includes(state.traderFilter))) state.traderFilter = '';
  if (!multiAcc() || (state.accountFilter !== '*' && !s.accounts.some((a) => a.id === state.accountFilter))) state.accountFilter = '*';
  renderTraderFilter();
  renderAccountFilter();
  if (s.sync_errors?.length) $('#status-line').textContent += ' · ⚠ 실패한 계정 ' + s.sync_errors.length;
  if (s.has_claude) loadUsage();
}
function renderAccountFilter() {
  const box = $('#account-filter');
  box.hidden = !multiAcc();
  if (!multiAcc()) return;
  const opts = [['*', '모든 계정'], ...state.status.accounts.map((a) => [a.id, a.name])];
  box.innerHTML = opts.map(([v, label]) => `<button type="button" data-v="${esc(v)}" class="${v === state.accountFilter ? 'active' : ''}" aria-pressed="${v === state.accountFilter}">${esc(label)}</button>`).join('');
}
$('#account-filter').addEventListener('click', async (e) => {
  const v = e.target.closest('button')?.dataset.v;
  if (v === undefined) return;
  state.accountFilter = v;
  localStorage.setItem('accountFilter', v);
  renderAccountFilter();
  const day = state.day;
  await loadMonth(state.month);
  if (day) await loadDay(day);
});

function renderTraderFilter() {
  const box = $('#trader-filter');
  box.hidden = !multi();
  if (!multi()) return;
  const opts = [['', '전체'], ...state.status.traders.map((n) => [n, n]), [TRADER_NONE, '미지정']];
  box.innerHTML = opts.map(([v, label]) => `<button type="button" data-v="${esc(v)}" class="${v === state.traderFilter ? 'active' : ''}">${esc(label)}</button>`).join('');
}
$('#trader-filter').addEventListener('click', async (e) => {
  const v = e.target.closest('button')?.dataset.v;
  if (v === undefined) return;
  state.traderFilter = v;
  localStorage.setItem('traderFilter', v);
  renderTraderFilter();
  const day = state.day;
  await loadMonth(state.month);
  if (day) await loadDay(day);
});

const usd = (v) => '$' + (v >= 10 ? (v ?? 0).toFixed(1).replace(/\.0$/, '') : (v ?? 0).toFixed(2));
async function loadUsage() {
  const u = state.usage = await api('/api/usage');
  const b = $('#btn-usage');
  b.hidden = false;
  const ratio = u.budget_usd ? u.cost_usd / u.budget_usd : 0;
  b.innerHTML = `<span class="usage-label">리뷰 비용 </span>${usd(u.cost_usd)}<span class="muted"> / ${usd(u.budget_usd)}</span>`;
  b.classList.toggle('warn', ratio >= 0.8);
  const left = Math.max(0, u.budget_usd - u.cost_usd);
  const est = u.avg_usd ? Math.floor(left / u.avg_usd) : null;
  $('#review-hint').textContent = `리뷰 생성 시 ${state.status.model} 를 사용합니다. 이번 달 ${u.reviews}건 · ${usd(u.cost_usd)} 사용`
    + (u.avg_usd ? ` · 건당 평균 ${usd(u.avg_usd)} · 예산 안에서 약 ${est}건 더 가능` : ' (1건당 대략 $0.05~0.1)');
}

// ---------- 캘린더 ----------
async function loadMonth(month) {
  state.month = month;
  const [y, m] = month.split('-').map(Number);
  $('#month-title').textContent = `${y}년 ${m}월`;
  const data = await api(`/api/calendar?month=${month}${tq() ? '&' + tq() : ''}`);
  const s = data.summary;
  $('#month-summary').innerHTML = `
    <div><div class="k">월 손익 (USDT)</div><div class="v ${cls(s.pnl)}">${signed(s.pnl)}</div></div>
    <div><div class="k">월 수익률</div><div class="v ${cls(s.pnl)}">${s.pct === null ? '–' : (s.pct_estimated ? '≈' : '') + pct(s.pct)}</div></div>
    <div><div class="k">매매 수</div><div class="v">${s.trades}</div></div>
    <div><div class="k">승률</div><div class="v">${s.win_rate === null ? '–' : s.win_rate.toFixed(0) + '%'}</div></div>
    <div><div class="k">수익일 / 손실일</div><div class="v"><span class="up">${s.green_days}</span> / <span class="down">${s.red_days}</span></div></div>`;

  const grid = $('#calendar');
  grid.innerHTML = '';
  const first = new Date(y, m - 1, 1);
  const lead = (first.getDay() + 6) % 7; // 월요일 시작
  const nDays = new Date(y, m, 0).getDate();
  const today = todayKey();
  let col = 0, week = { pnl: 0, n: 0 };
  const flushWeek = () => {
    const w = document.createElement('div');
    w.className = 'week ' + (week.n ? cls(week.pnl) : '');
    w.innerHTML = week.n ? `<span class="wpnl">${short(week.pnl)}</span><span class="wcnt">${week.n}건</span>` : '';
    w.setAttribute('aria-label', week.n ? `이번 주 합계 ${signed(week.pnl)} USDT, 매매 ${week.n}건` : '이번 주 매매 없음');
    grid.appendChild(w);
    week = { pnl: 0, n: 0 }; col = 0;
  };
  const add = (el) => { grid.appendChild(el); if (++col === 7) flushWeek(); };
  for (let i = 0; i < lead; i++) { const b = document.createElement('div'); b.className = 'day blank'; b.setAttribute('aria-hidden', 'true'); add(b); }
  for (let d = 1; d <= nDays; d++) {
    const key = `${month}-${pad(d)}`;
    const e = data.days[key];
    const el = document.createElement(e ? 'button' : 'div');
    el.className = 'day' + (key === today ? ' today' : '') + (key === state.day ? ' selected' : '');
    el.dataset.day = key;
    el.innerHTML = `<span class="d" aria-hidden="true">${d}</span>`;
    if (e) {
      week.pnl += e.pnl; week.n += e.count;
      if (e.unwritten) el.insertAdjacentHTML('beforeend', `<span class="todo" aria-hidden="true"></span>`);
      el.classList.add('has', e.pnl > 0 ? 'pos' : e.pnl < 0 ? 'neg' : 'flat');
      el.setAttribute('aria-label', `${m}월 ${d}일, ${e.pnl >= 0 ? '수익' : '손실'} ${Math.abs(e.pnl).toFixed(2)} USDT`
        + (e.pct != null ? `, ${e.pct.toFixed(2)}%` : '') + `, 매매 ${e.count}건 ${e.wins}승`
        + (e.unwritten ? `, 일지 미작성 ${e.unwritten}건` : '') + (e.symbols.length ? `, ${e.symbols.join(', ')}` : ''));
      el.innerHTML += `
        <span class="cnt" aria-hidden="true">${e.count}건 · ${e.wins}승</span>
        <span class="pnl ${cls(e.pnl)}" aria-hidden="true"><span class="full">${signed(e.pnl)}</span><span class="short">${short(e.pnl)}</span></span>
        ${e.pct === null ? '' : `<span class="pct ${cls(e.pnl)}" aria-hidden="true"><span class="full">${e.pct_estimated ? '≈' : ''}${pct(e.pct)}</span><span class="short">${signed(e.pct, Math.abs(e.pct) >= 10 ? 0 : Math.abs(e.pct) >= 1 ? 1 : 2)}%</span></span>`}`;
      el.addEventListener('click', () => selectDay(key));
    } else {
      el.setAttribute('aria-label', `${m}월 ${d}일, 매매 없음`);
    }
    add(el);
  }
  if (col) { while (col < 7) { const b = document.createElement('div'); b.className = 'day blank'; b.setAttribute('aria-hidden', 'true'); grid.appendChild(b); col++; } flushWeek(); }
}

function shiftMonth(delta) {
  const [y, m] = state.month.split('-').map(Number);
  const d = new Date(y, m - 1 + delta, 1);
  location.hash = `#/${d.getFullYear()}-${pad(d.getMonth() + 1)}`;
}

// ---------- 날짜별 매매 ----------
async function selectDay(day) {
  location.hash = `#/${day}`;
}

async function loadDay(day) {
  state.day = day;
  document.querySelectorAll('.day.selected').forEach((el) => el.classList.remove('selected'));
  document.querySelector(`.day[data-day="${day}"]`)?.classList.add('selected');
  const data = await api(`/api/day/${day}${tq() ? '?' + tq() : ''}`);
  const panel = $('#day-panel');
  if (window.matchMedia('(max-width: 960px)').matches) requestAnimationFrame(() => panel.scrollIntoView({ behavior: 'smooth', block: 'start' }));
  const total = data.positions.reduce((a, p) => a + p.pnl, 0);
  const [, m, d] = day.split('-');
  panel.innerHTML = `<h2><span>${Number(m)}월 ${Number(d)}일 매매</span><span class="${cls(total)}">${signed(total)} USDT</span></h2>`;
  if (!data.positions.length) {
    panel.innerHTML += '<div class="empty">이 날 청산된 포지션이 없습니다.</div>';
    return;
  }
  for (const p of data.positions) {
    const b = document.createElement('button');
    b.className = 'trade';
    b.setAttribute('aria-label', `${p.symbol} ${sideKo(p.side)}${p.trader ? ', ' + p.trader : ''}${multiAcc() && p.account_name ? ', ' + p.account_name + ' 계정' : ''}, ${hm(p.open_time)}부터 ${hm(p.close_time)}까지, ${p.pnl >= 0 ? '수익' : '손실'} ${Math.abs(p.pnl).toFixed(2)} USDT${p.has_journal ? '' : ', 일지 미작성'}`);
    b.innerHTML = `
      <div><span class="name">${esc(p.symbol)}</span><span class="side ${p.side}">${sideKo(p.side)}</span>${multi() && p.trader ? `<span class="who">${esc(p.trader)}</span>` : ''}${accTag(p)}</div>
      <div class="pnl ${cls(p.pnl)}">${arrow(p.pnl)}${signed(p.pnl)} <span class="small">USDT</span></div>
      <div class="meta">${hm(p.open_time)} → ${hm(p.close_time)} · ${duration(p.close_time - p.open_time)} · ${price(p.entry_price)} → ${price(p.exit_price)}</div>
      <div class="badges"><span class="${cls(p.move_pct)}">${pct(p.move_pct)}</span>
        <span class="badge ${p.has_journal ? 'on' : ''}">일지</span><span class="badge ${p.has_review ? 'on' : ''}">리뷰</span></div>
      ${multi() && !p.trader ? `<div class="quick-who"><span class="muted small">누가?</span>${state.status.traders.map((n) => `<span role="button" tabindex="0" class="chip" data-n="${esc(n)}">${esc(n)}</span>`).join('')}</div>` : ''}`;
    b.addEventListener('click', async (e) => {
      const chip = e.target.closest('.chip');
      if (chip) {  // 목록에서 바로 매매자 지정
        e.stopPropagation();
        try {
          await api(`/api/position/${encodeURIComponent(p.id)}/trader`, { method: 'PUT', body: { trader: chip.dataset.n } });
          toast(`${p.symbol} ${sideKo(p.side)} → ${chip.dataset.n}`);
          await loadDay(day);
        } catch (err) { toast(err.message, true); }
        return;
      }
      location.hash = `#/${day}/${encodeURIComponent(p.id)}`;
    });
    panel.appendChild(b);
  }
}

// ---------- 포지션 상세 ----------
async function openPosition(pid) {
  const data = await api(`/api/position/${encodeURIComponent(pid)}`);
  state.pos = data;
  const p = data.position;
  $('#pos-title').innerHTML = `${esc(p.symbol)} <span class="side ${p.side}">${sideKo(p.side)}</span>${multi() && data.journal?.trader ? `<span class="who">${esc(data.journal.trader)}</span>` : ''}${accTag(p)}
    <span class="muted">${mdhm(p.open_time)} → ${mdhm(p.close_time)}</span>`;
  $('#pos-pnl').innerHTML = `<div class="${cls(p.pnl)}">${arrow(p.pnl)}${signed(p.pnl)} <span class="small">USDT</span></div>`;
  const stat = (k, v, c = '') => `<div class="stat"><div class="k">${k}</div><div class="v ${c}">${v}</div></div>`;
  $('#pos-stats').innerHTML = [
    stat('평단가', price(p.entry_price)),
    stat('평균 청산가', price(p.exit_price)),
    stat('가격 변동', arrow(p.move_pct) + pct(p.move_pct), cls(p.move_pct)),
    stat('최대 규모', `${p.max_size.toLocaleString()}계약<br><span class="muted small">${p.notional.toLocaleString('ko-KR', { maximumFractionDigits: 0 })} USDT</span>`),
    stat('보유 시간', duration(p.close_time - p.open_time)),
    stat('수수료 / 펀딩', `${signed(p.pnl_fee, 2)} / ${signed(p.pnl_fund, 2)}`),
  ].join('');
  {
    const pr = data.protect, j0 = data.journal || {};
    const sl = j0.sl_price || pr?.sl, tp = j0.tp_price || pr?.tp;
    const how = pr?.sl_hit ? '<span class="hit">손절 체결</span>' : pr?.tp_hit ? '<span class="hit tp">익절 체결</span>' : '';
    $('#pos-stats').insertAdjacentHTML('beforeend',
      stat('손절가', sl ? price(sl) + (pr?.sl_hit && !j0.sl_price ? ' <span class="hit">체결</span>' : '') : '<span class="muted">없음</span>')
      + stat('익절가', tp ? price(tp) + (pr?.tp_hit && !j0.tp_price ? ' <span class="hit tp">체결</span>' : '') : '<span class="muted">없음</span>')
      + stat('청산 방식', how || '<span class="muted">직접 청산</span>'));
  }

  // 일지
  const j = data.journal || {};
  const form = $('#journal-form');
  for (const k of ['reason', 'setup', 'plan', 'emotion', 'reflection', 'tags']) form.elements[k].value = j[k] || '';
  for (const k of ['sl_price', 'tp_price']) form.elements[k].value = j[k] ? String(j[k]) : '';
  const pr = data.protect;
  form.elements.sl_price.placeholder = pr?.sl ? `게이트 주문 ${price(pr.sl)}` : '예: 640.5';
  form.elements.tp_price.placeholder = pr?.tp ? `게이트 주문 ${price(pr.tp)}` : '예: 680';
  const moved = pr?.detail?.sl_history?.length > 1 ? ` · 손절가를 ${pr.detail.sl_history.length - 1}번 옮김 (${pr.detail.sl_history.map(price).join(' → ')})` : '';
  $('#protect-note').textContent = pr
    ? `게이트에 걸어 둔 주문에서 찾았어요${pr.sl_hit ? ' — 손절 주문이 체결돼서 청산됨' : pr.tp_hit ? ' — 익절 주문이 체결돼서 청산됨' : ''}${moved}. 칸에 적으면 그 값으로 그려요.`
    : '게이트에 걸어 둔 손절/익절 주문이 없으면, 정해 둔 가격을 적어 두세요. 차트에 선으로 그려지고 리뷰에도 들어가요.';
  setRating(j.rating || 0);
  setTrader(j.trader || '');
  state.dirty = false;
  $('#save-state').textContent = j.updated_at && (j.reason || j.reflection || j.plan) ? `저장됨 ${mdhm(j.updated_at)}` : '';
  renderFills();
  renderReviews();
  $('#manual-review-text').value = '';
  $('#manual-review').open = false;
  const job = data.review_job;
  setReviewBusy(job?.status === 'running');
  if (job?.status === 'running') { reviewJobs.set(pid, job); pollJobs(); }

  const wasOpen = !$('#drawer').hidden;
  if (!wasOpen) state.opener = document.activeElement;
  $('#drawer').hidden = false;
  $('#drawer-backdrop').hidden = false;
  $('#drawer-body').scrollTop = 0;
  document.body.style.overflow = 'hidden';
  drawChart(state.interval);
  if (!wasOpen) $('#drawer-close').focus({ preventScroll: true });
}

// 손절/익절: 일지에 적은 값이 있으면 그걸, 없으면 게이트 주문에서 찾은 값
function protectLevels() {
  const f = $('#journal-form').elements, pr = state.pos?.protect || {};
  const n = (v) => { const x = parseFloat(String(v || '').replace(/,/g, '')); return x > 0 ? x : null; };
  const sl = n(f.sl_price.value), tp = n(f.tp_price.value);
  return {
    sl: sl ?? pr.sl ?? null, tp: tp ?? pr.tp ?? null,
    slSrc: sl ? '적은 값' : pr.sl ? '게이트 주문' : '', tpSrc: tp ? '적은 값' : pr.tp ? '게이트 주문' : '',
    slHit: !sl && !!pr.sl_hit, tpHit: !tp && !!pr.tp_hit,
  };
}

function closeDrawer() {
  $('#drawer').hidden = true;
  $('#drawer-backdrop').hidden = true;
  $('#drawer').style.transform = '';
  $('#drawer').style.transition = '';
  document.body.style.overflow = '';
  if (state.chart) { state.chart.remove(); state.chart = null; }
  state.pos = null;
  // 포커스를 열었던 자리로 돌려놓기 (화면 읽기/키보드 사용자)
  const back = state.opener;
  state.opener = null;
  if (back && document.contains(back)) back.focus({ preventScroll: true });
}

function renderFills() {
  const p = state.pos.position, fills = state.pos.fills;
  const box = $('#fills');
  box.hidden = !fills.length;
  if (!fills.length) return;
  // 1분 안에 같은 방향으로 연달아 체결된 건은 한 줄로 (주문 하나가 여러 번 나눠 체결된 경우)
  const rows = [];
  for (const f of fills) {
    const buy = f.size > 0, last = rows[rows.length - 1];
    if (last && last.buy === buy && f.t - last.t1 <= 60) {
      last.t1 = f.t; last.n += 1; last.qty += Math.abs(f.size); last.notional += Math.abs(f.size) * f.price;
    } else rows.push({ t0: f.t, t1: f.t, buy, n: 1, qty: Math.abs(f.size), notional: Math.abs(f.size) * f.price });
  }
  $('#fills-summary').textContent = `체결 내역 (${fills.length}건 → ${rows.length}줄)`;
  $('#fills-body').innerHTML = rows.map((r) => {
    const opening = (p.side === 'long') === r.buy;
    return `<tr><td>${mdhm(r.t0)}</td><td class="${r.buy ? 'up' : 'down'}">${opening ? '진입' : '청산'} ${r.buy ? '매수' : '매도'}</td>
      <td class="num">${r.qty.toLocaleString()}</td><td class="num">${price(r.notional / r.qty)}</td><td class="muted">${r.n > 1 ? r.n + '건' : ''}</td></tr>`;
  }).join('');
}

function renderReviews() {
  const box = $('#reviews');
  const list = state.pos.reviews;
  box.innerHTML = list.length ? '' : '<p class="muted small">아직 리뷰가 없습니다.</p>';
  for (const r of list) {
    box.insertAdjacentHTML('beforeend',
      `<div class="review"><div class="meta">${mdhm(r.created_at)} · ${esc(r.model || '')}${r.cost_usd != null
        ? ` · ${usd(r.cost_usd)} (입력 ${(r.input_tokens / 1000).toFixed(1)}k · 출력 ${(r.output_tokens / 1000).toFixed(1)}k 토큰)` : ''}</div>${md(r.content)}</div>`);
  }
}

function setTrader(name) {
  state.trader = name;
  const box = $('#trader-pick');
  box.hidden = !multi() && !state.status.me.owner;
  if (!multi()) {
    $('#trader-buttons').innerHTML = '';
    $('#trader-hint').textContent = '설정 → 같이 쓰는 사람에서 동생 계정을 추가하면 여기서 형/동생을 고를 수 있어요.';
    return;
  }
  $('#trader-buttons').innerHTML = state.status.traders.map((n) =>
    `<button type="button" data-n="${esc(n)}" class="${n === name ? 'active' : ''}">${esc(n)}</button>`).join('');
  $('#trader-hint').textContent = name ? '' : `안 고르면 저장할 때 '${state.status.me.name}'(으)로 기록돼요`;
}
$('#trader-buttons').addEventListener('click', async (e) => {
  const n = e.target.closest('button')?.dataset.n;
  if (!n || !state.pos) return;
  try {
    await api(`/api/position/${encodeURIComponent(state.pos.position.id)}/trader`, { method: 'PUT', body: { trader: n } });
    setTrader(n);
    toast(`${n}의 매매로 표시했어요`);
    if (state.day) loadDay(state.day);
  } catch (err) { toast(err.message, true); }
});

function setRating(n) {
  state.rating = n;
  const box = $('#rating');
  box.innerHTML = '<span class="muted small" style="margin-right:6px">내 점수</span>';
  for (let i = 1; i <= 5; i++) {
    const b = document.createElement('button');
    b.type = 'button';
    b.textContent = '★';
    b.className = i <= n ? 'on' : '';
    b.setAttribute('role', 'radio');
    b.setAttribute('aria-checked', String(i === n));
    b.setAttribute('aria-label', `${i}점`);
    b.addEventListener('click', () => { setRating(i === n ? 0 : i); markDirty(); });
    box.appendChild(b);
  }
}

// ---------- 차트 ----------
// 차트 라이브러리는 UTC로 그리므로, 설정 시간대만큼 밀어서 표시
const TZ_SHIFT = (ts) => { const p = tzParts(ts); return Math.round(Date.UTC(p.year, p.month - 1, p.day, p.hour, p.minute, p.second) / 1000); };

function drawChart(iv) {
  state.interval = iv;
  document.querySelectorAll('#chart-tabs button').forEach((b) => { b.classList.toggle('active', b.dataset.iv === iv); b.setAttribute('aria-pressed', String(b.dataset.iv === iv)); });
  $('#chart').setAttribute('aria-label', `${{ '7d': '주봉', '1d': '일봉', '15m': '15분봉', '5m': '5분봉', '1m': '1분봉' }[iv]} 차트. 평단가 ${price(state.pos.position.entry_price)}, 평균 청산가 ${price(state.pos.position.exit_price)}`);
  const el = $('#chart');
  if (state.chart) { state.chart.remove(); state.chart = null; }
  const rows = state.pos.candles[iv] || [];
  if (!rows.length) {
    const why = { '1m': '게이트는 1분봉을 최근 약 7일까지만 줘서, 그보다 오래된 포지션은 1분봉이 없어요.',
      '5m': '게이트는 5분봉을 최근 약 34일까지만 줘서, 그보다 오래된 포지션은 5분봉이 없어요.' }[iv]
      || '이 구간의 캔들 데이터가 없습니다.';
    el.innerHTML = `<div class="empty muted" style="padding:60px 20px;text-align:center">${why}</div>`;
    return;
  }
  el.innerHTML = '';

  const up = cssVar('--up'), down = cssVar('--down');
  const chart = LightweightCharts.createChart(el, {
    autoSize: true,
    layout: { background: { color: cssVar('--panel') }, textColor: '#9aa3b2', fontSize: 11 },
    grid: { vertLines: { color: '#222733' }, horzLines: { color: '#222733' } },
    rightPriceScale: { borderColor: '#2a2f3a' },
    timeScale: { borderColor: '#2a2f3a', timeVisible: !['1d', '7d'].includes(iv), secondsVisible: false, rightOffset: 6 },
    crosshair: { mode: LightweightCharts.CrosshairMode.Normal },
    localization: { locale: 'ko-KR' },
  });
  state.chart = chart;
  const lv = protectLevels();
  const pp = state.pos.position;
  const keep = [pp.entry_price, pp.exit_price, lv.sl, lv.tp].filter((v) => v > 0);
  const series = chart.addCandlestickSeries({
    upColor: up, downColor: down, borderUpColor: up, borderDownColor: down, wickUpColor: up, wickDownColor: down,
    // 손절/익절선이 화면 밖으로 나가지 않게 가격 축 범위에 포함
    autoscaleInfoProvider: (orig) => {
      const r = orig();
      if (!r || !r.priceRange) return r;
      return { ...r, priceRange: { minValue: Math.min(r.priceRange.minValue, ...keep), maxValue: Math.max(r.priceRange.maxValue, ...keep) } };
    },
  });
  series.setData(rows.map((r) => ({ time: TZ_SHIFT(r.t), open: r.o, high: r.h, low: r.l, close: r.c })));
  const vol = chart.addHistogramSeries({ priceScaleId: 'vol', priceFormat: { type: 'volume' } });
  chart.priceScale('vol').applyOptions({ scaleMargins: { top: 0.82, bottom: 0 } });
  vol.setData(rows.map((r) => ({ time: TZ_SHIFT(r.t), value: r.v, color: r.c >= r.o ? up + '55' : down + '55' })));

  const p = state.pos.position;
  // 체결 시각이 들어 있는 캔들에 마커 표시
  const barTime = (ts) => {
    let best = rows[0].t;
    for (const r of rows) { if (r.t <= ts) best = r.t; else break; }
    return TZ_SHIFT(best);
  };
  const fills = state.pos.fills.length ? state.pos.fills : [
    { t: p.open_time, size: p.side === 'long' ? 1 : -1, price: p.entry_price },
    { t: p.close_time, size: p.side === 'long' ? -1 : 1, price: p.exit_price },
  ];
  // 같은 캔들 안의 같은 방향 체결은 화살표 하나로 묶음 (분할 체결이 많아도 깔끔하게)
  const groups = new Map();
  for (const f of fills) {
    const buy = f.size > 0;
    const key = `${barTime(f.t)}|${buy}`;
    const g = groups.get(key) || { time: barTime(f.t), buy, n: 0, qty: 0, notional: 0 };
    g.n += 1; g.qty += Math.abs(f.size); g.notional += Math.abs(f.size) * f.price;
    groups.set(key, g);
  }
  // 몇 캔들 안에 이어진 같은 방향 체결도 하나로 (글자 겹침 방지)
  const step = rows.length > 1 ? rows[1].t - rows[0].t : 900;
  const merged = [];
  for (const g of [...groups.values()].sort((a, b) => a.time - b.time)) {
    const last = merged[merged.length - 1];
    if (last && last.buy === g.buy && g.time - last.lastTime <= step * 4) {
      last.n += g.n; last.lastTime = g.time;
    } else merged.push({ ...g, lastTime: g.time });
  }
  const markers = merged.map((g) => {
    const opening = (p.side === 'long') === g.buy;
    return {
      time: g.time,
      position: g.buy ? 'belowBar' : 'aboveBar',
      color: g.buy ? up : down,
      shape: g.buy ? 'arrowUp' : 'arrowDown',
      text: (opening ? '진입' : '청산') + (g.n > 1 ? ` ×${g.n}` : ''),
    };
  });
  series.setMarkers(markers);
  series.createPriceLine({ price: p.entry_price, color: cssVar('--avg'), lineWidth: 2, lineStyle: LightweightCharts.LineStyle.Solid, title: '평단' });
  series.createPriceLine({ price: p.exit_price, color: p.pnl >= 0 ? up : down, lineWidth: 1, lineStyle: LightweightCharts.LineStyle.Dashed, title: '청산' });
  if (lv.sl) series.createPriceLine({ price: lv.sl, color: cssVar('--sl'), lineWidth: 2, lineStyle: LightweightCharts.LineStyle.LargeDashed, title: lv.slHit ? '손절✓' : '손절' });
  if (lv.tp) series.createPriceLine({ price: lv.tp, color: cssVar('--tp'), lineWidth: 2, lineStyle: LightweightCharts.LineStyle.LargeDashed, title: lv.tpHit ? '익절✓' : '익절' });

  // 처음 보이는 구간: 진입 전후
  const span = { '1m': [60 * 60, 30 * 60], '5m': [3 * 3600, 90 * 60], '15m': [6 * 3600, 3 * 3600], '1d': [90 * 86400, 12 * 86400], '7d': [80 * 7 * 86400, 6 * 7 * 86400] }[iv];
  const from = Math.max(rows[0].t, p.open_time - span[0]);
  const to = Math.min(rows[rows.length - 1].t, p.close_time + span[1]);
  const idx = (ts) => { let i = 0; while (i < rows.length - 1 && rows[i + 1].t <= ts) i++; return i; };
  requestAnimationFrame(() => chart.timeScale().setVisibleLogicalRange({ from: idx(from) - 1, to: idx(to) + 6 }));
}

// ---------- 라우팅 (#/YYYY-MM, #/YYYY-MM-DD, #/YYYY-MM-DD/포지션ID) ----------
async function route() {
  const parts = location.hash.replace(/^#\/?/, '').split('/').filter(Boolean);
  let [first, pid] = parts;
  let month = todayKey().slice(0, 7);
  let day = null;
  if (first && /^\d{4}-\d{2}-\d{2}$/.test(first)) { day = first; month = first.slice(0, 7); }
  else if (first && /^\d{4}-\d{2}$/.test(first)) month = first;
  if (!(await flushJournal())) return;
  if (state.dayStale && !pid) { state.dayStale = false; state.month = null; state.day = null; }
  try {
    if (month !== state.month) { state.day = null; await loadMonth(month); }
    if (day && day !== state.day) await loadDay(day);
    if (!day) { state.day = null; $('#day-panel').innerHTML = '<div class="empty">날짜를 누르면 그날의 매매가 나옵니다.</div>'; document.querySelectorAll('.day.selected').forEach((el) => el.classList.remove('selected')); }
    if (pid) await openPosition(decodeURIComponent(pid));
    else if (!$('#drawer').hidden) closeDrawer();
  } catch (e) {
    toast(e.message, true);
  }
}

// ---------- 이벤트 ----------
$('#prev-month').addEventListener('click', () => shiftMonth(-1));
$('#next-month').addEventListener('click', () => shiftMonth(1));
$('#this-month').addEventListener('click', () => (location.hash = `#/${todayKey().slice(0, 7)}`));
const back = () => (location.hash = state.day ? `#/${state.day}` : `#/${state.month}`);
$('#drawer-close').addEventListener('click', back);
$('#drawer-backdrop').addEventListener('click', back);
document.addEventListener('keydown', (e) => { if (e.key === 'Escape' && !$('#drawer').hidden && !document.querySelector('dialog[open]')) back(); });
$('#chart-tabs').addEventListener('click', (e) => { const iv = e.target.dataset?.iv; if (iv) drawChart(iv); });

// ---------- 일지 자동 저장 ----------
let saveTimer = null, saving = null;
function markDirty() {
  if (!state.pos) return;
  state.dirty = true;
  $('#save-state').textContent = '입력 중…';
  clearTimeout(saveTimer);
  saveTimer = setTimeout(() => saveJournal().catch((e) => { $('#save-state').textContent = '저장 실패 — 다시 시도해요'; toast(e.message, true); }), 1500);
}
function journalBody() {
  const f = $('#journal-form').elements;
  const body = { rating: state.rating, trader: state.trader };
  for (const k of ['reason', 'setup', 'plan', 'emotion', 'reflection', 'tags', 'sl_price', 'tp_price']) body[k] = f[k].value;
  return body;
}
async function saveJournal() {
  clearTimeout(saveTimer);
  if (saving) await saving.catch(() => {});
  if (!state.pos) return;
  const pid = state.pos.position.id, body = journalBody();
  state.dirty = false;
  $('#save-state').textContent = '저장 중…';
  saving = api(`/api/position/${encodeURIComponent(pid)}/journal`, { method: 'PUT', body });
  try {
    const r = await saving;
    if (state.pos?.position.id === pid) {
      if (r.trader && r.trader !== state.trader) setTrader(r.trader);
      $('#save-state').textContent = `저장됨 ${hm(Date.now() / 1000)}`;
    }
    state.dayStale = true;
  } catch (e) { state.dirty = true; throw e; }
  finally { saving = null; }
}
// 닫거나 다른 화면으로 가기 전에 남은 내용 저장
async function flushJournal() {
  if (state.pos && (state.dirty || saving)) {
    try { await saveJournal(); } catch (e) { toast('일지 저장 실패: ' + e.message, true); return false; }
  }
  return true;
}
$('#journal-form').addEventListener('input', (e) => {
  markDirty();
  if (['sl_price', 'tp_price'].includes(e.target.name)) { clearTimeout(state.redrawT); state.redrawT = setTimeout(() => drawChart(state.interval), 500); }
});
$('#journal-form').addEventListener('submit', async (e) => {
  e.preventDefault();
  try { await saveJournal(); toast('일지를 저장했습니다'); } catch (err) { toast(err.message, true); }
});
$('#btn-save').addEventListener('click', async () => {
  try { await saveJournal(); toast('일지를 저장했습니다'); } catch (err) { toast(err.message, true); }
});
// 앱 전환·화면 끄기 직전에도 저장 (keepalive 로 페이지가 닫혀도 전송)
function emergencySave() {
  if (!state.pos || !state.dirty) return;
  state.dirty = false;
  fetch(`/api/position/${encodeURIComponent(state.pos.position.id)}/journal`, {
    method: 'PUT', keepalive: true, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(journalBody()) });
}
document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'hidden') emergencySave(); });
window.addEventListener('pagehide', emergencySave);
window.addEventListener('beforeunload', (e) => { if (state.dirty) { emergencySave(); } });

// ---------- 리뷰: 서버가 따로 작성하고, 이 화면은 결과만 확인 ----------
const reviewJobs = new Map();  // pid → 마지막으로 본 상태
let jobTimer = null;
function setReviewBusy(busy) {
  const btn = $('#btn-review');
  btn.disabled = busy || !state.status.has_claude;
  btn.innerHTML = busy ? '<span class="spinner"></span>리뷰 작성 중…' : '리뷰 생성';
  $('#review-running').hidden = !busy;
}
async function pollJobs() {
  clearTimeout(jobTimer);
  let jobs = [];
  try { jobs = (await api('/api/reviews/jobs')).jobs; } catch { jobTimer = setTimeout(pollJobs, 8000); return; }
  let running = false;
  for (const j of jobs) {
    const prev = reviewJobs.get(j.pid);
    if (j.status === 'running') { running = true; reviewJobs.set(j.pid, j); continue; }
    if (prev && prev.status === 'running') {  // 방금 끝남
      reviewJobs.set(j.pid, j);
      if (j.status === 'done') toast(`${j.label} 리뷰 완료 ✅`);
      else toast(`${j.label} 리뷰 실패: ${j.error}`, true);
      if (state.pos?.position.id === j.pid) {
        const fresh = await api(`/api/position/${encodeURIComponent(j.pid)}`);
        state.pos.reviews = fresh.reviews;
        renderReviews();
        setReviewBusy(false);
      }
      if (j.status === 'done') { loadUsage().catch(() => {}); if (state.day) loadDay(state.day); }
    }
  }
  if (running) jobTimer = setTimeout(pollJobs, 4000);
}
document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'visible') { pollJobs(); pollCoach(); } });

$('#btn-review').addEventListener('click', async () => {
  const pid = state.pos.position.id;
  clearTimeout(saveTimer);
  setReviewBusy(true);
  try {
    // 일지 저장 + 리뷰 시작을 한 번에 (요청은 곧바로 끝나요)
    const j = await api(`/api/position/${encodeURIComponent(pid)}/review`, { method: 'POST', body: { journal: journalBody() } });
    state.dirty = false;
    $('#save-state').textContent = `저장됨 ${hm(Date.now() / 1000)}`;
    reviewJobs.set(pid, j);
    toast('리뷰 작성 시작 — 다른 화면이나 앱으로 가도 계속 써져요');
    pollJobs();
  } catch (err) { toast(err.message, true); setReviewBusy(false); }
});

$('#btn-copy-prompt').addEventListener('click', async () => {
  try {
    const text = await api(`/api/position/${encodeURIComponent(state.pos.position.id)}/prompt`);
    await navigator.clipboard.writeText(text);
    toast('복사했습니다. claude.ai 대화창에 붙여넣으세요.');
    $('#manual-review').open = true;
  } catch (err) { toast('복사 실패: ' + err.message, true); }
});

$('#btn-save-manual').addEventListener('click', async () => {
  const content = $('#manual-review-text').value.trim();
  if (!content) return;
  await api(`/api/position/${encodeURIComponent(state.pos.position.id)}/review/manual`, { method: 'POST', body: { content } });
  state.pos.reviews.unshift({ content, model: 'claude.ai (붙여넣기)', created_at: Date.now() / 1000 });
  renderFills();
  renderReviews();
  $('#manual-review-text').value = '';
  $('#manual-review').open = false;
  if (state.day) loadDay(state.day);
});

$('#btn-usage').addEventListener('click', async () => {
  await loadUsage();
  const u = state.usage;
  const row = (k, v) => `<div class="kv"><span class="muted">${k}</span><b>${v}</b></div>`;
  $('#usage-body').innerHTML = row('기간', u.month) + row('리뷰 수', `${u.reviews}건`) + row('사용 금액 (추정)', usd(u.cost_usd))
    + row('건당 평균', u.avg_usd ? usd(u.avg_usd) : '–')
    + row('토큰 (입력 / 출력)', `${(u.input_tokens / 1000).toFixed(0)}k / ${(u.output_tokens / 1000).toFixed(0)}k`)
    + `<div class="bar"><div style="width:${Math.min(100, u.cost_usd / u.budget_usd * 100)}%"></div></div>`;
  $('#usage-budget').value = u.budget_usd;
  $('#usage-dialog').showModal();
});
$('#usage-save').addEventListener('click', async () => {
  await api('/api/usage/budget', { method: 'PUT', body: { budget: Number($('#usage-budget').value) || 20 } });
  loadUsage();
});

async function loadRules(name) {
  const r = await api('/api/rules' + (name ? `?trader=${encodeURIComponent(name)}` : ''));
  state.rulesFor = r.trader;
  $('#rules-text').value = r.rules || '';
  const me = state.status.me;
  const box = $('#rules-traders');
  box.hidden = !multi();
  box.innerHTML = multi() ? state.status.traders.map((n) => `<button type="button" data-n="${esc(n)}" class="${n === r.trader ? 'active' : ''}">${esc(n)}</button>`).join('') : '';
  const canEdit = me.owner || r.trader === me.name;
  $('#rules-text').readOnly = !canEdit;
  $('#rules-save').hidden = !canEdit;
}
$('#rules-traders').addEventListener('click', (e) => { const n = e.target.closest('button')?.dataset.n; if (n) loadRules(n); });
// ---------- 통계 ----------
const statsState = { range: '30', trader: null };
function statTable(title, list, note = '') {
  if (!list || !list.length) return '';
  const max = Math.max(...list.map((x) => Math.abs(x.pnl)), 1e-9);
  const up = cssVar('--up'), down = cssVar('--down');
  return `<h3 class="stat-sec">${title}${note ? ` <span class="muted small">${note}</span>` : ''}</h3>
    <table class="stat-table"><thead><tr><th></th><th class="num">건수</th><th class="num">승률</th><th class="num">손익</th><th class="num">손익비</th><th class="barcell"></th></tr></thead><tbody>
    ${list.map((x) => {
      const w = Math.abs(x.pnl) / max * 50;
      const bar = x.pnl >= 0 ? `<i style="left:50%;width:${w}%;background:${up}"></i>` : `<i style="right:50%;width:${w}%;background:${down}"></i>`;
      return `<tr><td>${esc(x.key)}</td><td class="num">${x.trades}</td><td class="num">${x.win_rate == null ? '–' : x.win_rate.toFixed(0) + '%'}</td>
        <td class="num ${cls(x.pnl)}">${signed(x.pnl)}</td><td class="num">${x.profit_factor == null ? '–' : x.profit_factor.toFixed(2)}</td>
        <td class="barcell"><div class="pbar">${bar}</div></td></tr>`;
    }).join('')}</tbody></table>`;
}
function compareCards(list) {
  if (!list?.length) return '';
  const order = [...state.status.traders, '미지정'];
  list = [...list].sort((a, b) => order.indexOf(a.key) - order.indexOf(b.key));
  return `<h3 class="stat-sec">사람별 비교</h3><div class="compare" style="--n:${list.length}">${list.map((x) => `
    <div class="cmp"><div class="who-name">${esc(x.key)}</div>
      <div class="v ${cls(x.pnl)}">${arrow(x.pnl)}${signed(x.pnl)}</div>
      <div class="muted small">${x.trades}건 · ${x.win_rate == null ? '–' : x.win_rate.toFixed(0) + '%'} 승</div>
      <div class="muted small">손익비 ${x.profit_factor == null ? '–' : x.profit_factor.toFixed(2)}</div></div>`).join('')}</div>`;
}
async function loadStats() {
  const q = new URLSearchParams();
  if (statsState.range === 'month') q.set('month', state.month); else q.set('days', statsState.range);
  if (statsState.trader) q.set('trader', statsState.trader);
  document.querySelectorAll('#stats-range button').forEach((b) => b.classList.toggle('active', b.dataset.r === statsState.range));
  const tb = $('#stats-trader');
  tb.hidden = !multi();
  if (multi()) tb.innerHTML = [['', '모두 합계'], ...state.status.traders.map((n) => [n, n])].map(([v, l]) =>
    `<button type="button" data-v="${esc(v)}" aria-pressed="${v === (statsState.trader || '')}" class="${v === (statsState.trader || '') ? 'active' : ''}">${esc(l)}</button>`).join('');
  const d = await api('/api/stats?' + q);
  const o = d.overall;
  if (!o.trades) {
    $('#stats-body').innerHTML = statsState.trader
      ? `<p class="muted">이 기간에 '${esc(statsState.trader)}'(으)로 표시된 포지션이 없어요. 포지션의 형/동생 버튼이나 설정의 자동 분류로 매매자를 표시하면 여기 집계돼요. 위에서 '전체'를 누르면 계좌 전체 통계를 볼 수 있어요.</p>`
      : '<p class="muted">이 기간에 청산된 포지션이 없어요.</p>';
    return;
  }
  const k = (label, v, c = '') => `<div><div class="k">${label}</div><div class="v ${c}">${v}</div></div>`;
  const f = (v, dg = 2) => (v == null ? '–' : signed(v, dg));
  $('#stats-body').innerHTML = `<div class="kpis">
      ${k('순손익', arrow(o.pnl) + f(o.pnl), cls(o.pnl))}${k('매매 수', o.trades)}${k('승률', o.win_rate.toFixed(0) + '%')}
      ${k('손익비', o.profit_factor == null ? '–' : o.profit_factor.toFixed(2), o.profit_factor >= 1 ? 'up' : 'down')}
      ${k('평균 수익', f(o.avg_win), 'up')}${k('평균 손실', f(o.avg_loss), 'down')}
      ${k('최대 연속 손실', o.max_loss_streak + '건')}${k('최대 낙폭', f(-o.max_drawdown), 'down')}
      ${k('수수료', f(o.fees))}${k('펀딩', f(o.funding))}${k('최고 매매', f(o.best), 'up')}${k('최악 매매', f(o.worst), 'down')}
    </div>`
    + (multi() && !statsState.trader ? compareCards(d.by_trader) : '')
    + (d.by_account?.length > 1 ? statTable('계정별', d.by_account) : '')
    + statTable('종목별', d.by_symbol, '손익 낮은 순')
    + statTable('롱 / 숏', d.by_side)
    + statTable('보유 시간', d.by_hold)
    + statTable('진입 시간대', d.by_hour, '서울 시간')
    + statTable('셋업', d.by_setup, '손익 낮은 순')
    + statTable('태그', d.by_tag, '손익 낮은 순')
    + statTable('일지 작성 여부', d.by_journal)
    + statTable('내가 매긴 점수', d.by_rating);
}
$('#btn-stats').addEventListener('click', async () => {
  if (statsState.trader === null) statsState.trader = '';  // 처음엔 모두 합계
  $('#stats-dialog').showModal();
  try { await loadStats(); } catch (err) { toast(err.message, true); }
});
$('#stats-range').addEventListener('click', (e) => { const r = e.target.closest('button')?.dataset.r; if (r !== undefined) { statsState.range = r; loadStats(); } });
$('#stats-trader').addEventListener('click', (e) => { const v = e.target.closest('button')?.dataset.v; if (v !== undefined) { statsState.trader = v; loadStats(); } });

// ---------- 코칭 ----------
const coachState = { trader: '', unit: 'month', open: null, timer: null };
const pctOr = (v, unit) => (v == null ? '–' : unit === '%' ? v.toFixed(0) + '%' : unit === '/10' ? v.toFixed(1) : unit === '' && Math.abs(v) < 20 ? v.toFixed(2) : signed(v));
function verdictHtml(v) {
  const mark = (t) => (t == null ? '<span class="muted">·</span>' : t > 0 ? '<b class="good">▲ 개선</b>' : t < 0 ? '<b class="bad">▼ 악화</b>' : '<span class="muted">= 비슷</span>');
  const tone = v.better > v.worse ? 'good' : v.worse > v.better ? 'bad' : '';
  return `<div class="verdict ${tone}"><div class="vt">${esc(v.summary)}</div>
    <div class="muted small">최근 ${v.days}일 ${v.cur_n}건 vs 그 전 ${v.days}일 ${v.prev_n}건</div></div>
    <table class="stat-table vtable"><thead><tr><th></th><th class="num">그 전</th><th class="num">최근</th><th class="num"></th></tr></thead><tbody>
    ${v.items.map((i) => `<tr><td>${esc(i.label)}</td><td class="num muted">${pctOr(i.prev, i.unit)}</td><td class="num">${pctOr(i.cur, i.unit)}</td><td class="num">${mark(i.trend)}</td></tr>`).join('')}
    </tbody></table>
    <p class="muted small">복수 매매·손절 없음·과매매 비율은 낮을수록 좋아요. 과정 점수는 Claude 리뷰를 받은 매매만 집계돼요.</p>`;
}
function trendHtml(ps) {
  const has = ps.filter((p) => p.n);
  if (!has.length) return '';
  const max = Math.max(...has.map((p) => Math.abs(p.pnl)), 1e-9);
  return `<h3 class="stat-sec">추이 <span class="seg mini" id="coach-unit"><button type="button" data-u="month" class="${coachState.unit === 'month' ? 'active' : ''}">월별</button><button type="button" data-u="week" class="${coachState.unit === 'week' ? 'active' : ''}">주별</button></span></h3>
    <div class="trend">${ps.map((p) => {
      const h = p.n ? Math.max(3, Math.abs(p.pnl) / max * 60) : 0;
      return `<div class="tcol" title="${esc(p.label)}"><div class="tbar"><i class="${p.n && p.pnl < 0 ? 'neg' : 'pos'}" style="height:${h}px;${p.n && p.pnl < 0 ? 'top:60px' : 'bottom:60px'}"></i></div>
        <div class="tl">${esc(p.label)}</div><div class="tv ${p.n ? cls(p.pnl) : 'muted'}">${p.n ? signed(p.pnl, 0) : '–'}</div>
        <div class="tl">${p.n ? `${p.n}건 ${p.win_rate.toFixed(0)}%` : ''}</div>${p.score != null ? `<div class="tl">점수 ${p.score.toFixed(1)}</div>` : ''}</div>`;
    }).join('')}</div>`;
}
function patternList(pats, strengths) {
  const p = pats.length ? `<ul class="pats">${pats.map((x) => `<li><div class="pt">⚠️ ${esc(x.title)}</div>
      <div class="muted small">${esc(x.detail)} · 합계 <span class="${cls(x.pnl)}">${signed(x.pnl)}</span></div><div class="small">→ ${esc(x.why)}</div></li>`).join('')}</ul>`
    : '<p class="muted small">눈에 띄는 나쁜 패턴이 없어요 (최근 90일, 5건 이상일 때 찾아요).</p>';
  const s = strengths.length ? `<div class="small good-list">👍 잘 되는 조합: ${strengths.map(esc).join(' · ')}</div>` : '';
  return p + s;
}
async function loadCoach() {
  const tb = $('#coach-trader');
  tb.hidden = !multi();
  if (multi()) tb.innerHTML = [['', '모두'], ...state.status.traders.map((n) => [n, n])].map(([v, l]) =>
    `<button type="button" data-v="${esc(v)}" aria-pressed="${v === coachState.trader}" class="${v === coachState.trader ? 'active' : ''}">${esc(l)}</button>`).join('');
  const q = new URLSearchParams({ unit: coachState.unit });
  if (coachState.trader) q.set('trader', coachState.trader);
  const d = await api('/api/coach?' + q);
  let html = `<h3 class="stat-sec" style="margin-top:4px">나아지고 있나요?</h3>${verdictHtml(d.verdict)}${trendHtml(d.periods)}`;
  if (d.people.length) {
    html += `<h3 class="stat-sec">사람별 조심할 것 <span class="muted small">최근 90일</span></h3><div class="people">${d.people.map((p) =>
      `<div class="card person"><div class="who-name">${esc(p.name)} <span class="muted small">${p.n}건</span></div>${patternList(p.patterns, p.strengths)}</div>`).join('')}</div>`;
    const common = d.people.length > 1 ? d.people.map((p) => new Set(p.patterns.map((x) => x.title)))
      .reduce((a, b) => new Set([...a].filter((t) => b.has(t)))) : new Set();
    html += `<h3 class="stat-sec">둘 다 해당</h3>` + (common.size
      ? `<ul class="pats">${[...common].map((t) => `<li><div class="pt">⚠️ ${esc(t)}</div></li>`).join('')}</ul>`
      : '<p class="muted small">공통으로 나온 패턴이 없어요. 공통 조언은 아래 Claude 리포트에서 볼 수 있어요.</p>');
    if (d.untagged) html += `<p class="muted small">누가 했는지 안 정한 매매 ${d.untagged}건은 사람별 분석에서 빠졌어요.</p>`;
  } else {
    html += `<h3 class="stat-sec">조심할 것 <span class="muted small">최근 90일</span></h3>${patternList(d.patterns, d.strengths)}`;
  }
  $('#coach-body').innerHTML = html;
  const list = d.reports;
  const scopeName = (s) => s || (multi() ? '모두' : '');
  $('#coach-reports').innerHTML = list.length ? `<h3 class="stat-sec">지난 리포트</h3><ul class="report-list">${list.map((r) =>
    `<li><button type="button" class="ghost" data-rid="${r.id}">${fmtDate(r.created_at)} ${esc(scopeName(r.scope))} · ${r.days}일${r.cost_usd != null ? ' · ' + usd(r.cost_usd) : ''}</button></li>`).join('')}</ul>` : '';
  if (!coachState.open && list.length) showReport(list[0].id);
  coachJob(d.job);
}
function fmtDate(ts) { const t = new Date(ts * 1000); return `${t.getMonth() + 1}/${t.getDate()} ${String(t.getHours()).padStart(2, '0')}:${String(t.getMinutes()).padStart(2, '0')}`; }
async function showReport(id) {
  const r = await api('/api/coach/report/' + id);
  coachState.open = id;
  $('#coach-report').innerHTML = `<div class="muted small">${fmtDate(r.created_at)} · ${esc(r.scope || (multi() ? '모두' : ''))} · 최근 ${r.days}일${r.cost_usd != null ? ' · ' + usd(r.cost_usd) : ''}</div>` + md(r.content);
  document.querySelectorAll('#coach-reports button').forEach((b) => b.classList.toggle('active', +b.dataset.rid === id));
}
function coachJob(job) {
  if (!coachPrimed) { coachPrimed = true; if (job && job.status !== 'running') coachLastSeen = job.finished; }
  const running = job?.status === 'running';
  $('#coach-running').hidden = !running;
  $('#coach-make').disabled = running || !state.status.has_claude;
  clearTimeout(coachState.timer);
  if (running) coachState.timer = setTimeout(pollCoach, 4000);
}
let coachLastSeen = null, coachPrimed = false;
async function pollCoach() {
  let d;
  try { d = await api('/api/coach?unit=' + coachState.unit + (coachState.trader ? '&trader=' + encodeURIComponent(coachState.trader) : '')); } catch { coachState.timer = setTimeout(pollCoach, 8000); return; }
  const j = d.job;
  if (!coachPrimed) { coachPrimed = true; if (j && j.status !== 'running') coachLastSeen = j.finished; }
  if (j && j.status !== 'running' && j.finished !== coachLastSeen) {
    coachLastSeen = j.finished;
    if (j.status === 'done') {
      toast(`코칭 리포트 완성 (${usd(j.cost_usd)})`);
      loadUsage().catch(() => {});
      if ($('#coach-dialog').open) { coachState.open = null; await loadCoach(); await showReport(j.report_id); return; }
    } else toast('코칭 리포트 실패: ' + j.error, true);
  }
  if ($('#coach-dialog').open) coachJob(j); else if (j?.status === 'running') coachState.timer = setTimeout(pollCoach, 4000);
}
$('#btn-coach').addEventListener('click', async () => {
  $('#coach-dialog').showModal();
  if (!state.status.has_claude) $('#coach-ai-hint').textContent = 'Claude API 키를 설정에 넣으면 코칭 리포트를 만들 수 있어요. 위 분석은 무료로 항상 볼 수 있어요.';
  try { await loadCoach(); } catch (err) { toast(err.message, true); }
});
$('#coach-trader').addEventListener('click', (e) => { const v = e.target.closest('button')?.dataset.v; if (v !== undefined) { coachState.trader = v; loadCoach(); } });
$('#coach-body').addEventListener('click', (e) => { const u = e.target.closest('button')?.dataset.u; if (u) { coachState.unit = u; loadCoach(); } });
$('#coach-reports').addEventListener('click', (e) => { const id = e.target.closest('button')?.dataset.rid; if (id) showReport(+id); });
$('#coach-make').addEventListener('click', async () => {
  try {
    const j = await api('/api/coach/report', { method: 'POST', body: { trader: coachState.trader, days: +$('#coach-days').value } });
    coachJob(j);
    toast('코칭 리포트를 쓰기 시작했어요');
  } catch (err) { toast(err.message, true); }
});

$('#btn-rules').addEventListener('click', async () => {
  await loadRules('');
  $('#rules-dialog').showModal();
});
$('#rules-save').addEventListener('click', async () => {
  await api('/api/rules', { method: 'PUT', body: { rules: $('#rules-text').value, trader: state.rulesFor } });
  toast(multi() ? `${state.rulesFor}의 매매 원칙을 저장했습니다` : '매매 원칙을 저장했습니다');
});

$('#btn-sync').addEventListener('click', () => {
  const s = state.status;
  $('#sync-desc').textContent = s.has_gate_keys
    ? (s.last_sync ? '마지막 동기화 이후 청산된 포지션과 차트를 가져옵니다.' : '처음이면 최근 90일을 가져옵니다.')
    : '설정에서 Gate.io API 키(읽기 전용)를 먼저 입력하세요.';
  $('#sync-run').disabled = !s.has_gate_keys;
  $('#sync-log').hidden = true;
  $('#sync-dialog').showModal();
});
$('#sync-run').addEventListener('click', async (e) => {
  e.preventDefault();
  const btn = e.currentTarget;
  const log = $('#sync-log');
  btn.disabled = true;
  btn.innerHTML = '<span class="spinner"></span>가져오는 중…';
  log.hidden = false;
  log.textContent = '포지션과 차트를 받는 중입니다. 처음엔 몇 분 걸릴 수 있어요.';
  try {
    const days = $('#sync-full').checked ? Number($('#sync-days').value) : null;
    const r = await api('/api/sync', { method: 'POST', body: { days } });
    log.textContent = r.log.join('\n');
    await loadStatus();
    state.month = null;
    await route();
  } catch (err) { log.textContent = '오류: ' + err.message; }
  btn.disabled = false;
  btn.textContent = '시작';
});

$('#opt-red-up').addEventListener('change', (e) => {
  document.body.classList.toggle('red-up', e.target.checked);
  localStorage.setItem('redUp', e.target.checked ? '1' : '');
  if (state.pos) drawChart(state.interval);
});

$('#btn-settings').addEventListener('click', async () => {
  const s = await api('/api/settings');
  const f = $('#settings-form').elements;
  $('#me-line').textContent = s.auth && s.me ? `· ${s.me.name}(으)로 로그인` : '';
  if (s.me?.owner) {
    for (const k of ['gate_key', 'gate_secret', 'anthropic_key']) { f[k].value = ''; f[k].placeholder = s[k] || '미설정'; }
    f.owner_name.value = s.me.name;
    renderMembers(s.members || []);
    renderAutoAssign(await api('/api/auto-assign'));
    loadAccounts().catch((err) => toast(err.message, true));
    const bs = await api('/api/backup/status');
    $('#backup-status').textContent = bs.latest
      ? `마지막 자동 백업: ${mdhm(bs.latest.mtime)} · ${(bs.latest.size / 1024 / 1024).toFixed(1)}MB · ${bs.latest.count}개 보관 중`
      : (s.auth ? '아직 자동 백업 없음 (서버가 켜진 뒤 곧 만들어져요)' : '내 PC 실행에서는 자동 백업을 하지 않아요');
  }
  f.pw_current.value = ''; f.pw_new.value = '';
  $('#pw-current-wrap').hidden = !s.auth;
  $('#pw-title').textContent = s.auth ? '로그인 비밀번호 변경' : '로그인 비밀번호 설정 (서버에 올릴 때 필요)';
  $('#btn-logout').hidden = !s.auth;
  $('#opt-red-up').checked = document.body.classList.contains('red-up');
  $('#settings-dialog').showModal();
});
$('#settings-save').addEventListener('click', async (e) => {
  e.preventDefault();
  const f = $('#settings-form').elements;
  try {
    const s = await api('/api/settings', { method: 'PUT', body: { gate_key: f.gate_key.value, gate_secret: f.gate_secret.value, anthropic_key: f.anthropic_key.value } });
    for (const k of ['gate_key', 'gate_secret', 'anthropic_key']) { f[k].value = ''; f[k].placeholder = s[k] || '미설정'; }
    await loadStatus();
    if (s.claude_check) toast(s.claude_check.ok ? 'Claude 키 확인 완료 ✅' : 'Claude 키 저장됨, 하지만 ' + s.claude_check.detail, !s.claude_check.ok);
    else toast('키를 저장했습니다');
  } catch (err) { toast(err.message, true); }
});
$('#pw-save').addEventListener('click', async (e) => {
  e.preventDefault();
  const f = $('#settings-form').elements;
  try {
    await api('/api/settings/password', { method: 'PUT', body: { current: f.pw_current.value, new: f.pw_new.value } });
    f.pw_current.value = ''; f.pw_new.value = '';
    toast('비밀번호를 바꿨습니다');
  } catch (err) { toast(err.message, true); }
});
$('#btn-diag').addEventListener('click', async (e) => {
  const btn = e.currentTarget, box = $('#diag-result');
  btn.disabled = true; btn.innerHTML = '<span class="spinner"></span>확인 중…';
  try {
    const r = await api('/api/diagnostics');
    box.hidden = false;
    box.textContent = r.checks.map((c) => `${c.ok ? '✅' : '❌'} ${c.name}\n   ${typeof c.detail === 'string' ? c.detail : JSON.stringify(c.detail)}`).join('\n');
  } catch (err) { toast(err.message, true); }
  btn.disabled = false; btn.textContent = '연결 진단';
});
// ---------- 게이트 계정 여러 개 ----------
async function loadAccounts() {
  const { accounts } = await api('/api/accounts');
  $('#accounts-list').innerHTML = accounts.map((a) => `
    <li data-id="${esc(a.id)}">
      <div class="acc-main"><b>${esc(a.name)}</b>${a.id === '' ? ' <span class="muted small">(처음 넣은 계정)</span>' : ''}
        <div class="muted small">${a.has_key ? `키 ${esc(a.key_tail)}` : '키 없음'} · 포지션 ${a.positions}건${a.last_sync ? ' · 동기화 ' + mdhm(a.last_sync) : ''}</div></div>
      <div class="acc-btns"><button type="button" class="ghost" data-act="rename">이름</button><button type="button" class="ghost" data-act="keys">키 교체</button>${a.id !== '' ? '<button type="button" class="ghost danger" data-act="del">삭제</button>' : ''}</div>
    </li>`).join('');
}
$('#accounts-list').addEventListener('click', async (e) => {
  const btn = e.target.closest('button'); if (!btn) return;
  const li = btn.closest('li'), id = li.dataset.id, name = li.querySelector('b').textContent;
  try {
    if (btn.dataset.act === 'rename') {
      const v = prompt('계정 이름 (12자까지)', name); if (!v || v === name) return;
      await api(`/api/accounts/${id || 'main'}`, { method: 'PUT', body: { name: v } });
      toast('이름을 바꿨어요');
    } else if (btn.dataset.act === 'keys') {
      const key = prompt(`'${name}' 새 API Key`); if (!key) return;
      const secret = prompt(`'${name}' 새 API Secret`); if (!secret) return;
      await api(`/api/accounts/${id || 'main'}`, { method: 'PUT', body: { key, secret } });
      toast('키를 바꿨어요 (접속 확인 완료)');
    } else if (btn.dataset.act === 'del') {
      if (!confirm(`'${name}' 계정 연결을 끊을까요? 앞으로 이 계정 매매는 안 들어와요.`)) return;
      const purge = confirm(`이미 받은 '${name}' 계정의 포지션·일지·리뷰도 지울까요?\n확인 = 지우기, 취소 = 남겨두기`);
      const r = await api(`/api/accounts/${id}?purge=${purge}`, { method: 'DELETE' });
      toast(purge ? `연결을 끊고 포지션 ${r.deleted_positions}건을 지웠어요` : '연결을 끊었어요 (받은 기록은 남겨둠)');
    }
    await loadAccounts(); await loadStatus(); renderAutoAssign(await api('/api/auto-assign'));
    if (state.month) await loadMonth(state.month);
  } catch (err) { toast(err.message, true); }
});
$('#account-add').addEventListener('click', async () => {
  const f = $('#settings-form').elements;
  const btn = $('#account-add');
  btn.disabled = true; btn.innerHTML = '<span class="spinner"></span>확인 중…';
  try {
    const r = await api('/api/accounts', { method: 'POST', body: { name: f.acc_name.value, key: f.acc_key.value, secret: f.acc_secret.value } });
    f.acc_name.value = f.acc_key.value = f.acc_secret.value = '';
    toast(`계정 추가 완료 (잔고 ${Number(r.check.total || 0).toFixed(2)} USDT) — 동기화를 누르면 매매를 가져와요`);
    await loadAccounts(); await loadStatus(); renderAutoAssign(await api('/api/auto-assign'));
  } catch (err) { toast(err.message, true); }
  btn.disabled = false; btn.textContent = '계정 추가';
});
for (const n of ['acc_name', 'acc_key', 'acc_secret'])
  $(`#settings-form [name=${n}]`).addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); $('#account-add').click(); } });

function renderAutoAssign(rule) {
  const names = state.status.traders;
  const box = $('#auto-assign-box');
  $('#auto-save').disabled = $('#auto-apply').disabled = names.length < 2;
  if (names.length < 2) { box.innerHTML = '<p class="muted small">위에서 같이 쓰는 사람(동생)을 먼저 추가하면 여기서 규칙을 정할 수 있어요.</p>'; return; }
  const bySym = rule.by_symbol || {};
  box.innerHTML = names.map((n) => {
    const syms = Object.keys(bySym).filter((k) => bySym[k] === n).join(', ');
    return `<label>${esc(n)}이(가) 거래하는 종목 <input data-who="${esc(n)}" class="auto-syms" value="${esc(syms)}" placeholder="예: TSLA, NVDA"></label>`;
  }).join('') + (multiAcc() ? state.status.accounts.map((a) => `<label>'${esc(a.name)}' 계정의 매매는 <select class="auto-acc" data-acc="${esc(a.id)}"><option value="">종목·기본값 규칙대로</option>${names.map((n) => `<option ${(rule.by_account || {})[a.id] === n ? 'selected' : ''}>${esc(n)}</option>`).join('')}</select></label>`).join('') : '')
    + `<label>그 밖의 종목 기본값 <select id="auto-default"><option value="">미지정 (직접 고르기)</option>${names.map((n) => `<option ${rule.default === n ? 'selected' : ''}>${esc(n)}</option>`).join('')}</select></label>`;
}
async function saveAutoAssign() {
  if (!$('#auto-default')) throw new Error('같이 쓰는 사람(동생)을 먼저 추가하세요');
  const by_symbol = {};
  for (const inp of document.querySelectorAll('.auto-syms'))
    for (const sym of inp.value.split(/[,\s]+/).filter(Boolean)) by_symbol[sym.toUpperCase()] = inp.dataset.who;
  const by_account = {};
  for (const sel of document.querySelectorAll('.auto-acc')) if (sel.value) by_account[sel.dataset.acc] = sel.value;
  await api('/api/auto-assign', { method: 'PUT', body: { default: $('#auto-default').value, by_symbol, by_account } });
}
$('#auto-save').addEventListener('click', async () => {
  try { await saveAutoAssign(); toast('자동 분류 규칙을 저장했어요'); } catch (err) { toast(err.message, true); }
});
$('#auto-apply').addEventListener('click', async () => {
  try {
    await saveAutoAssign();
    const r = await api('/api/auto-assign/apply', { method: 'POST' });
    toast(`미지정 포지션 ${r.assigned}건에 적용했어요`);
    state.month = null; await route();
  } catch (err) { toast(err.message, true); }
});

function renderMembers(list) {
  $('#members-list').innerHTML = list.length
    ? list.map((n) => `<li><b>${esc(n)}</b><button type="button" class="ghost" data-act="pw" data-n="${esc(n)}">비밀번호 재설정</button><button type="button" class="ghost" data-act="del" data-n="${esc(n)}">삭제</button></li>`).join('')
    : '<li class="muted small">아직 없음</li>';
}
async function refreshPeople() {
  const s = await api('/api/settings');
  renderMembers(s.members || []);
  await loadStatus();
  renderAutoAssign(await api('/api/auto-assign'));
  state.month = null;
  await route();
}
$('#members-list').addEventListener('click', async (e) => {
  const b = e.target.closest('button'); if (!b) return;
  const n = b.dataset.n;
  try {
    if (b.dataset.act === 'del') {
      if (!confirm(`${n} 계정을 지울까요? (${n}이 쓴 일지와 매매자 표시는 남아요)`)) return;
      await api(`/api/members/${encodeURIComponent(n)}`, { method: 'DELETE' });
      toast(`${n} 계정을 지웠어요`);
    } else {
      const pw = prompt(`${n}의 새 비밀번호 (8자 이상)`);
      if (!pw) return;
      await api(`/api/members/${encodeURIComponent(n)}/password`, { method: 'PUT', body: { password: pw } });
      toast(`${n}의 비밀번호를 바꿨어요`);
    }
    await refreshPeople();
  } catch (err) { toast(err.message, true); }
});
for (const n of ['member_name', 'member_pw'])
  $('#settings-form').elements[n].addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); $('#member-add').click(); } });
$('#member-add').addEventListener('click', async () => {
  const f = $('#settings-form').elements;
  try {
    await api('/api/members', { method: 'POST', body: { name: f.member_name.value, password: f.member_pw.value } });
    toast(`${f.member_name.value.trim()} 계정을 만들었어요`);
    f.member_name.value = ''; f.member_pw.value = '';
    await refreshPeople();
  } catch (err) { toast(err.message, true); }
});
$('#owner-name-save').addEventListener('click', async () => {
  try {
    await api('/api/owner-name', { method: 'PUT', body: { name: $('#settings-form').elements.owner_name.value } });
    toast('이름을 바꿨어요');
    await refreshPeople();
  } catch (err) { toast(err.message, true); }
});
$('#btn-logout').addEventListener('click', async () => { await api('/api/logout', { method: 'POST' }); location.href = '/login'; });
if (localStorage.getItem('redUp')) document.body.classList.add('red-up');

// ---------- 휴대폰 하단 탭 ----------
function setTab(tab) {
  document.querySelectorAll('#tabbar button').forEach((b) => {
    const on = b.dataset.tab === tab;
    b.classList.toggle('active', on);
    if (on) b.setAttribute('aria-current', 'page'); else b.removeAttribute('aria-current');
  });
}
$('#tabbar').addEventListener('click', (e) => {
  const tab = e.target.closest('button')?.dataset.tab;
  if (!tab) return;
  document.querySelectorAll('dialog[open]').forEach((d) => d.close());
  setTab(tab);
  if (tab === 'cal') window.scrollTo({ top: 0, behavior: 'smooth' });
  else $({ stats: '#btn-stats', coach: '#btn-coach', rules: '#btn-rules', settings: '#btn-settings' }[tab]).click();
});
document.querySelectorAll('dialog').forEach((d) => d.addEventListener('close', () => setTab('cal')));

// ---------- 스와이프 ----------
// 달력: 좌우로 밀면 이전/다음 달
(() => {
  let x0 = null, y0 = 0;
  const g = $('#calendar');
  g.addEventListener('touchstart', (e) => { x0 = e.touches[0].clientX; y0 = e.touches[0].clientY; }, { passive: true });
  g.addEventListener('touchend', (e) => {
    if (x0 === null) return;
    const dx = e.changedTouches[0].clientX - x0, dy = e.changedTouches[0].clientY - y0;
    x0 = null;
    if (Math.abs(dx) > 60 && Math.abs(dy) < 45) shiftMonth(dx < 0 ? 1 : -1);
  }, { passive: true });
})();
// 상세 화면: 윗부분을 아래로 끌면 닫기
(() => {
  const head = $('#drawer-head'), dr = $('#drawer');
  let y0 = null, dy = 0;
  head.addEventListener('touchstart', (e) => { y0 = e.touches[0].clientY; dy = 0; dr.style.transition = 'none'; }, { passive: true });
  head.addEventListener('touchmove', (e) => {
    if (y0 === null) return;
    dy = Math.max(0, e.touches[0].clientY - y0);
    dr.style.transform = `translateY(${dy}px)`;
  }, { passive: true });
  head.addEventListener('touchend', () => {
    if (y0 === null) return;
    y0 = null;
    dr.style.transition = 'transform .18s ease-out';
    if (dy > 90) { dr.style.transform = 'translateY(100%)'; setTimeout(back, 170); }
    else dr.style.transform = '';
  });
})();

window.addEventListener('hashchange', route);
loadStatus().then(route).then(() => { pollJobs(); pollCoach(); }).catch((e) => toast(e.message, true));
