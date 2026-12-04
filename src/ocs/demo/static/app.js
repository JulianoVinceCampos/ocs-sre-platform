/* OCS SRE Platform - operations console. Vanilla JS, no build step, talks to the JSON API of `ocs-demo`. */
'use strict';

// ------------------------------------------------------------------------------ helpers
const $ = (sel, el = document) => el.querySelector(sel);
const $$ = (sel, el = document) => [...el.querySelectorAll(sel)];
const esc = (v) => String(v ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const icon = (name, cls = '') => `<svg${cls ? ` class="${cls}"` : ''} aria-hidden="true"><use href="#i-${name}"/></svg>`;
const nf = (d = 0) => new Intl.NumberFormat('pt-BR', { minimumFractionDigits: d, maximumFractionDigits: d });
const fmt = {
  int: (n) => nf(0).format(n ?? 0),
  num: (n, d = 1) => nf(d).format(n ?? 0),
  brl: (n) => new Intl.NumberFormat('pt-BR', { style: 'currency', currency: 'BRL' }).format(n ?? 0),
  brl6: (n) => 'R$ ' + nf(6).format(n ?? 0),
  pct: (n, d = 2) => nf(d).format(n ?? 0) + ' %',
  ms: (n) => (n >= 100 ? nf(0) : nf(1)).format(n ?? 0) + ' ms',
  bytes: (b) => {
    b = Number(b) || 0;
    if (b >= 1073741824) return nf(2).format(b / 1073741824) + ' GiB';
    if (b >= 1048576) return nf(1).format(b / 1048576) + ' MiB';
    if (b >= 1024) return nf(0).format(b / 1024) + ' KiB';
    return nf(0).format(b) + ' B';
  },
  units: (n, unit) => (unit === 'seconds' ? `${Math.floor(n / 60)} min ${String(n % 60).padStart(2, '0')} s` : unit === 'events' ? `${n} evento(s)` : fmt.bytes(n)),
  clock: (t) => new Date(t * 1000).toLocaleTimeString('pt-BR', { hour12: false }),
  dur: (s) => (s >= 3600 ? `${Math.floor(s / 3600)} h ${Math.floor((s % 3600) / 60)} min` : s >= 60 ? `${Math.floor(s / 60)} min ${s % 60} s` : `${s} s`),
};
const plural = (n, one, many) => `${fmt.int(n)} ${n === 1 ? one : many}`;
const mask = (m) => (m && m.length > 8 ? m.slice(0, 4) + '*'.repeat(m.length - 8) + m.slice(-4) : m);
const RC = {
  2001: ['Sucesso', 'ok'], 4010: ['Serviço negado', 'warn'], 4012: ['Crédito esgotado', 'warn'], 3002: ['Não entregue', 'bad'],
  3004: ['Sobrecarga', 'bad'], 3005: ['Loop', 'bad'], 5012: ['Falha interna', 'bad'], 5030: ['Assinante desconhecido', 'warn'],
  5031: ['Falha de tarifação', 'bad'], 5002: ['Sessão desconhecida', 'warn'], 5005: ['AVP ausente', 'bad'], transport: ['Erro de transporte', 'bad'],
};
const rcLabel = (rc) => (RC[rc] ? `${rc} · ${RC[rc][0]}` : String(rc));
const rcClass = (rc) => (RC[rc] ? RC[rc][1] : 'info');
const ZONES = { home: 'Rede própria', national: 'Roaming nacional', mercosul: 'Mercosul', world: 'Resto do mundo' };
const STATUS = { ACTIVE: ['Ativo', 'ok'], SUSPENDED: ['Suspenso', 'warn'] };
const statusPill = (s) => `<span class="status ${STATUS[s] ? STATUS[s][1] : 'bad'}">${esc(STATUS[s] ? STATUS[s][0] : s)}</span>`;
const css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));

let toastTimer;
function toast(msg, kind = '') {
  const t = $('#toast');
  t.textContent = msg;
  t.className = `toast show ${kind}`;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => t.classList.remove('show'), 3200);
}

// Random id for this browser: the server turns it into an anonymous nickname ("Tatu Vigilante")
// that other visitors see next to the actions taken from here. Nothing personal is sent.
const CID = (() => {
  const ok = (v) => typeof v === 'string' && /^[A-Za-z0-9_-]{8,64}$/.test(v);
  try { const v = localStorage.getItem('ocs-operator'); if (ok(v)) return v; } catch { /* storage unavailable */ }
  const raw = window.crypto && crypto.randomUUID ? crypto.randomUUID() : `${Math.random().toString(36).slice(2)}${Date.now().toString(36)}`;
  const v = raw.replace(/[^A-Za-z0-9_-]/g, '').slice(0, 40);
  try { localStorage.setItem('ocs-operator', v); } catch { /* ignore */ }
  return v;
})();

async function request(method, path, body) {
  const opts = { method, headers: { Accept: 'application/json', 'X-Operator-Id': CID } };
  if (body !== undefined) { opts.headers['Content-Type'] = 'application/json'; opts.body = JSON.stringify(body); }
  const res = await fetch(path, opts);
  const ct = res.headers.get('content-type') || '';
  const data = ct.includes('json') ? await res.json() : await res.text();
  if (!res.ok) throw new Error((data && data.error) || (data && data.title) || `HTTP ${res.status}`);
  return data;
}
const api = { get: (p) => request('GET', p), post: (p, b) => request('POST', p, b ?? {}) };

async function busy(btn, fn) {
  if (btn) { btn.classList.add('busy'); btn.disabled = true; }
  try { return await fn(); } catch (e) { toast(e.message, 'error'); return undefined; } finally { if (btn) { btn.classList.remove('busy'); btn.disabled = false; } }
}

function setLive(ok) {
  $('#live').classList.toggle('off', !ok);
  $('#live-text').textContent = ok ? 'ao vivo' : 'sem conexão';
  if (ok) $('#live-time').textContent = new Date().toLocaleTimeString('pt-BR', { hour12: false });
}

// mm:ss for the challenge clock
const mmss = (s) => { s = Math.max(0, Math.floor(s)); return `${String(Math.floor(s / 60)).padStart(2, '0')}:${String(s % 60).padStart(2, '0')}`; };
// Offset from the incident start, rounded so -0.4 s reads "0 s"
const offs = (s) => { const o = Math.round(s); return `${o > 0 ? '+' : o < 0 ? '−' : ''}${Math.abs(o)} s`; };
const secs = (s) => (s === null || s === undefined ? '—' : `${fmt.num(s, s < 10 ? 1 : 0)} s`);

// Re-render a block only when its shape changes; values that tick every second go to [data-f]
// fields, so buttons inside it are not replaced under the user's pointer.
function patch(el, key, build, fields = {}) {
  if (!el) return;
  if (el._key !== key) { el._key = key; el.innerHTML = build(); }
  for (const [k, v] of Object.entries(fields)) {
    const f = el.querySelector(`[data-f="${k}"]`);
    if (f && f.textContent !== v) f.textContent = v;
  }
}

// Activity from everyone watching: incidents opening and closing, other visitors' actions.
function notify(text, kind = 'info', who = '') {
  const box = $('#notify');
  const item = document.createElement('div');
  item.className = `note ${kind}`;
  item.innerHTML = `${who ? `<span class="who">${esc(who)}</span>` : ''}<span>${esc(text)}</span>`;
  box.prepend(item);
  while (box.children.length > 3) box.lastChild.remove();
  setTimeout(() => { item.classList.add('out'); setTimeout(() => item.remove(), 400); }, 6500);
}

const share = {
  url: () => `${location.origin}/`,
  linkedin() { window.open(`https://www.linkedin.com/sharing/share-offsite/?url=${encodeURIComponent(share.url())}`, '_blank', 'noopener'); },
  async copy(text, box) {
    try { await navigator.clipboard.writeText(text); toast('Texto copiado. Cole no post.'); return; } catch { /* clipboard blocked (iframe, http) */ }
    if (box) { box.focus(); box.select(); toast('Selecionei o texto: use Ctrl+C', 'error'); }
  },
  box(text) {
    return `<div class="share-box"><textarea readonly id="share-text">${esc(text)}</textarea>
      <div class="btn-row"><button class="btn primary" data-share="copy">${icon('copy')}Copiar texto</button><button class="btn" data-share="linkedin">${icon('share')}Compartilhar no LinkedIn</button></div></div>`;
  },
  bind(root, text) {
    $$('[data-share="copy"]', root).forEach((b) => b.addEventListener('click', () => share.copy(text, $('#share-text', root))));
    $$('[data-share="linkedin"]', root).forEach((b) => b.addEventListener('click', () => share.linkedin()));
  },
};

// ------------------------------------------------------------------------------ detail drawer
const sheet = $('#sheet');
function openSheet(title, html, eyebrow = '') {
  $('#sheet-title').textContent = title;
  $('#sheet-eyebrow').textContent = eyebrow;
  $('#sheet-body').innerHTML = html;
  if (!sheet.open) sheet.showModal();
  $('#sheet-body').scrollTop = 0;
  return $('#sheet-body');
}
$('#sheet-close').addEventListener('click', () => sheet.close());
sheet.addEventListener('click', (e) => { if (e.target === sheet) sheet.close(); });

// ------------------------------------------------------------------------------ charts
function niceMax(v) {
  if (v <= 0) return 1;
  const p = 10 ** Math.floor(Math.log10(v));
  const n = v / p;
  return (n <= 1 ? 1 : n <= 2 ? 2 : n <= 5 ? 5 : 10) * p;
}

function lineChart(el, points, series, opts = {}) {
  const W = Math.max(el.clientWidth, 240);
  const H = Math.max(el.clientHeight, 80);
  const pad = { l: 40, r: 8, t: 8, b: 20 };
  const iw = W - pad.l - pad.r;
  const ih = H - pad.t - pad.b;
  const n = points.length;
  const max = niceMax(Math.max(opts.min || 0, ...series.flatMap((s) => points.map((p) => Number(p[s.key]) || 0))));
  const x = (i) => pad.l + (n <= 1 ? 0 : (i / (n - 1)) * iw);
  const y = (v) => pad.t + ih - (Math.min(v, max) / max) * ih;
  let out = `<svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="none">`;
  for (let k = 0; k <= 2; k++) {
    const v = (max / 2) * k;
    out += `<g class="gl"><line x1="${pad.l}" x2="${W - pad.r}" y1="${y(v)}" y2="${y(v)}"/></g>`;
    out += `<g class="axis"><text x="${pad.l - 8}" y="${y(v) + 3}" text-anchor="end">${esc(opts.yfmt ? opts.yfmt(v) : nf(0).format(v))}</text></g>`;
  }
  out += `<g class="axis"><text x="${pad.l}" y="${H - 4}">-${n} s</text><text x="${W - pad.r}" y="${H - 4}" text-anchor="end">agora</text></g>`;
  const bw = Math.max(1, iw / Math.max(n, 1) - 1);
  for (const s of series) {
    if (s.type === 'bar') {
      points.forEach((p, i) => {
        const v = Number(p[s.key]) || 0;
        if (v > 0) out += `<rect x="${x(i) - bw / 2}" y="${y(v)}" width="${bw}" height="${pad.t + ih - y(v)}" rx="1" style="fill:${s.color};opacity:.85"/>`;
      });
      continue;
    }
    let d = '';
    let pen = false;
    points.forEach((p, i) => {
      const raw = p[s.key];
      if (raw === null || raw === undefined) { pen = false; return; }
      d += `${pen ? 'L' : 'M'}${x(i).toFixed(1)},${y(Number(raw)).toFixed(1)}`;
      pen = true;
    });
    if (s.area && d) {
      out += `<path d="${d}L${x(n - 1)},${pad.t + ih}L${x(0)},${pad.t + ih}Z" style="fill:${s.color};opacity:.12"/>`;
    }
    out += `<path d="${d}" style="fill:none;stroke:${s.color};stroke-width:2;stroke-linejoin:round"/>`;
  }
  if (opts.threshold) {
    const ty = y(opts.threshold.value);
    out += `<line x1="${pad.l}" x2="${W - pad.r}" y1="${ty}" y2="${ty}" style="stroke:${opts.threshold.color};stroke-dasharray:4 4"/>`;
    out += `<g class="axis"><text x="${W - pad.r}" y="${ty - 4}" text-anchor="end">${esc(opts.threshold.label)}</text></g>`;
  }
  out += `<line class="crosshair" x1="0" x2="0" y1="${pad.t}" y2="${pad.t + ih}" visibility="hidden"/>`;
  el.innerHTML = `${out}</svg><div class="tip" hidden></div>`;
  el._chart = { points, series, x, W, n, iw, pad, opts };
  if (!el._bound) {
    el._bound = true;
    el.addEventListener('mousemove', (e) => { el._hoverX = e.clientX - el.getBoundingClientRect().left; chartHover(el); });
    el.addEventListener('mouseleave', () => { el._hoverX = undefined; chartHover(el); });
  }
  chartHover(el);
}

function chartHover(el) {
  const c = el._chart;
  const line = $('.crosshair', el);
  const tip = $('.tip', el);
  if (!c || !line || !tip) return;
  if (el._hoverX === undefined || !c.n) { line.setAttribute('visibility', 'hidden'); tip.hidden = true; return; }
  const scale = c.W / Math.max(el.clientWidth, 1);
  const i = clamp(Math.round(((el._hoverX * scale - c.pad.l) / c.iw) * (c.n - 1)), 0, c.n - 1);
  const p = c.points[i];
  line.setAttribute('x1', c.x(i));
  line.setAttribute('x2', c.x(i));
  line.setAttribute('visibility', 'visible');
  const rows = c.series.map((s) => {
    const v = p[s.key];
    return `<div><i style="background:${s.color}"></i>${esc(s.label || s.key)}: <strong>${v === null || v === undefined ? '—' : esc(s.fmt ? s.fmt(v) : fmt.num(v, 1))}</strong></div>`;
  }).join('');
  tip.innerHTML = `<div class="muted">${p.t ? fmt.clock(p.t) : ''}</div>${rows}`;
  tip.hidden = false;
  const px = c.x(i) / scale;
  const left = px + 14 + tip.offsetWidth > el.clientWidth ? px - 14 - tip.offsetWidth : px + 14;
  tip.style.left = `${Math.max(0, left)}px`;
  tip.style.top = '4px';
}

function spark(points, key, color, type = 'line') {
  const n = points.length;
  if (!n) return '';
  const vals = points.map((p) => Number(p[key]) || 0);
  const max = Math.max(...vals, 1e-9);
  const W = 120;
  const H = 30;
  const x = (i) => (n <= 1 ? 0 : (i / (n - 1)) * W);
  const y = (v) => H - 2 - (v / max) * (H - 4);
  if (type === 'bar') {
    const bw = Math.max(0.6, W / n - 0.4);
    return `<svg class="spark" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" aria-hidden="true">${vals.map((v, i) => (v > 0 ? `<rect x="${x(i) - bw / 2}" y="${y(v)}" width="${bw}" height="${H - y(v)}" style="fill:${color}"/>` : '')).join('')}<line x1="0" x2="${W}" y1="${H - 0.5}" y2="${H - 0.5}" style="stroke:${color};opacity:.25"/></svg>`;
  }
  let d = '';
  let pen = false;
  points.forEach((p, i) => {
    const raw = p[key];
    if (raw === null || raw === undefined) { pen = false; return; }
    d += `${pen ? 'L' : 'M'}${x(i).toFixed(1)},${y(Number(raw)).toFixed(1)}`;
    pen = true;
  });
  if (!d) return `<svg class="spark" viewBox="0 0 ${W} ${H}" aria-hidden="true"></svg>`;
  return `<svg class="spark" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" aria-hidden="true"><path d="${d}L${W},${H}L0,${H}Z" style="fill:${color};opacity:.12"/><path d="${d}" style="fill:none;stroke:${color};stroke-width:1.6;vector-effect:non-scaling-stroke"/></svg>`;
}

function bars(el, entries, { color, format = (v) => v, label = (k) => k, cls } = {}) {
  if (!entries.length) { el.innerHTML = `<p class="empty">${icon('chart')}Sem dados ainda.</p>`; return; }
  const max = Math.max(...entries.map(([, v]) => v), 1);
  const tone = (k) => { const c = cls ? cls(k) : ''; return c === 'ok' || c === 'warn' || c === 'bad' ? `var(--${c})` : color || 'var(--accent)'; };
  el.innerHTML = `<div class="bars">${entries.map(([k, v]) => `
    <div class="bar-row"><span title="${esc(label(k))}">${esc(label(k))}</span>
      <div class="track"><div class="fill" style="width:${(v / max) * 100}%;background:${tone(k)}"></div></div>
      <span class="num">${esc(format(v))}</span></div>`).join('')}</div>`;
}

// ------------------------------------------------------------------------------ app state and shell
const state = { view: 'overview', info: null, overview: null, overviewAt: 0, slo: null, sloAt: 0, startedAt: 0, version: '', pulse: null, celebrated: 0 };

const NAV = {
  overview: ['Monitoramento', 'Visão geral'],
  sre: ['Monitoramento', 'SLO e alertas'],
  subscribers: ['Operação', 'Assinantes'],
  simulate: ['Operação', 'Simulador de rede'],
  chaos: ['Operação', 'Caos e carga'],
  tools: ['Diagnóstico', 'Ferramentas'],
};

// The footer keeps counting on every page, including the ones that do not poll the server.
function setUptime(version, uptimeS) {
  state.version = version;
  state.startedAt = Date.now() - uptimeS * 1000;
  renderUptime();
}
function renderUptime() {
  if (!state.startedAt) return;
  $('#st-uptime').textContent = `no ar há ${fmt.dur(Math.round((Date.now() - state.startedAt) / 1000))}`;
  $('#st-version').textContent = `v${state.version}`;
  $('#sb-version').textContent = `versão ${state.version}`;
}

// A node is judged by what it does (error and slow ratios at the edge), not only by the faults
// someone injected: that is how an on-call engineer sees it, and it still works while the
// challenge keeps the injected fault secret.
function nodeHealth(n) {
  if (!n.up) return ['bad', 'Fora do ar', 'down'];
  const sick = (n.err_pct_10s || 0) >= 2 || (n.slow_pct_10s || 0) >= 10;
  if (sick || n.fault_delay_ms || n.fault_error_pct) return ['warn', 'Degradado', 'degraded'];
  return ['ok', 'Operacional', 'up'];
}

const shell = {
  // Header badges and the status bar come from the live stream when it is connected, otherwise
  // from the same endpoints the pages use; a page that already fetched them is not asked again.
  async refresh(maxAge) {
    const now = Date.now();
    const jobs = [];
    if (now - state.overviewAt > maxAge) jobs.push(api.get('/api/overview').then((ov) => { state.overview = ov; state.overviewAt = Date.now(); }));
    if (!live.connected && now - state.sloAt > maxAge) jobs.push(api.get('/api/slo').then((s) => { state.slo = s; state.sloAt = Date.now(); }));
    await Promise.all(jobs);
    this.render();
  },
  alerts(n, pages, names) {
    ['#alert-badge', '#nav-alerts', '#bnav-alerts'].forEach((id) => { const b = $(id); b.hidden = !n; b.textContent = n; });
    $('#alert-btn').setAttribute('aria-label', n ? `${plural(n, 'alerta disparado', 'alertas disparados')}${pages ? `, ${pages} page` : ''}` : 'Nenhum alerta disparado');
    $('#alert-btn').title = n ? names.join(', ') : 'Nenhum alerta disparado';
  },
  render() {
    const ov = state.overview;
    const slo = state.slo;
    if (live.connected && state.pulse) {
      const h = state.pulse.health;
      this.alerts(h.alerts, h.pages, h.alert_names);
    } else if (slo) {
      this.alerts(slo.firing.length, slo.firing.filter((a) => a.severity === 'page').length, slo.firing.map((a) => a.alert));
    }
    if (ov) {
      const up = ov.nodes.filter((x) => x.up).length;
      const degraded = ov.nodes.some((x) => x.up && nodeHealth(x)[0] !== 'ok');
      const tone = up < ov.nodes.length ? 'bad' : degraded ? 'warn' : 'ok';
      $('#st-nodes').innerHTML = `<span class="dot ${tone}"></span>OCS ${up}/${ov.nodes.length} no ar${degraded ? ' · degradado' : ''}`;
      const ups = ov.dra.upstreams;
      $('#st-dra').innerHTML = `<span class="dot ${ups.every((u) => u.up) ? 'ok' : 'warn'}"></span>DRA :${ov.dra.port} · ${ups.filter((u) => u.up).length}/${ups.length} upstreams`;
      $('#st-sessions').textContent = plural(ov.kpi.active_sessions, 'sessão ativa', 'sessões ativas');
      $('#st-traffic').textContent = `tráfego de fundo ${ov.traffic_sps} sessões/s`;
      setUptime(ov.version, ov.uptime_s);
    }
  },
};

// ------------------------------------------------------------------------------ overview
const overview = {
  async refresh() {
    const [ov, series] = await Promise.all([api.get('/api/overview'), api.get('/api/series?seconds=120')]);
    state.overview = ov;
    state.overviewAt = Date.now();
    this.kpis(ov, series);
    const brl = (v) => fmt.brl(v);
    lineChart($('#chart-tps'), series, [
      { key: 'tps', label: 'req/s', color: css('--accent'), area: true, fmt: (v) => fmt.int(v) },
      { key: 'errors', label: 'erros', color: css('--bad'), type: 'bar', fmt: (v) => fmt.int(v) },
    ], { min: 5 });
    lineChart($('#chart-p99'), series, [{ key: 'p99', label: 'p99', color: css('--accent-2'), fmt: fmt.ms }], {
      min: 60, yfmt: (v) => `${nf(0).format(v)} ms`, threshold: { value: 50, color: css('--warn'), label: 'SLO 50 ms' },
    });
    $('#chart-legend').innerHTML = `<span class="legend"><span><i style="background:${css('--accent')}"></i>req/s</span><span><i style="background:${css('--bad')}"></i>erros</span><span><i style="background:${css('--accent-2')}"></i>p99</span></span>`;
    impact.render(state.pulse);
    this.topology(ov);
    this.nodes(ov);
    const zones = Object.entries(ov.revenue_by_zone);
    $('#rev-total').textContent = fmt.brl(zones.reduce((a, [, v]) => a + v, 0));
    bars($('#rev-zone'), zones, { format: brl, label: (k) => ZONES[k] || k, color: 'var(--ok)' });
    bars($('#rc-dist'), Object.entries(ov.result_codes_60s), { format: fmt.int, label: rcLabel, cls: rcClass });
    $('#events').innerHTML = ov.events.map(eventRow).join('') || '<li class="muted">Nenhum evento.</li>';
    const slider = $('#traffic');
    const locked = ov.challenge && ov.challenge.status === 'running';
    slider.disabled = Boolean(locked);
    slider.title = locked ? 'Fixo durante o desafio do plantão' : '';
    if (document.activeElement !== slider) { slider.value = ov.traffic_sps; $('#traffic-val').textContent = ov.traffic_sps; }
    setUptime(ov.version, ov.uptime_s);
  },
  kpis(ov, series) {
    const k = ov.kpi;
    const avail = k.success_pct >= 99.95 ? 'good' : k.success_pct >= 99 ? 'warn' : 'bad';
    const lat = k.p99_ms <= 50 ? 'good' : k.p99_ms <= 200 ? 'warn' : 'bad';
    const split = (key) => {
      const vals = ov.nodes.map((n) => Number(n[key]) || 0);
      const total = vals.reduce((a, b) => a + b, 0);
      return `<div class="split">${vals.map((v) => `<i style="width:${total ? (v / total) * 100 : 0}%"></i>`).join('')}</div>
        <div class="split-legend">${ov.nodes.map((n, i) => `<span><b class="sw${i}"></b>${esc(n.name)} ${fmt.int(vals[i])}</span>`).join('')}</div>`;
    };
    const unit = (v, u) => `${v}<small>${u}</small>`;
    const items = [
      ['Vazão', unit(fmt.num(k.tps, 1), 'req/s'), 'CCR nos últimos 10 s', '', 'activity', spark(series, 'tps', css('--accent'))],
      ['Sucesso', fmt.pct(k.success_pct, 2), 'SLI de disponibilidade · 60 s', avail, 'check', spark(series, 'errors', css('--bad'), 'bar')],
      ['Latência p99', fmt.ms(k.p99_ms), `p50 ${fmt.ms(k.p50_ms)} · SLO 50 ms`, lat, 'clock', spark(series, 'p99', css('--accent-2'))],
      ['Sessões ativas', fmt.int(k.active_sessions), plural(k.active_reservations, 'reserva aberta', 'reservas abertas'), '', 'phone', split('active_sessions')],
      ['Receita tarifada', fmt.brl(k.revenue_brl), `${fmt.int(k.subscribers)} assinantes`, '', 'coin', spark(series, 'revenue', css('--ok'))],
      ['CDRs', fmt.int(k.cdrs), `failovers ${fmt.int(k.failovers)} · expiradas ${fmt.int(k.expired_reservations)}`, '', 'file', split('cdrs')],
    ];
    $('#kpis').innerHTML = items.map(([l, v, h, c, ico, extra]) => `<div class="kpi ${c}">
      <div class="kpi-top"><span class="kpi-label">${l}</span><span class="kpi-ico">${icon(ico)}</span></div>
      <div class="kpi-value">${v}</div><div class="kpi-hint" title="${esc(h)}">${h}</div>${extra}</div>`).join('');
  },
  nodes(ov) {
    const share = ov.by_node_60s;
    const total = Object.values(share).reduce((a, b) => a + b, 0) || 0;
    const fault = (n) => (n.fault_hidden ? '<span class="pill warn">oculta · desafio</span>'
      : [n.fault_delay_ms ? `+${n.fault_delay_ms} ms` : '', n.fault_error_pct ? `${fmt.num(n.fault_error_pct, n.fault_error_pct % 1 ? 1 : 0)}% 5012` : ''].filter(Boolean).join(' · ') || '<span class="muted">—</span>');
    const ratio = (v, warnAt) => (!v ? '<span class="muted">0%</span>' : `<span class="pill ${v >= warnAt * 5 ? 'bad' : v >= warnAt ? 'warn' : ''}">${fmt.num(v, v % 1 ? 1 : 0)}%</span>`);
    const rows = ov.nodes.map((n) => {
      const [cls, label] = nodeHealth(n);
      const pct = total ? Math.round(((share[n.origin_host] || 0) / total) * 100) : 0;
      return `<tr><td class="strong"><span class="mono">${esc(n.name)}</span><span class="cell-sub mono">${esc(n.origin_host)}</span></td>
        <td><span class="status ${cls}">${label}</span></td>
        <td class="num">${n.up ? ratio(n.err_pct_10s, 2) : '—'}</td><td class="num">${n.up ? ratio(n.slow_pct_10s, 10) : '—'}</td>
        <td class="num">${fmt.int(n.active_sessions)}</td><td class="num">${fmt.int(n.peers)}</td><td class="num">${fmt.int(n.requests)}</td><td class="num">${fmt.int(n.cdrs)}</td>
        <td>${fault(n)}</td><td><div class="share"><div class="track"><div class="fill" style="width:${pct}%"></div></div><span class="num">${pct}%</span></div></td></tr>`;
    }).join('');
    const ups = ov.dra.upstreams;
    const upOk = ups.filter((u) => u.up).length;
    const dra = `<tr><td class="strong"><span class="mono">dra</span><span class="cell-sub mono">${esc(ov.dra.origin_host)}</span></td>
      <td><span class="status ${upOk === ups.length ? 'ok' : 'warn'}">${upOk === ups.length ? 'Operacional' : 'Failover'}</span></td>
      <td class="num muted">—</td><td class="num muted">—</td>
      <td class="num muted">—</td><td class="num">${fmt.int(upOk)}/${fmt.int(ups.length)}</td><td class="num muted">—</td><td class="num muted">—</td>
      <td class="muted">${plural(ov.dra.clients, 'cliente', 'clientes')} · porta ${ov.dra.port}</td><td><span class="muted small">${ups.map((u) => `${esc(u.name.split('.')[0])} ${u.up ? `${fmt.int(u.inflight)} em voo` : 'sem conexão'}`).join(' · ')}</span></td></tr>`;
    $('#nodes').innerHTML = `<table><thead><tr><th>Nó</th><th>Situação</th><th class="num" title="CCRs com falha nos últimos 10 s">Erros 10 s</th><th class="num" title="CCRs acima de 50 ms nos últimos 10 s">Lentas 10 s</th><th class="num">Sessões</th><th class="num">Peers</th><th class="num">Requisições</th><th class="num">CDRs</th><th>Falha injetada</th><th>Tráfego 60 s</th></tr></thead><tbody>${rows}${dra}</tbody></table>`;
  },
  topology(ov) {
    const share = ov.by_node_60s;
    const total = Object.values(share).reduce((a, b) => a + b, 0) || 1;
    const node = (name) => ov.nodes.find((n) => n.name === name);
    const status = (n) => nodeHealth(n)[2];
    const sub = (n) => (!n.up ? 'fora do ar' : n.err_pct_10s >= 2 ? `${fmt.num(n.err_pct_10s, 0)}% com erro` : n.slow_pct_10s >= 10 ? `${fmt.num(n.slow_pct_10s, 0)}% lentas` : plural(n.active_sessions, 'sessão', 'sessões'));
    const up = Object.fromEntries(ov.dra.upstreams.map((u) => [u.name, u.up]));
    const a = node('ocs-a'); const b = node('ocs-b');
    const pa = Math.round(((share['ocs-a.ocs.lab'] || 0) / total) * 100);
    const pb = Math.round(((share['ocs-b.ocs.lab'] || 0) / total) * 100);
    const link = (d, ok, active) => `<path class="topo-link ${!ok ? 'down' : active ? '' : 'idle'}" d="${d}"/>`;
    const box = (x, y, w, h, title, subtitle, cls = 'up') => `<g class="topo-node ${cls}"><rect x="${x}" y="${y}" width="${w}" height="${h}" rx="10"/><text x="${x + w / 2}" y="${y + h / 2 - 2}" text-anchor="middle">${esc(title)}</text><text class="sub" x="${x + w / 2}" y="${y + h / 2 + 12}" text-anchor="middle">${esc(subtitle)}</text></g>`;
    const tps = ov.kpi.tps > 0;
    $('#topology').innerHTML = `<svg viewBox="0 0 384 228" role="img" aria-label="Topologia: clientes, DRA e dois nós OCS com saldo compartilhado">
      ${link('M94 74 H128', true, tps)}
      ${link('M214 66 C232 66 232 33 250 33', up['ocs-a.ocs.lab'] !== false && a.up, pa > 0)}
      ${link('M214 82 C232 82 232 115 250 115', up['ocs-b.ocs.lab'] !== false && b.up, pb > 0)}
      ${link('M310 138 V176', b.up, b.up)}
      ${link('M370 33 H379 V196 H370', a.up, a.up)}
      ${box(6, 52, 88, 44, 'PGW · SMF', plural(ov.dra.clients, 'conexão', 'conexões'))}
      ${box(128, 52, 86, 44, 'DRA', `porta ${ov.dra.port}`)}
      ${box(250, 10, 120, 46, 'ocs-a', sub(a), status(a))}
      ${box(250, 92, 120, 46, 'ocs-b', sub(b), status(b))}
      ${box(250, 176, 120, 40, 'Saldo (ABMF)', plural(ov.kpi.active_reservations, 'reserva', 'reservas'))}
      <g class="axis"><text x="232" y="44" text-anchor="middle">${pa}%</text><text x="232" y="112" text-anchor="middle">${pb}%</text></g>
    </svg>`;
  },
};

const EVENT_KIND = {
  chaos: ['caos', 'bad'], load: ['carga', 'info'], info: ['info', 'ok'], challenge: ['desafio', 'warn'], incident: ['incidente', 'bad'], recovery: ['recuperado', 'ok'], login: ['entrou', 'info'],
};
function eventRow(e) {
  const [label, cls] = EVENT_KIND[e.kind] || [e.kind, ''];
  const me = e.actor && e.actor === live.handle;
  const who = e.actor && (me || !e.text.startsWith(e.actor)) ? `<span class="actor">${esc(me ? `${e.actor} (você)` : e.actor)}</span>` : '';
  return `<li><span class="when">${fmt.clock(e.t)}</span><span class="pill ${cls}">${label}</span><span>${who}${esc(e.text)}</span></li>`;
}

// ------------------------------------------------------------------------------ business impact (live)
const impact = {
  render(p) {
    const i = p && p.impact;
    if (!i) return;
    const risk = i.failed_ccr > 0;
    const tone = !risk ? 'good' : i.revenue_at_risk_pct >= 2 ? 'bad' : 'warn';
    const cards = [
      ['rev', 'Receita tarifada', fmt.brl(i.revenue_per_min_brl), 'por minuto, agora', ''],
      ['risk', 'Receita em risco', fmt.brl(i.revenue_at_risk_per_min_brl), risk ? `${fmt.pct(i.revenue_at_risk_pct, 2)} das CCRs falhando` : 'nenhuma CCR falhando', tone],
      ['subs', 'Clientes afetados', fmt.int(i.affected_subscribers), `de ${fmt.int(i.active_subscribers)} ativos no último minuto`, tone],
      ['scale', 'Na escala de uma operadora', fmt.brl(i.at_scale_brl_per_min), 'por minuto, na mesma proporção sobre R$ 1 bi/ano de receita pré-paga', risk ? tone : ''],
    ];
    const fields = {};
    cards.forEach(([id, , v, h]) => { fields[`${id}-v`] = v; fields[`${id}-h`] = h; });
    patch($('#impact'), cards.map((c) => c[4]).join(), () => cards.map(([id, k, , , c]) => `<div class="stat ${c}"><div class="k">${k}</div><div class="v" data-f="${id}-v"></div><div class="h" data-f="${id}-h"></div></div>`).join(''), fields);

    const inc = p.incident;
    const st = p.incident_stats || {};
    const el = $('#impact-status');
    if (inc) {
      patch(el, `inc-${inc.id}-${inc.detected_by || ''}`, () => `<span class="status bad">Incidente #${inc.id} em andamento</span><span data-f="d"></span>
        <span>${inc.detected_by ? `detectado em ${secs(inc.ttd_s)} por <code>${esc(inc.detected_by)}</code>` : 'ainda não paginou'}</span>
        <span class="spacer"></span><a class="btn small" href="#sre">${icon('alert')}Ver incidente</a>`,
      { d: `há ${fmt.dur(Math.round(inc.duration_s))} · ${fmt.int(inc.failed_ccr)} CCRs com falha · ${fmt.brl(inc.revenue_at_risk_brl)} em risco` });
    } else {
      const last = p.last_incident;
      patch(el, `ok-${last ? last.id : 0}-${st.mttr_s}-${st.mttd_s}`, () => `<span class="status ok">Operação normal</span>
        ${last ? `<span>último incidente #${last.id}: recuperado em ${secs(last.ttr_s)}${last.resolved_by ? ` (${esc(last.resolved_by)})` : ''}</span>` : '<span class="muted">nenhum incidente desde que o contêiner subiu</span>'}
        ${st.mttd_s ? `<span class="pill">MTTD médio ${secs(st.mttd_s)}</span>` : ''}${st.mttr_s ? `<span class="pill">MTTR médio ${secs(st.mttr_s)}</span>` : ''}
        <span class="spacer"></span><button class="btn small primary" data-play>${icon('bell')}Quebrar e consertar</button>`);
    }
  },
};
$('#impact-status').addEventListener('click', (e) => { const b = e.target.closest('[data-play]'); if (b) challengeUi.start(b); });

// ------------------------------------------------------------------------------ incident / challenge banner (every page)
const banner = {
  render(p) {
    const el = $('#live-banner');
    const ch = p.challenge;
    const inc = p.incident;
    const last = p.last_incident;
    if (ch && ch.status === 'running') {
      el.hidden = false;
      el.className = 'live-banner warn';
      patch(el, `ch-${ch.id}-${ch.mistakes}`, () => `${icon('bell')}<strong>Desafio do plantão #${ch.id}</strong><span class="timer" data-f="t"></span>
        <span class="hide-sm">${esc(ch.started_by)} assumiu o pager. Um nó está doente: ache e cure.</span>
        ${ch.mistakes ? `<span class="pill bad">+${ch.mistakes * ch.penalty_s} s de penalidade</span>` : ''}
        <span class="spacer"></span><a class="btn small" href="#overview">Saúde dos nós</a><a class="btn small primary" href="#chaos">${icon('zap')}Curar</a>`, { t: mmss(ch.elapsed_s) });
    } else if (inc) {
      el.hidden = false;
      el.className = 'live-banner bad';
      patch(el, `inc-${inc.id}-${inc.detected_by || ''}`, () => `${icon('alert')}<strong>Incidente #${inc.id}</strong><span data-f="d"></span><span class="hide-sm" data-f="i"></span>
        ${inc.detected_by ? `<span class="pill bad hide-sm">${esc(inc.detected_by)}</span>` : '<span class="pill warn hide-sm">ainda não paginou</span>'}
        <span class="spacer"></span><a class="btn small" href="#sre">Ver</a>`,
      { d: `${inc.kind} · há ${fmt.dur(Math.round(inc.duration_s))}`, i: `${fmt.int(inc.failed_ccr)} CCRs com falha · ${fmt.brl(inc.revenue_at_risk_brl)} em risco` });
    } else if (last && last.resolved_at && p.t - last.resolved_at < 25) {
      el.hidden = false;
      el.className = 'live-banner ok';
      patch(el, `done-${last.id}`, () => `${icon('check')}<strong>Incidente #${last.id} encerrado</strong>
        <span>recuperado em ${secs(last.ttr_s)}${last.ttd_s !== null ? ` · detectado em ${secs(last.ttd_s)}` : ''}</span>
        <span class="spacer"></span><button class="btn small" data-pm="${last.id}">${icon('file')}Postmortem</button>`);
    } else {
      el.hidden = true;
      el._key = '';
    }
  },
};
$('#live-banner').addEventListener('click', (e) => { const b = e.target.closest('[data-pm]'); if (b) incidents.open(Number(b.dataset.pm)); });

$('#traffic').addEventListener('input', (e) => { $('#traffic-val').textContent = e.target.value; });
$('#traffic').addEventListener('change', async (e) => {
  const r = await busy(null, () => api.post('/api/traffic', { sps: Number(e.target.value) }));
  if (r !== undefined) toast(`Tráfego de fundo: ${e.target.value} sessões/s`);
});

// ------------------------------------------------------------------------------ simulator
const sim = {
  mode: 'gy', session: null, unit: 'bytes', granted: 0, nchf: { ref: null, seq: 0, granted: 0 }, step: 0,
  async init() {
    if (this.ready) return;
    this.ready = true;
    try {
      const subs = await api.get('/api/subscribers?limit=8');
      const label = {
        '5511990000001': 'R$ 50 + pacotes de dados, voz e SMS',
        '5511990000002': 'R$ 0,50 · mostra Final-Unit-Indication',
        '5511990000003': 'suspenso · mostra 4010',
        '5511990000004': 'sem saldo · mostra 4012',
      };
      $('#sim-msisdn').innerHTML = subs.items.map((s) => `<option value="${s.msisdn}">${s.msisdn} · ${esc(label[s.msisdn] || `sintético · ${fmt.brl(s.balance_brl)}`)}</option>`).join('');
    } catch (e) { this.ready = false; throw e; }
    this.clear();
    this.renderUsed();
    this.refreshBalance();
  },
  setMode(mode) {
    this.mode = mode;
    $$('.seg[data-sim]').forEach((b) => b.setAttribute('aria-selected', String(b.dataset.sim === mode)));
    $$('.sim-only').forEach((el) => { el.hidden = !el.classList.contains(mode); });
    this.renderUsed();
  },
  usedValue() {
    const pct = Number($('#sim-used').value) / 100;
    const granted = this.mode === 'nchf' ? this.nchf.granted : this.granted;
    return Math.round(granted * pct);
  },
  renderUsed() {
    const pct = $('#sim-used').value;
    const granted = this.mode === 'nchf' ? this.nchf.granted : this.granted;
    const unit = this.mode === 'nchf' ? 'bytes' : this.unit;
    $('#sim-used-val').textContent = granted ? `${pct}% da cota (${fmt.units(this.usedValue(), unit)})` : `${pct}% da cota concedida`;
  },
  clear() {
    this.step = 0;
    const nodes = this.mode === 'nchf' ? ['SMF (5G)', '—', 'CHF · ocs-a'] : ['PGW / SMSC', 'DRA', 'OCS'];
    $('#ladder').innerHTML = `<div class="ladder-head">${nodes.map((n) => `<span>${esc(n)}</span>`).join('')}</div><p class="empty" id="ladder-empty">${icon('flow')}Envie a primeira mensagem para ver o fluxo.</p>`;
    $('#sim-explain').innerHTML = '';
  },
  arrow(from, to, label, cls, onClick) {
    const dir = to > from ? 'right' : 'left';
    const seg = Math.abs(to - from) > 1 ? 'seg-all' : `seg-${Math.min(from, to) + 1}`;
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = `msg ${cls} enter`;
    btn.innerHTML = `<div class="arrow ${dir} ${seg}"><span class="arrow-label">${esc(label)}</span></div>`;
    btn.setAttribute('aria-label', `${label}: ver detalhes`);
    btn.addEventListener('click', onClick);
    return btn;
  },
  renderStep(step, kind = 'gy') {
    $('#ladder-empty')?.remove();
    const lad = $('#ladder');
    this.step += 1;
    const sep = document.createElement('div');
    sep.className = 'step-sep';
    if (step.error) {
      sep.textContent = `${step.label} · falha de transporte: ${step.error}`;
      lad.append(sep);
      return;
    }
    const ocs = (step.ocs || '').split('.')[0] || 'OCS';
    sep.innerHTML = `#${this.step} · ${esc(step.label)} · ${fmt.ms(step.ms)} · atendido por <strong>${esc(ocs)}</strong>`;
    lad.append(sep);
    const rc = step.mscc_result_code && step.mscc_result_code !== 2001 ? step.mscc_result_code : step.result_code;
    const ansCls = rc === 2001 ? 'ans' : [4010, 4012, 5030].includes(rc) ? 'warn' : 'err';
    const ansLabel = `${step.answer && step.answer.name ? step.answer.name : 'CCA'} ${rc}`;
    const showReq = () => this.showMessage(`${step.label} enviado pelo cliente`, step.request, step);
    const showAns = () => this.showMessage(`Resposta ${rcLabel(rc)}`, step.answer, step);
    if (step.ocs === 'dra-1.ocs.lab') {
      lad.append(this.arrow(0, 1, step.label, 'req', showReq), this.arrow(1, 0, `${ansLabel} (DRA)`, ansCls, showAns));
    } else {
      lad.append(
        this.arrow(0, 1, step.label, 'req', showReq),
        this.arrow(1, 2, step.label, 'req', showReq),
        this.arrow(2, 1, ansLabel, ansCls, showAns),
        this.arrow(1, 0, ansLabel, ansCls, showAns),
      );
    }
    lad.lastElementChild.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
    if (step.balance) this.balance(step.balance);
    this.explain(step, kind);
  },
  balance(b) {
    $('#sim-balance').innerHTML = [
      ['Saldo', fmt.brl(b.balance_brl)], ['Dados', `${fmt.num(b.data_mib, 1)} MiB`],
      ['Voz', `${fmt.num(b.voice_min, 1)} min`], ['SMS', fmt.int(b.sms)],
    ].map(([k, v]) => `<div class="b"><div class="k">${k}</div><div class="v">${v}</div></div>`).join('') +
      `<div class="b wide"><div class="k">Situação</div><div class="v">${statusPill(b.status)}<span class="muted small">${plural(b.reservations, 'reserva aberta', 'reservas abertas')}</span></div></div>`;
  },
  explain(step, kind) {
    const items = [];
    const rc = step.mscc_result_code || step.result_code;
    if (kind === 'event') {
      if (step.cost_brl !== undefined) items.push(['info', 'Cost-Information', `${fmt.brl6(step.cost_brl)} (Value-Digits × 10^Exponent, moeda 986 = BRL)`]);
      if (step.check_balance) items.push([step.check_balance === 'ENOUGH_CREDIT' ? 'ok' : 'warn', 'Check-Balance-Result', step.check_balance]);
    }
    if (rc === 2001 && step.granted !== undefined && kind === 'gy') items.push(['ok', 'Granted-Service-Unit', `${fmt.units(step.granted, this.unit)} reservados no saldo (reserva em duas fases)`]);
    if (step.validity_time) items.push(['info', 'Validity-Time', `${step.validity_time} s: o PGW precisa reportar antes disso, senão a reserva expira e volta ao saldo`]);
    if (step.quota_threshold) items.push(['info', 'Quota-Threshold', `reportar quando restar ${fmt.units(step.quota_threshold, this.unit)} (evita interrupção)`]);
    if (step.final_unit) items.push(['warn', 'Final-Unit-Indication', 'TERMINATE: última cota; ao consumi-la o PGW encerra a sessão']);
    if (step.tariff_time_change) items.push(['info', 'Tariff-Time-Change', `o preço muda às ${new Date(step.tariff_time_change).toLocaleString('pt-BR')}; o uso é reportado separado antes/depois`]);
    if (rc === 4012) items.push(['warn', '4012 CREDIT_LIMIT_REACHED', 'sem saldo: o PGW bloqueia ou redireciona para recarga']);
    if (rc === 4010) items.push(['warn', '4010 END_USER_SERVICE_DENIED', 'assinante suspenso: serviço negado']);
    if (rc === 3002) items.push(['bad', '3002 UNABLE_TO_DELIVER', 'o DRA não alcançou o OCS que tem a sessão (Destination-Host)']);
    if (rc === 5012) items.push(['bad', '5012 UNABLE_TO_COMPLY', 'falha interna (injetada em Caos e carga)']);
    if (step.ocs && step.ocs !== 'dra-1.ocs.lab') items.push(['info', 'Roteamento', `${step.ocs.split('.')[0]} escolhido pelo DRA por afinidade de assinante (rendezvous hashing); CCR-U/T seguem por Destination-Host`]);
    this.renderExplain(items);
  },
  renderExplain(items) {
    $('#sim-explain').innerHTML = items.map(([c, k, v]) => `<div class="item"><span class="pill ${c}">${esc(k)}</span><span>${esc(v)}</span></div>`).join('');
  },
  showMessage(title, tree, step) {
    const node = (a) => `<li><span class="n">${esc(a.name)}</span> <span class="c">(${a.code}${a.vendor ? `, vendor ${a.vendor}` : ''})</span>${a.avps ? `<ul>${a.avps.map(node).join('')}</ul>` : `: <span class="v">${esc(typeof a.value === 'object' ? JSON.stringify(a.value) : a.value)}</span>`}</li>`;
    const flags = Object.entries(tree.flags).filter(([, v]) => v).map(([k]) => k).join('') || '—';
    openSheet(title, `
      <dl class="kv">
        <dt>Comando</dt><dd>${esc(tree.name)} (${tree.command_code}), aplicação ${tree.application_id} (Credit-Control)</dd>
        <dt>Flags</dt><dd>${esc(flags)}</dd><dt>Hop-by-Hop</dt><dd class="mono">${esc(tree.hop_by_hop)}</dd>
        <dt>End-to-End</dt><dd class="mono">${esc(tree.end_to_end)}</dd><dt>Tamanho</dt><dd>${tree.length} bytes</dd>
        <dt>Latência</dt><dd>${fmt.ms(step.ms)} ida e volta</dd><dt>Caminho</dt><dd>${esc((step.path || []).join(' → '))}</dd>
      </dl>
      <div class="section-title">AVPs</div>
      <div class="avp-tree"><ul>${tree.avps.map(node).join('')}</ul></div>`, 'Mensagem Diameter');
  },
  async gyOpen(btn) {
    const body = { msisdn: $('#sim-msisdn').value, service: $('#sim-service').value, location: $('#sim-location').value, when: $('#sim-when').value };
    const r = await busy(btn, () => api.post('/api/sim/session', body));
    if (!r) return;
    this.session = r.session.closed ? null : r.session;
    this.unit = r.session.unit;
    this.granted = r.session.granted;
    this.renderStep(r.step);
    this.syncButtons();
    this.renderUsed();
  },
  async gyUpdate(btn, terminate) {
    if (!this.session) return;
    const r = await busy(btn, () => api.post('/api/sim/update', { session_id: this.session.id, used: this.usedValue(), terminate }));
    if (!r) return;
    this.session = r.session.closed ? null : r.session;
    this.granted = r.session.granted;
    this.renderStep(r.step);
    if (r.session.closed) toast(terminate ? 'Sessão encerrada: CDR gerado' : 'Sessão encerrada pelo OCS');
    this.syncButtons();
    this.renderUsed();
  },
  syncButtons() {
    const open = !!this.session;
    $('#gy-open').disabled = open;
    $('#gy-update').disabled = !open || (this.session.final_unit && this.granted === 0);
    $('#gy-term').disabled = !open;
    $('#nchf-update').disabled = !this.nchf.ref;
    $('#nchf-release').disabled = !this.nchf.ref;
    $('#nchf-create').disabled = !!this.nchf.ref;
  },
  async nchfCall(btn, operation) {
    const body = { msisdn: $('#sim-msisdn').value, operation, ref: this.nchf.ref, used: this.usedValue(), seq: this.nchf.seq };
    const r = await busy(btn, () => api.post('/api/sim/nchf', body));
    if (!r) return;
    this.nchf.seq += 1;
    if (operation === 'create' && r.status === 201) this.nchf.ref = r.ref;
    if (operation === 'release' || r.status >= 400) { this.nchf.ref = null; this.nchf.seq = 0; }
    const info = r.response && r.response.multipleUnitInformation && r.response.multipleUnitInformation[0];
    this.nchf.granted = info && info.grantedUnit ? info.grantedUnit.totalVolume || 0 : 0;
    $('#ladder-empty')?.remove();
    this.step += 1;
    const lad = $('#ladder');
    const sep = document.createElement('div');
    sep.className = 'step-sep';
    sep.innerHTML = `#${this.step} · ${esc(operation)} · ${fmt.ms(r.ms)} · HTTP/1.1 JSON`;
    const show = () => openSheet(`${r.method} ${r.path}`, `
      <dl class="kv"><dt>Status</dt><dd>${r.status}</dd><dt>Location</dt><dd class="mono">${esc(r.location || '—')}</dd><dt>Latência</dt><dd>${fmt.ms(r.ms)}</dd></dl>
      <div class="section-title">Requisição (ChargingDataRequest)</div><pre class="block">${esc(JSON.stringify(r.request, null, 2))}</pre>
      <div class="section-title">Resposta</div><pre class="block">${esc(r.response ? JSON.stringify(r.response, null, 2) : '(sem corpo)')}</pre>`, 'Nchf_ConvergedCharging');
    const cls = r.status < 300 ? 'ans' : r.status < 500 ? 'warn' : 'err';
    lad.append(sep, this.arrow(0, 2, `POST …/${operation === 'create' ? 'chargingdata' : operation}`, 'req', show), this.arrow(2, 0, `${r.status} ${info ? info.resultCode || '' : ''}`, cls, show));
    const items = [['info', 'Nchf_ConvergedCharging', 'API 5G (TS 32.291) sobre o mesmo domínio de tarifação do Gy: mesma reserva, mesmo saldo, mesmos CDRs']];
    if (info && info.grantedUnit) items.push(['ok', 'grantedUnit', fmt.bytes(info.grantedUnit.totalVolume)]);
    if (info && info.validityTime) items.push(['info', 'validityTime', `${info.validityTime} s`]);
    if (info && info.finalUnitIndication) items.push(['warn', 'finalUnitIndication', 'TERMINATE']);
    if (r.response && r.response.cause) items.push(['bad', r.response.cause, r.response.title || '']);
    this.renderExplain(items);
    this.syncButtons();
    this.renderUsed();
    this.refreshBalance();
  },
  async event(btn, action) {
    const r = await busy(btn, () => api.post('/api/sim/event', { msisdn: $('#sim-msisdn').value, action, location: $('#sim-location').value }));
    if (r) this.renderStep(r, 'event');
  },
  async refreshBalance() {
    try { this.balance(await api.get(`/api/subscribers/${$('#sim-msisdn').value}`)); } catch { /* ignore */ }
  },
};

$$('.seg[data-sim]').forEach((b) => b.addEventListener('click', () => { sim.setMode(b.dataset.sim); sim.clear(); }));
$('#sim-used').addEventListener('input', () => sim.renderUsed());
$('#sim-msisdn').addEventListener('change', () => { sim.session = null; sim.nchf = { ref: null, seq: 0, granted: 0 }; sim.granted = 0; sim.syncButtons(); sim.refreshBalance(); });
$('#gy-open').addEventListener('click', (e) => sim.gyOpen(e.currentTarget));
$('#gy-update').addEventListener('click', (e) => sim.gyUpdate(e.currentTarget, false));
$('#gy-term').addEventListener('click', (e) => sim.gyUpdate(e.currentTarget, true));
$('#nchf-create').addEventListener('click', (e) => sim.nchfCall(e.currentTarget, 'create'));
$('#nchf-update').addEventListener('click', (e) => sim.nchfCall(e.currentTarget, 'update'));
$('#nchf-release').addEventListener('click', (e) => sim.nchfCall(e.currentTarget, 'release'));
$$('[data-event]').forEach((b) => b.addEventListener('click', (e) => sim.event(e.currentTarget, b.dataset.event)));
$('#sim-clear').addEventListener('click', () => sim.clear());

// ------------------------------------------------------------------------------ subscribers
const subscribers = {
  timer: null,
  async refresh() {
    const q = $('#sub-q').value.trim();
    const r = await api.get(`/api/subscribers?limit=30&q=${encodeURIComponent(q)}`);
    $('#nav-subs').textContent = fmt.int(r.total);
    $('#sub-count').textContent = `${fmt.int(r.matches)} de ${fmt.int(r.total)} assinantes${r.matches > r.items.length ? ` · mostrando ${r.items.length}` : ''}`;
    const rows = r.items.map((s) => `
      <tr class="clickable" tabindex="0" data-id="${s.msisdn}">
        <td class="strong"><span class="mono">${s.msisdn}</span><span class="cell-sub">${s.demo ? 'perfil de demonstração' : 'sintético'}</span></td>
        <td>${statusPill(s.status)}</td>
        <td class="num">${fmt.brl(s.balance_brl)}</td><td class="num">${fmt.num(s.data_mib, 0)} MiB</td>
        <td class="num">${fmt.num(s.voice_min, 0)} min</td><td class="num">${fmt.int(s.sms)}</td>
        <td class="num">${s.reservations ? `<span class="pill info">${fmt.int(s.reservations)}</span>` : '<span class="muted">0</span>'}</td>
        <td>${esc(s.plan)}</td><td class="num">${icon('chevron', 'go')}</td></tr>`).join('');
    $('#sub-list').innerHTML = `<table><thead><tr><th>MSISDN</th><th>Situação</th><th class="num">Saldo</th><th class="num">Dados</th><th class="num">Voz</th><th class="num">SMS</th><th class="num">Reservas</th><th>Plano</th><th></th></tr></thead>
      <tbody>${rows || `<tr><td colspan="9" class="table-empty">Nenhum assinante encontrado para “${esc(q)}”.</td></tr>`}</tbody></table>`;
    $$('#sub-list tr[data-id]').forEach((tr) => {
      tr.addEventListener('click', () => this.open(tr.dataset.id));
      tr.addEventListener('keydown', (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); this.open(tr.dataset.id); } });
    });
    return r;
  },
  async open(id) {
    const s = await api.get(`/api/subscribers/${id}`).catch((e) => toast(e.message, 'error'));
    if (!s) return;
    const buckets = s.buckets.map((b) => {
      const total = Math.max(b.amount, 1);
      return `<div class="bucket"><div class="row"><strong class="mono">${esc(b.id)}</strong><span class="pill">${b.kind}${b.rating_groups ? ` · RG ${b.rating_groups.join(',')}` : ''}</span></div>
        <div class="meter"><div class="avail" style="width:${(b.available / total) * 100}%"></div><div class="res" style="width:${(b.reserved / total) * 100}%"></div></div>
        <div class="row muted small"><span>disponível ${esc(b.display)}</span><span>${b.reserved ? `reservado ${esc(b.reserved_display)}` : ''}${b.expires_at ? ` · vence ${new Date(b.expires_at).toLocaleDateString('pt-BR')}` : ''}</span></div></div>`;
    }).join('');
    const res = s.active_reservations.length ? `<div class="table-wrap"><table><thead><tr><th>Sessão</th><th class="num">RG</th><th class="num">Concedido</th><th class="num">Expira em</th></tr></thead><tbody>${s.active_reservations.map((r) => `<tr><td class="mono">${esc(r.session_id.split(';').slice(-2).join(';'))}</td><td class="num">${r.rating_group}</td><td class="num">${fmt.units(r.granted, r.unit)}</td><td class="num">${r.expires_in_s} s</td></tr>`).join('')}</tbody></table></div>` : '<p class="muted small">Nenhuma reserva aberta.</p>';
    const ledger = s.ledger.length ? `<div class="table-wrap"><table><thead><tr><th>Hora</th><th>Motivo</th><th>Bucket</th><th class="num">RG</th><th class="num">Delta</th></tr></thead><tbody>${s.ledger.map((e) => `<tr><td>${new Date(e.ts).toLocaleTimeString('pt-BR')}</td><td><span class="pill ${e.reason === 'TOPUP' || e.reason === 'REFUND' ? 'ok' : e.reason === 'EXPIRY' ? 'warn' : 'info'}">${e.reason}</span></td><td>${esc(e.bucket_id)}</td><td class="num">${e.rating_group}</td><td class="num">${e.bucket_kind === 'MONETARY' ? fmt.brl6(e.delta / 1e6) : fmt.int(e.delta)}</td></tr>`).join('')}</tbody></table></div>` : '<p class="muted small">Sem movimentos nesta execução.</p>';
    const cdrs = s.cdrs.length ? cdrTable(s.cdrs) : '<p class="muted small">Sem CDRs nesta execução.</p>';
    const active = s.status === 'ACTIVE';
    const summary = s.balance_brl === undefined ? '' : `<div class="balance-card four">${[
      ['Saldo', fmt.brl(s.balance_brl)], ['Dados', `${fmt.num(s.data_mib, 1)} MiB`], ['Voz', `${fmt.num(s.voice_min, 1)} min`], ['SMS', fmt.int(s.sms)],
    ].map(([k, v]) => `<div class="b"><div class="k">${k}</div><div class="v">${v}</div></div>`).join('')}</div>`;
    const body = openSheet(s.msisdn, `
      ${summary}
      <div class="section-title">Cadastro</div>
      <dl class="kv"><dt>IMSI</dt><dd class="mono">${esc(s.imsi || '—')}</dd><dt>Plano</dt><dd>${esc(s.plan)}</dd><dt>Situação</dt><dd>${statusPill(s.status)}</dd><dt>Versão do agregado</dt><dd>${s.version} <span class="muted small">(controle otimista)</span></dd></dl>
      <div class="section-title">Ações</div>
      <div class="btn-row"><button class="btn" data-topup="10">${icon('coin')}Recarga R$ 10</button><button class="btn" data-topup="20">R$ 20</button><button class="btn" data-topup="50">R$ 50</button>
      <span class="spacer"></span><button class="btn ${active ? 'danger' : 'primary'}" data-status="${active ? 'SUSPENDED' : 'ACTIVE'}">${active ? 'Suspender linha' : 'Reativar linha'}</button></div>
      <div class="section-title">Buckets (consumo: franquia antes do saldo)</div>${buckets}
      <div class="section-title">Reservas abertas</div>${res}
      <div class="section-title">Ledger (movimentos de saldo)</div>${ledger}
      <div class="section-title">CDRs</div>${cdrs}`, 'Assinante');
    $$('[data-topup]', body).forEach((b) => b.addEventListener('click', async () => {
      const r = await busy(b, () => api.post(`/api/subscribers/${s.msisdn}/topup`, { amount: Number(b.dataset.topup) }));
      if (r) { toast(`Recarga aplicada. Saldo principal ${fmt.brl(r.main_balance_brl)}`); this.open(s.msisdn); this.refresh().catch(() => {}); }
    }));
    $$('[data-status]', body).forEach((b) => b.addEventListener('click', async () => {
      const r = await busy(b, () => api.post(`/api/subscribers/${s.msisdn}/status`, { status: b.dataset.status }));
      if (r) { toast(`${s.msisdn} agora ${STATUS[r.status] ? STATUS[r.status][0].toLowerCase() : r.status}`); this.open(s.msisdn); this.refresh().catch(() => {}); }
    }));
  },
};
$('#sub-q').addEventListener('input', () => { clearTimeout(subscribers.timer); subscribers.timer = setTimeout(() => subscribers.refresh().catch((e) => toast(e.message, 'error')), 250); });
$('#sub-refresh').addEventListener('click', (e) => busy(e.currentTarget, () => subscribers.refresh()));

function cdrTable(rows) {
  return `<div class="table-wrap"><table><thead><tr><th>Fechado</th><th>Assinante</th><th>Serviço</th><th>Zona</th><th class="num">Uso</th><th class="num">Cobrado</th><th>Causa</th><th>Nó</th></tr></thead><tbody>${rows.map((c) => `
    <tr><td>${c.closed_at ? new Date(c.closed_at).toLocaleTimeString('pt-BR') : '—'}</td><td class="mono">${esc(mask(c.subscriber_id))}</td><td>${esc(c.service)} · RG ${c.rating_group}</td><td>${esc(ZONES[c.zone] || c.zone || '—')}</td>
    <td class="num">${fmt.units(c.units_used || 0, c.unit)}</td><td class="num">${fmt.brl6((c.charged_micros || 0) / 1e6)}</td><td>${esc(c.cause)}</td><td>${esc(c.node)}</td></tr>`).join('')}</tbody></table></div>`;
}

// ------------------------------------------------------------------------------ SLO and alerts
const WINDOW_LABEL = { '5s': '5 s ≈ 5 min', '60s': '60 s ≈ 1 h', '600s': '10 min ≈ 30 d' };
const SLO_TITLE = { 'ccr-availability': 'Disponibilidade das CCR', 'ccr-latency': 'Latência das CCR < 50 ms' };
const TL_KIND = { fault: ['falha', 'bad'], fix: ['correção', 'ok'], info: ['ação', 'info'], start: ['início', 'warn'], detect: ['detecção', 'bad'], resolve: ['recuperado', 'ok'] };
const incidents = {
  data: null,
  render(view) {
    this.data = view;
    const st = view.stats;
    $('#inc-stats').textContent = st.resolved ? `${plural(st.total, 'incidente', 'incidentes')} · MTTD médio ${secs(st.mttd_s)} · MTTR médio ${secs(st.mttr_s)}` : 'nenhum incidente encerrado ainda';
    const all = [...(view.open ? [view.open] : []), ...view.history];
    const rows = all.map((i) => `<tr class="clickable" tabindex="0" data-inc="${i.id}">
      <td class="strong">#${i.id}</td><td>${i.status === 'open' ? '<span class="status bad">em andamento</span>' : '<span class="status ok">encerrado</span>'}</td>
      <td>${fmt.clock(i.started_at)}</td><td>${esc(i.kind)}</td>
      <td class="num">${fmt.num(i.peak_error_pct, 0)}% · ${fmt.num(i.peak_slow_pct, 0)}%</td>
      <td class="num">${secs(i.ttd_s)}</td><td class="num">${i.status === 'open' ? `<span class="muted">${secs(i.duration_s)}…</span>` : secs(i.ttr_s)}</td>
      <td class="num">${fmt.int(i.failed_ccr)}</td><td class="num">${fmt.int(i.affected_subscribers)}</td><td class="num">${fmt.brl(i.revenue_at_risk_brl)}</td>
      <td>${esc(i.resolved_by || '—')}</td><td class="num">${icon('chevron', 'go')}</td></tr>`).join('');
    $('#incidents').innerHTML = `<div class="table-wrap"><table><thead><tr><th>#</th><th>Situação</th><th>Início</th><th>Tipo</th><th class="num" title="pico de CCRs com falha · pico de CCRs lentas">Pico</th><th class="num" title="tempo até o primeiro page">Detecção</th><th class="num" title="tempo até o SLI voltar ao normal">Recuperação</th><th class="num">CCRs com falha</th><th class="num">Clientes</th><th class="num">Receita em risco</th><th>Resolvido por</th><th></th></tr></thead>
      <tbody>${rows || '<tr><td colspan="12" class="table-empty">Nenhum incidente ainda. <a href="#chaos">Assuma o plantão</a> ou derrube um nó para provocar um.</td></tr>'}</tbody></table></div>`;
    $$('#incidents tr[data-inc]').forEach((tr) => {
      const go = () => this.open(Number(tr.dataset.inc));
      tr.addEventListener('click', go);
      tr.addEventListener('keydown', (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); go(); } });
    });
  },
  async open(id) {
    const find = (v) => v && [v.open, ...v.history].find((i) => i && i.id === id);
    let inc = find(this.data);
    if (!inc) inc = find(await api.get('/api/incidents').catch(() => null));
    if (!inc) { toast('Incidente não encontrado', 'error'); return; }
    const repo = (state.info && state.info.repo_url) || '';
    const runbook = inc.kind === 'latência' ? 'ocs-high-latency.md' : 'ocs-slo-burn.md';
    const steps = [
      inc.resolved_by === 'automático' ? 'A plataforma se recuperou sozinha (failover do DRA). Confirmar se o impacto justificava paginar alguém.' : '',
      inc.ttd_s === null ? 'Não paginou: o impacto ficou abaixo do burn rate de page. Avaliar se o alerta de ticket basta para este cenário.' : `Detecção em ${secs(inc.ttd_s)}: dentro do esperado para a janela curta de 5 s.`,
      `Seguir o runbook <a href="${esc(repo)}/blob/main/docs/runbooks/${runbook}" target="_blank" rel="noopener"><code>${runbook}</code></a> e registrar o que faltou nele.`,
      'Repetir o cenário no game day (deploy/chaos/) e comparar o tempo de recuperação.',
    ].filter(Boolean);
    const tl = inc.timeline.map((e) => {
      const [l, c] = TL_KIND[e.kind] || [e.kind, ''];
      return `<li><span class="when">${offs(e.offset_s)}</span><span class="pill ${c}">${l}</span><span>${e.actor ? `<span class="actor">${esc(e.actor)}</span>` : ''}${esc(e.text)}</span></li>`;
    }).join('');
    const social = this.socialText(inc);
    const md = this.markdown(inc);
    const body = openSheet(`Postmortem · incidente #${inc.id}`, `
      <p>${esc(inc.summary)}</p>
      <div class="stats" style="margin:14px 0">
        <div class="stat ${inc.ttd_s === null ? 'warn' : 'good'}"><div class="k">Tempo até detectar</div><div class="v">${secs(inc.ttd_s)}</div><div class="h">${esc(inc.detected_by || 'não paginou')}</div></div>
        <div class="stat ${inc.status === 'open' ? 'bad' : 'good'}"><div class="k">Tempo até recuperar</div><div class="v">${inc.status === 'open' ? 'em curso' : secs(inc.ttr_s)}</div><div class="h">${esc(inc.resolved_by || '—')}</div></div>
        <div class="stat bad"><div class="k">Clientes afetados</div><div class="v">${fmt.int(inc.affected_subscribers)}</div><div class="h">${fmt.int(inc.failed_ccr)} com falha · ${fmt.int(inc.slow_ccr)} lentas, de ${fmt.int(inc.total_ccr)} CCRs</div></div>
        <div class="stat warn"><div class="k">Receita em risco</div><div class="v">${fmt.brl(inc.revenue_at_risk_brl)}</div><div class="h">≈ ${fmt.brl(inc.at_scale_brl)} numa operadora de R$ 1 bi/ano</div></div>
      </div>
      <div class="section-title">Linha do tempo</div><ol class="timeline pm-timeline">${tl}</ol>
      <div class="section-title">Próximos passos (sem culpados)</div><ul class="list">${steps.map((s) => `<li>${s}</li>`).join('')}</ul>
      <div class="section-title">Compartilhar</div>${share.box(social)}
      <div class="btn-row" style="margin-top:8px"><button class="btn ghost small" id="pm-md">${icon('file')}Copiar postmortem em Markdown</button></div>`, `Incidente ${inc.status === 'open' ? 'em andamento' : 'encerrado'} · ${inc.kind}`);
    share.bind(body, social);
    $('#pm-md', body).addEventListener('click', () => share.copy(md));
  },
  socialText(i) {
    const pct = i.total_ccr ? (100 * i.failed_ccr) / i.total_ccr : 0;
    return [
      `Incidente #${i.id} num sistema de tarifação de telecom (OCS) rodando ao vivo:`,
      pct ? `• ${fmt.num(pct, 1)}% das autorizações de crédito (CCRs) falharam` : `• latência acima do SLO em ${fmt.num(i.peak_slow_pct, 0)}% das CCRs`,
      i.ttd_s !== null ? `• detectado em ${secs(i.ttd_s)} pelo alerta de burn rate ${i.detected_by}` : '• não chegou a paginar: impacto abaixo do limiar',
      i.ttr_s !== null ? `• recuperado em ${secs(i.ttr_s)} (${i.resolution || i.resolved_by})` : '• ainda em andamento',
      `• ${fmt.int(i.affected_subscribers)} clientes afetados; na escala de uma operadora de R$ 1 bi/ano, ≈ ${fmt.brl(i.at_scale_brl)}`,
      '',
      `O postmortem saiu sozinho, a partir dos SLIs medidos no DRA. Quebre você também: ${share.url()}`,
      '',
      '#SRE #Observabilidade #Telecom',
    ].join('\n');
  },
  markdown(i) {
    const tl = i.timeline.map((e) => `- ${offs(e.offset_s)} · ${(TL_KIND[e.kind] || [e.kind])[0]}${e.actor ? ` · ${e.actor}` : ''}: ${e.text}`).join('\n');
    return `## Postmortem · incidente #${i.id} (${i.kind})\n\n${i.summary}\n\n| Métrica | Valor |\n|---|---|\n| Início | ${fmt.clock(i.started_at)} |\n| Tempo até detectar | ${secs(i.ttd_s)}${i.detected_by ? ` (${i.detected_by})` : ''} |\n| Tempo até recuperar | ${secs(i.ttr_s)} |\n| CCRs com falha | ${i.failed_ccr} de ${i.total_ccr} |\n| Clientes afetados | ${i.affected_subscribers} |\n| Receita em risco (demo) | ${fmt.brl(i.revenue_at_risk_brl)} |\n| Resolução | ${i.resolution || '—'} |\n\n### Linha do tempo\n\n${tl}\n\nGerado por OCS SRE Platform · ${share.url()}\n`;
  },
};

const sre = {
  async refresh() {
    const [slo, inc] = await Promise.all([api.get('/api/slo'), api.get('/api/incidents')]);
    state.slo = slo;
    state.sloAt = Date.now();
    incidents.render(inc);
    $('#slo-note').textContent = slo.note;
    this.stats(slo);
    $('#slo-cards').innerHTML = slo.slos.map((s) => this.sloCard(s)).join('');
    const rows = slo.firing.map((a) => `<tr class="alert-row"><td><span class="pill ${a.severity === 'page' ? 'bad' : 'warn'}">${a.severity === 'page' ? 'PAGE' : 'TICKET'}</span></td>
      <td><span class="alert-name">${esc(a.alert)}</span></td><td>${esc(a.detail)}</td>
      <td><a class="btn small" href="${esc(a.runbook)}" target="_blank" rel="noopener">${icon('book')}Runbook</a></td></tr>`).join('');
    $('#alerts').innerHTML = `<div class="table-wrap"><table><thead><tr><th>Severidade</th><th>Alerta</th><th>Detalhe</th><th>Ação</th></tr></thead><tbody>${rows
      || `<tr><td colspan="4" class="table-empty"><span class="status ok">Nenhum alerta disparado</span><br><span class="small">Derrube um nó em <a href="#chaos">Caos e carga</a> para provocar um.</span></td></tr>`}</tbody></table></div>`;
  },
  stats(slo) {
    const pages = slo.firing.filter((a) => a.severity === 'page').length;
    const tickets = slo.firing.length - pages;
    const budget = (s) => (s.budget_remaining === null ? 1 : s.budget_remaining);
    const tone = (rem) => (rem > 0.5 ? 'good' : rem > 0 ? 'warn' : 'bad');
    const burn = Math.max(0, ...slo.slos.map((s) => Number(s.burn_rates['60s']) || 0));
    const cards = [
      ['Alertas disparados', fmt.int(slo.firing.length), slo.firing.length ? `${plural(pages, 'page', 'pages')} · ${plural(tickets, 'ticket', 'tickets')}` : 'nenhum no momento', pages ? 'bad' : tickets ? 'warn' : 'good'],
      ...slo.slos.map((s) => [`Budget · ${(SLO_TITLE[s.slo] || s.slo).replace(' das CCR', '').replace(' < 50 ms', '')}`, `${Math.max(0, Math.round(budget(s) * 100))}%`, `SLI ${s.sli_pct === null ? '—' : fmt.pct(s.sli_pct, 3)}`, tone(budget(s))]),
      ['Maior burn rate', `${fmt.num(burn, 1)}×`, 'janela 60 s ≈ 1 h', burn >= 14.4 ? 'bad' : burn >= 1 ? 'warn' : 'good'],
    ];
    $('#slo-stats').innerHTML = cards.map(([k, v, h, c]) => `<div class="stat ${c}"><div class="k">${k}</div><div class="v">${v}</div><div class="h">${h}</div></div>`).join('');
  },
  sloCard(s) {
    const rem = s.budget_remaining === null ? 1 : s.budget_remaining;
    const shown = Math.max(0, Math.min(1, rem));
    const color = rem > 0.5 ? css('--ok') : rem > 0 ? css('--warn') : css('--bad');
    const C = 2 * Math.PI * 44;
    const title = SLO_TITLE[s.slo] || s.slo;
    const burns = ['5s', '60s', '600s'].map((w) => {
      const v = s.burn_rates[w];
      const cls = v >= 14.4 ? 'hot' : v >= 1 ? 'warm' : '';
      return `<div class="burn ${cls}"><span class="muted">${WINDOW_LABEL[w]}</span><strong>${v === undefined ? '—' : `${fmt.num(v, 1)}×`}</strong></div>`;
    }).join('');
    return `<article class="card slo-card"><header class="card-head"><div class="title">${icon('gauge')}<h2>${title}</h2></div><span class="pill">objetivo ${fmt.num(s.objective_pct, s.objective_pct % 1 ? 2 : 0)} %</span></header>
      <div class="card-body"><div class="gauge"><svg viewBox="0 0 110 110" role="img" aria-label="Error budget restante ${Math.round(rem * 100)}%">
        <circle class="track" cx="55" cy="55" r="44" fill="none" stroke-width="10"/>
        <circle class="val" cx="55" cy="55" r="44" fill="none" stroke-width="10" stroke-linecap="round" transform="rotate(-90 55 55)" style="stroke:${color}" stroke-dasharray="${C}" stroke-dashoffset="${C * (1 - shown)}"/>
        <text x="55" y="58" text-anchor="middle">${rem <= 0 ? '0' : Math.round(rem * 100)}%</text><text class="sub" x="55" y="72" text-anchor="middle">BUDGET</text></svg>
        <dl class="kv"><dt>SLI</dt><dd>${s.sli_pct === null ? '—' : fmt.pct(s.sli_pct, 3)}</dd><dt>Eventos ruins</dt><dd>${fmt.int(s.bad_events)} de ${fmt.int(s.total_events)}</dd><dt>Situação</dt><dd>${rem <= 0 ? '<span class="pill bad" style="white-space:normal">esgotado: congelar deploys</span>' : rem < 0.5 ? '<span class="pill warn">atenção</span>' : '<span class="pill ok">saudável</span>'}</dd></dl></div>
      <div class="section-title">Burn rate por janela</div><div class="burns">${burns}</div></div></article>`;
  },
};

// ------------------------------------------------------------------------------ chaos and load
const challengeUi = {
  board: [], penalty: 20, limit: 300,
  async refresh() {
    const v = await api.get('/api/challenge');
    this.board = v.leaderboard;
    this.penalty = v.penalty_s;
    this.limit = v.time_limit_s;
    this.render(v.challenge);
    this.renderBoard();
  },
  async start(btn) {
    const r = await busy(btn, () => api.post('/api/challenge'));
    if (!r) return;
    toast('O pager tocou: uma falha oculta foi injetada. Ache o nó doente.');
    if (state.view !== 'overview') location.hash = '#overview';
    else loadView('overview');
  },
  render(ch) {
    const el = $('#challenge-body');
    const me = live.handle;
    if (ch && ch.status === 'running') {
      patch(el, `run-${ch.id}-${ch.mistakes}`, () => `<div class="clock-big warn" data-f="t"></div>
        <div class="challenge-meta"><span>desafio #${ch.id}</span><span>${esc(ch.started_by)}${ch.started_by === me ? ' (você)' : ''} assumiu o pager</span>
          ${ch.mistakes ? `<span class="pill bad">${plural(ch.mistakes, 'cura errada', 'curas erradas')} · +${ch.mistakes * ch.penalty_s} s</span>` : ''}<span data-f="left"></span></div>
        <ol class="challenge-rules"><li>Em <a href="#overview">Visão geral</a>, compare <strong>Erros 10 s</strong> e <strong>Lentas 10 s</strong> de cada nó.</li>
          <li>Confira o alerta e o runbook em <a href="#sre">SLO e alertas</a>.</li><li>Clique em <strong>Curar</strong> no nó doente, logo abaixo.</li></ol>`,
      { t: mmss(ch.elapsed_s), left: `limite em ${mmss(Math.max(0, ch.time_limit_s - ch.elapsed_s))}` });
    } else if (ch && ch.finished_at && Date.now() / 1000 - ch.finished_at < 180) {
      const solved = ch.status === 'solved';
      const mine = solved && ch.solved_by === me;
      patch(el, `done-${ch.id}-${mine}`, () => `<div class="clock-big ${solved ? 'ok' : ''}">${solved ? `${fmt.num(ch.score_s, 1)} s` : 'expirou'}</div>
        <div class="challenge-meta"><span>desafio #${ch.id}</span><span>${solved ? `resolvido por <strong>${esc(ch.solved_by)}</strong>${mine ? ' (você)' : ''}` : 'ninguém achou a falha a tempo'}</span></div>
        <p class="challenge-intro">A falha era <strong>${esc(ch.fault)}</strong> no <strong class="mono">${esc(ch.node)}</strong>.${solved && ch.mistakes ? ` O tempo inclui ${plural(ch.mistakes, 'cura errada', 'curas erradas')} (+${ch.mistakes * ch.penalty_s} s).` : ''}</p>
        <div class="btn-row"><button class="btn primary" data-play>${icon('bell')}Jogar de novo</button>${mine ? `<button class="btn" data-result>${icon('share')}Compartilhar resultado</button>` : ''}</div>`);
      el._ch = ch;
    } else {
      patch(el, `idle-${this.penalty}`, () => `<p class="challenge-intro">Você recebe o pager. Uma falha é injetada num dos nós OCS, sem dizer qual nem de que tipo, e o cronômetro corre até alguém curar o nó certo.</p>
        <ol class="challenge-rules"><li>Diagnostique pelos sinais, como num plantão de verdade: erros e latência por nó, alertas e runbooks.</li>
          <li>Curar o nó errado custa +${this.penalty} s. Limite de ${Math.round(this.limit / 60)} min.</li><li>Quem estiver com a console aberta vê o desafio e pode ajudar.</li></ol>
        <div class="btn-row"><button class="btn primary" data-play>${icon('bell')}Assumir o plantão</button></div>`);
    }
  },
  renderBoard() {
    const me = live.handle;
    $('#leaderboard').innerHTML = this.board.length ? `<div class="table-wrap"><table class="leaderboard"><thead><tr><th>#</th><th>Operador</th><th class="num">Tempo</th><th>Falha</th></tr></thead><tbody>${this.board.map((e, i) => `
      <tr class="${e.handle === me ? 'me' : ''}"><td><span class="medal m${i + 1}">${i + 1}</span></td>
      <td><strong>${esc(e.handle)}</strong>${e.handle === me ? ' <span class="muted small">(você)</span>' : ''}<span class="cell-sub">${fmt.clock(e.t)}${e.mistakes ? ` · ${plural(e.mistakes, 'cura errada', 'curas erradas')}` : ''}</span></td>
      <td class="num strong">${fmt.num(e.score_s, 1)} s</td><td class="small wrap">${esc(e.fault)}<span class="cell-sub mono">${esc(e.node)}</span></td></tr>`).join('')}</tbody></table></div>`
      : `<p class="empty">${icon('trophy')}Ninguém no ranking ainda. Seja o primeiro.</p>`;
  },
  resultText(ch, rank) {
    return [
      `Assumi o plantão de um sistema de tarifação de telecom (OCS) rodando ao vivo e resolvi o incidente em ${fmt.num(ch.score_s, 1)} s${rank ? ` (${rank}º no ranking)` : ''}.`,
      '',
      `A falha oculta: ${ch.fault} no ${ch.node}. O diagnóstico é pelos sinais de produção: erros e latência por nó, alerta de burn rate e runbook.`,
      '',
      `Consegue ser mais rápido? ${share.url()}`,
      '',
      '#SRE #Observabilidade #Telecom',
    ].join('\n');
  },
  async celebrate(ch) {
    if (state.celebrated === ch.id) return;
    state.celebrated = ch.id;
    await this.refresh().catch(() => {});
    const rank = this.board.findIndex((e) => e.challenge === ch.id) + 1;
    const text = this.resultText(ch, rank);
    const body = openSheet('Plantão resolvido', `<div class="result-hero"><div class="clock-big">${fmt.num(ch.score_s, 1)} s</div>
      <p>${rank ? `${rank}º lugar no ranking` : 'fora do top 10 desta vez'} · ${esc(ch.fault)} no <span class="mono">${esc(ch.node)}</span>${ch.mistakes ? ` · ${plural(ch.mistakes, 'cura errada', 'curas erradas')}` : ''}</p></div>
      <p class="small muted">O incidente fecha sozinho depois de 10 s de SLI normal; o postmortem aparece em <a href="#sre">SLO e alertas</a> com o tempo de detecção e de recuperação.</p>
      <div class="section-title">Compartilhar</div>${share.box(text)}`, `Desafio #${ch.id}`);
    share.bind(body, text);
  },
};
$('#challenge-body').addEventListener('click', (e) => {
  const play = e.target.closest('[data-play]');
  if (play) challengeUi.start(play);
  if (e.target.closest('[data-result]') && $('#challenge-body')._ch) { state.celebrated = 0; challengeUi.celebrate($('#challenge-body')._ch); }
});

const chaos = {
  async refresh() {
    const [ov] = await Promise.all([api.get('/api/overview'), challengeUi.refresh()]);
    state.overview = ov;
    state.overviewAt = Date.now();
    if (!document.activeElement || !document.activeElement.closest('#chaos')) this.render(ov);
  },
  render(ov) {
    if (!ov) return;
    const locked = ov.challenge && ov.challenge.status === 'running';
    $('#chaos-note').hidden = !locked;
    if (locked) $('#chaos-note').textContent = `Desafio do plantão em andamento: só Curar está liberado, e curar o nó errado custa +${challengeUi.penalty} s.`;
    // The page refreshes every 2 s: rebuild the buttons only when a node changes state, so a
    // click on Curar is never lost to a re-render under the pointer.
    const health = ov.nodes.map((n) => [n, nodeHealth(n)]);
    const key = JSON.stringify([locked, health.map(([n, [cls]]) => [n.name, n.up, n.fault_delay_ms, n.fault_error_pct, cls])]);
    const fields = Object.fromEntries(health.map(([n]) => [`info-${n.name}`, `${plural(n.active_sessions, 'sessão ativa', 'sessões ativas')} · ${plural(n.peers, 'peer', 'peers')} · ${fmt.int(n.requests)} requisições`]));
    const el = $('#chaos');
    const rebuilt = el._key !== key;
    patch(el, key, () => this.build(health), fields);
    if (rebuilt && locked) $$('#chaos [data-act]').forEach((b) => { if (b.dataset.act !== 'heal') { b.disabled = true; b.title = 'Bloqueado durante o desafio do plantão'; } });
  },
  build(health) {
    return health.map(([n, [cls, label]]) => `
      <div class="chaos-node" data-node="${n.name}">
        <div class="head"><div><strong>${n.name}</strong><div class="muted small mono">${esc(n.origin_host)}</div></div><span class="status ${cls}">${label}</span></div>
        <div class="body">
          <div class="muted small" data-f="info-${n.name}"></div>
          <div class="btn-row">
            <button class="btn danger small" data-act="crash" ${n.up ? '' : 'disabled'} title="Encerra sem DPR, como um kill -9 ou queda do pod">Derrubar</button>
            <button class="btn small" data-act="drain" ${n.up ? '' : 'disabled'} title="SIGTERM: drena as requisições em voo e envia DPR">Drenar</button>
            <button class="btn primary small" data-act="start" ${n.up ? 'disabled' : ''}>Reiniciar</button>
            <button class="btn small" data-act="cut" ${n.up ? '' : 'disabled'} title="Reseta a conexão TCP DRA→OCS">Cortar TCP</button>
            <button class="btn ghost small" data-act="heal">Curar</button>
          </div>
          <div class="opts"><span>Latência</span><div class="chip-group">${[0, 80, 300].map((v) => `<button class="chip" data-act="latency" data-v="${v}" aria-pressed="${n.fault_delay_ms === v}">${v ? `+${v} ms` : 'normal'}</button>`).join('')}</div>
            <span>Erros 5012</span><div class="chip-group">${[0, 5, 50].map((v) => `<button class="chip" data-act="errors" data-v="${v}" aria-pressed="${n.fault_error_pct === v}">${v ? `${v}%` : 'nenhum'}</button>`).join('')}</div></div>
        </div>
      </div>`).join('');
  },
  async act(b) {
    const target = b.closest('[data-node]').dataset.node;
    const r = await busy(b, () => api.post('/api/chaos', { target, action: b.dataset.act, value: b.dataset.v === undefined ? null : Number(b.dataset.v) }));
    if (!r) return;
    state.overview = r;
    state.overviewAt = Date.now();
    this.render(r);
    shell.render();
    toast(r.events[0] ? r.events[0].text : 'ok');
    const ch = r.challenge;
    if (ch && ch.status === 'solved' && ch.solved_by === live.handle) challengeUi.celebrate(ch);
    challengeUi.refresh().catch(() => {});
  },
};
$('#chaos').addEventListener('click', (e) => {
  const b = e.target.closest('[data-act]');
  if (b && !b.disabled) chaos.act(b);
});

const load = {
  poll: null,
  bind() {
    const pairs = [['#lt-sessions', '#lt-s-val', (v) => v], ['#lt-conc', '#lt-c-val', (v) => v], ['#lt-roam', '#lt-r-val', (v) => `${v}%`], ['#lt-sms', '#lt-m-val', (v) => `${v}%`]];
    pairs.forEach(([i, o, f]) => $(i).addEventListener('input', () => { $(o).textContent = f($(i).value); }));
    $('#lt-start').addEventListener('click', async (e) => {
      const body = { sessions: Number($('#lt-sessions').value), concurrency: Number($('#lt-conc').value), roaming: Number($('#lt-roam').value) / 100, sms: Number($('#lt-sms').value) / 100 };
      const r = await busy(e.currentTarget, () => api.post('/api/load', body));
      if (r) { this.render(r); this.watch(); }
    });
  },
  watch() {
    clearInterval(this.poll);
    this.poll = setInterval(async () => {
      try {
        const s = await api.get('/api/load');
        this.render(s);
        if (!['running', 'analyzing'].includes(s.status)) clearInterval(this.poll);
      } catch { clearInterval(this.poll); }
    }, 700);
  },
  async refresh() {
    const s = await api.get('/api/load');
    this.render(s);
    if (['running', 'analyzing'].includes(s.status)) this.watch();
  },
  render(s) {
    $('#lt-start').disabled = ['running', 'analyzing'].includes(s.status);
    if (s.status === 'idle') { $('#lt-progress').innerHTML = '<p class="muted small" style="margin-top:14px">Nenhum teste executado ainda. O tráfego passa pelo DRA e é gravado em pcap.</p>'; $('#lt-report').innerHTML = ''; return; }
    const pct = s.total ? Math.round(((s.done || 0) / s.total) * 100) : 0;
    const label = s.status === 'running' ? `${fmt.int(s.done)} de ${fmt.int(s.total)} sessões` : s.status === 'analyzing' ? 'analisando o pcap…' : s.status === 'failed' ? `falhou: ${esc(s.error)}` : 'concluído';
    const tone = s.status === 'failed' ? 'bad' : s.status === 'done' ? 'ok' : 'warn';
    $('#lt-progress').innerHTML = `<div class="progress" aria-label="progresso"><div style="width:${s.status === 'running' ? pct : 100}%"></div></div>
      <p class="small"><span class="status ${tone}">${label}</span></p>`;
    if (!s.report) { $('#lt-report').innerHTML = ''; return; }
    const r = s.report;
    const lat = Object.entries(r.latency_ms).map(([k, v]) => `<tr><td>${k}</td><td class="num">${fmt.int(v.count)}</td><td class="num">${fmt.num(v.p50, 2)}</td><td class="num">${fmt.num(v.p95, 2)}</td><td class="num">${fmt.num(v.p99, 2)}</td><td class="num">${fmt.num(v.max, 2)}</td></tr>`).join('');
    const a = s.analysis;
    let analysis = '';
    if (a) {
      const cmds = Object.entries(a.commands || {});
      const count = (kind) => cmds.filter(([k]) => k[2] === kind).reduce((n, [, v]) => n + v, 0);
      const wire = Object.entries(a.latency_ms || {}).map(([k, v]) => `<tr><td>${esc(k)}</td><td class="num">${fmt.int(v.count)}</td><td class="num">${fmt.num(v.p50, 2)}</td><td class="num">${fmt.num(v.p99, 2)}</td><td class="num">${fmt.num(v.max, 2)}</td></tr>`).join('');
      analysis = `<div class="section-title">Análise do pcap (ocs-pcap)</div>
      <dl class="kv"><dt>Captura</dt><dd>${fmt.int(a.capture.packets)} pacotes em ${fmt.num(a.capture.duration_s, 2)} s</dd>
      <dt>Mensagens Diameter</dt><dd>${fmt.int(a.diameter.messages)} (${fmt.int(count('R'))} pedidos, ${fmt.int(count('A'))} respostas)</dd>
      <dt>Sem resposta</dt><dd>${fmt.int(a.diameter.unanswered)}</dd>
      <dt>Retransmissões / lacunas TCP</dt><dd>${fmt.int(a.diameter.retransmissions)} / ${fmt.int(a.diameter.tcp_gaps)}</dd>
      <dt>Erros de decodificação</dt><dd>${fmt.int(a.diameter.decode_errors)}</dd>
      <dt>Lentas (&gt; ${a.slow_transactions ? a.slow_transactions.threshold_ms : 50} ms)</dt><dd>${fmt.int(a.slow_transactions ? a.slow_transactions.count : 0)}</dd>
      <dt>Origin-Host no fio</dt><dd>${Object.entries(a.origin_hosts || {}).map(([k, v]) => `${esc(k)}: ${fmt.int(v)}`).join('<br>')}</dd></dl>
      <div class="section-title">Latência medida no fio, pedido → resposta (ms)</div>
      <div class="table-wrap"><table><thead><tr><th>Comando</th><th class="num">Qtde</th><th class="num">p50</th><th class="num">p99</th><th class="num">máx</th></tr></thead><tbody>${wire}</tbody></table></div>
      <div class="btn-row" style="margin-top:12px"><a class="btn" href="/api/load/pcap" download>${icon('file')}Baixar pcap (abre no Wireshark)</a></div>`;
    }
    $('#lt-report').innerHTML = `<div class="grid grid-2" style="margin-top:6px"><div>
      <div class="section-title">Resultado</div>
      <dl class="kv"><dt>Requisições</dt><dd>${fmt.int(r.requests)} em ${fmt.num(r.duration_s, 2)} s (${fmt.num(r.tps, 0)} req/s)</dd>
      <dt>Sucesso</dt><dd>${fmt.pct(r.success_ratio * 100, 3)} <span class="muted small">(2xxx e 4xxx são respostas corretas)</span></dd>
      <dt>Result-Codes</dt><dd class="pills">${Object.entries(r.result_codes).map(([k, v]) => `<span class="pill ${rcClass(k)}">${esc(rcLabel(k))}: ${fmt.int(v)}</span>`).join(' ')}</dd>
      <dt>Final-Unit / 4012</dt><dd>${fmt.int(r.final_unit)} / ${fmt.int(r.credit_limit)}</dd></dl>
      <div class="section-title">Latência no cliente (ms)</div>
      <div class="table-wrap"><table><thead><tr><th>Pedido</th><th class="num">Qtde</th><th class="num">p50</th><th class="num">p95</th><th class="num">p99</th><th class="num">máx</th></tr></thead><tbody>${lat}</tbody></table></div></div>
      <div>${analysis}</div></div>`;
  },
};

// ------------------------------------------------------------------------------ tools
const TOOLS = [
  { id: 'netprobe', ico: 'network', t: 'Diagnóstico de rede', cli: 'ocs-netprobe', d: 'DNS, TCP (RST × filtrado), CER/CEA e DWR, com TCP_INFO do kernel.' },
  { id: 'metrics', ico: 'chart', t: 'Métricas Prometheus', cli: '/metrics', d: 'Exposição real de cada nó (formato texto 0.0.4).' },
  { id: 'logs', ico: 'code', t: 'Logs estruturados', cli: 'JSON + LGPD', d: 'Logs JSON com MSISDN mascarado, prontos para Elastic/Splunk/Loki.' },
  { id: 'ra', ico: 'coin', t: 'Garantia de receita', cli: 'ocs-ra', d: 'Concilia CDRs com o ledger de saldo: cobrado × debitado.' },
  { id: 'cdrs', ico: 'file', t: 'CDRs recentes', cli: 'var/cdr/*.jsonl', d: 'Registros de tarifação por sessão e evento, por nó.' },
  { id: 'catalog', ico: 'tag', t: 'Catálogo tarifário', cli: 'config/tariffs.toml', d: 'Zonas, faixas horárias, cadências e preços (RF).' },
  { id: 'budget', ico: 'percent', t: 'Calculadora de error budget', cli: 'ocs-slo calc', d: 'Quanto budget resta e quando acaba no ritmo atual.' },
  { id: 'oracle', ico: 'db', t: 'Oracle doctor', cli: 'ocs-oracle-doctor', d: 'Top SQL, esperas, bloqueios, redo e reservas presas.' },
  { id: 'vendor', ico: 'handshake', t: 'SLA de fornecedor', cli: 'ocs-vendor-sla', d: 'Apuração mensal: disponibilidade, atendimento e créditos.' },
  { id: 'about', ico: 'book', t: 'Sobre o projeto', cli: 'README', d: 'O que cada parte demonstra e onde está no código.' },
];
const TOOL_GROUPS = [
  ['Rede e observabilidade', ['netprobe', 'metrics', 'logs']],
  ['Tarifação e receita', ['ra', 'cdrs', 'catalog']],
  ['Confiabilidade, banco e fornecedores', ['budget', 'oracle', 'vendor']],
  ['Projeto', ['about']],
];

const tools = {
  render() {
    const byId = Object.fromEntries(TOOLS.map((x) => [x.id, x]));
    $('#tool-grid').innerHTML = TOOL_GROUPS.map(([g, ids]) => `<div class="group-title">${esc(g)}</div><div class="tool-grid">${ids.map((id) => {
      const x = byId[id];
      return `<button class="tool" data-tool="${x.id}"><span class="ico">${icon(x.ico)}</span><span><span class="t">${esc(x.t)}</span><span class="d">${esc(x.d)}</span><span class="cli">${esc(x.cli)}</span></span>${icon('chevron', 'go')}</button>`;
    }).join('')}</div>`).join('');
    $$('.tool').forEach((b) => b.addEventListener('click', () => this[b.dataset.tool]().catch((e) => toast(e.message, 'error'))));
  },
  async netprobe() {
    const targets = [['dra', 'DRA (saudável)'], ['ocs-a', 'ocs-a direto'], ['ocs-b', 'ocs-b direto'], ['closed', 'Porta fechada'], ['filtered', 'Rede filtrada'], ['dns', 'DNS inexistente']];
    const body = openSheet('Diagnóstico de rede', `<p class="muted small">Cada alvo exercita uma camada. O código de saída diz onde está o problema: 0 ok · 2 DNS · 3 TCP recusado (RST) · 4 TCP sem resposta (firewall) · 5 CER falhou · 6 DWR sem resposta.</p>
      <div class="btn-row" style="margin:12px 0">${targets.map(([k, l]) => `<button class="btn small" data-t="${k}">${l}</button>`).join('')}</div><div id="probe-out"></div>`, 'ocs-netprobe');
    $$('[data-t]', body).forEach((b) => b.addEventListener('click', async () => {
      const r = await busy(b, () => api.get(`/api/netprobe?target=${b.dataset.t}&count=5`));
      if (r) $('#probe-out').innerHTML = `<p><span class="pill ${r.exit_code === 0 ? 'ok' : 'bad'}">exit ${r.exit_code}</span> ${esc(r.verdict)}</p><pre class="block probe-out" style="margin-top:8px">${esc(r.text)}</pre>`;
    }));
  },
  async ra() {
    const r = await api.get('/api/ra');
    const ok = !r.mismatch_count && !r.cdr_only_count;
    openSheet('Garantia de receita', `<p><span class="status ${ok ? 'ok' : 'bad'}">${ok ? 'Conciliado' : 'Divergências encontradas'}</span></p>
      <dl class="kv" style="margin-top:12px"><dt>CDRs</dt><dd>${fmt.int(r.cdr_records)}</dd><dt>Movimentos no ledger</dt><dd>${fmt.int(r.ledger_entries)}</dd>
      <dt>Pares (sessão, RG)</dt><dd>${fmt.int(r.sessions)}</dd><dt>Conferem</dt><dd>${fmt.int(r.matched)}</dd>
      <dt>Valor divergente</dt><dd>${fmt.int(r.mismatch_count)}</dd><dt>Cobrado sem débito</dt><dd>${fmt.int(r.cdr_only_count)}</dd>
      <dt>Debitado sem CDR</dt><dd>${fmt.int(r.ledger_only_count)} <span class="muted small">(sessões ainda abertas)</span></dd>
      <dt>Total cobrado</dt><dd>${fmt.brl6(r.cdr_total_micros / 1e6)}</dd><dt>Total debitado</dt><dd>${fmt.brl6(r.ledger_total_micros / 1e6)}</dd></dl>
      <p class="muted small" style="margin-top:12px">A diferença entre cobrado e debitado deve ser exatamente o valor das sessões ainda abertas. Qualquer outra diferença é vazamento de receita ou cobrança indevida.</p>`, 'ocs-ra');
  },
  async cdrs() {
    const rows = await api.get('/api/cdrs?limit=60');
    openSheet('CDRs recentes', rows.length ? cdrTable(rows) : `<p class="empty">${icon('file')}Nenhum CDR ainda.</p>`, 'var/cdr/*.jsonl');
  },
  async logs() {
    const rows = await api.get('/api/logs?limit=120');
    openSheet('Logs estruturados (INFO+)', `<p class="muted small">Uma linha JSON por evento, com campos estáveis (<code>event</code>, <code>session_id</code>, <code>subscriber</code> mascarado). Sucessos ficam em DEBUG para não inundar o pipeline.</p>
      <pre class="block" style="margin-top:10px">${esc(rows.map((r) => JSON.stringify(r)).join('\n')) || '(vazio)'}</pre>`, 'JSON + LGPD');
  },
  async metrics() {
    const body = openSheet('Métricas Prometheus', `<div class="segmented" role="group" aria-label="Alvo">${['ocs-a', 'ocs-b', 'dra'].map((t) => `<button class="seg" data-m="${t}" aria-pressed="false">${t}</button>`).join('')}</div>
      <input type="search" id="m-filter" placeholder="filtrar (ex.: ocs_diameter)" style="margin:12px 0"><pre class="block" id="m-out">Escolha um alvo.</pre>`, '/metrics');
    let text = '';
    const show = () => { const f = $('#m-filter').value.trim(); $('#m-out').textContent = text.split('\n').filter((l) => !f || l.includes(f)).join('\n'); };
    $$('[data-m]', body).forEach((b) => b.addEventListener('click', async () => {
      $$('[data-m]', body).forEach((x) => x.setAttribute('aria-pressed', String(x === b)));
      text = await busy(b, () => api.get(`/api/metrics/${b.dataset.m}`)) || '';
      show();
    }));
    $('#m-filter').addEventListener('input', show);
  },
  async catalog() {
    const c = await api.get('/api/catalog');
    const zones = c.zones.map((z) => z.id);
    const svc = c.services.map((s) => {
      const per = s.unit === 'bytes' ? `/${fmt.bytes(s.price_unit)}` : s.unit === 'seconds' ? `/${s.price_unit / 60} min` : '/evento';
      const cells = zones.map((z) => {
        const vals = Object.entries(s.prices).filter(([k]) => k.startsWith(`${z}/`) || k.startsWith('*/'));
        return `<td class="num">${vals.length ? vals.map(([k, v]) => `${k.split('/')[1] === '*' ? '' : `${k.split('/')[1]}: `}${fmt.brl(v)}`).join('<br>') : '—'}</td>`;
      }).join('');
      return `<tr><td><strong>${esc(s.id)}</strong><br><span class="muted small">RG ${s.rating_groups.join(', ')} · ${per}</span></td><td class="small">${s.unit === 'seconds' ? `${s.initial_increment}/${s.increment}` : s.unit === 'bytes' ? `${fmt.bytes(s.increment)}` : '1'}<br><span class="muted">cota ${fmt.units(s.default_grant, s.unit)}</span></td>${cells}</tr>`;
    }).join('');
    openSheet(`Plano ${c.plan}`, `<dl class="kv"><dt>Moeda</dt><dd>${c.currency}</dd><dt>Fuso</dt><dd>${esc(c.timezone)}</dd><dt>PLMN próprio</dt><dd>${c.home_plmn}</dd><dt>Limiar de cota</dt><dd>${c.quota_threshold_pct}% da concessão</dd></dl>
      <div class="section-title">Preços por zona (faixa horária quando há)</div>
      <div class="table-wrap"><table><thead><tr><th>Serviço</th><th>Cadência</th>${zones.map((z) => `<th class="num">${esc(ZONES[z] || z)}</th>`).join('')}</tr></thead><tbody>${svc}</tbody></table></div>
      <div class="section-title">Zonas</div><div class="table-wrap"><table><thead><tr><th>Zona</th><th>PLMNs / MCCs</th></tr></thead><tbody>${c.zones.map((z) => `<tr><td>${esc(ZONES[z.id] || z.id)}${z.default ? ' <span class="pill">padrão</span>' : ''}</td><td class="mono">${esc([...z.plmns, ...z.mccs.map((m) => `MCC ${m}`)].join(', ') || 'qualquer outro')}</td></tr>`).join('')}</tbody></table></div>
      <div class="section-title">Faixas horárias</div><div class="table-wrap"><table><thead><tr><th>Faixa</th><th>Dias</th><th>Horário</th></tr></thead><tbody>${c.bands.map((b) => `<tr><td>${esc(b.id)}${b.default ? ' <span class="pill">padrão</span>' : ''}</td><td>${b.days.map((d) => ['seg', 'ter', 'qua', 'qui', 'sex', 'sáb', 'dom'][d]).join(', ') || 'todos'}</td><td>${b.default ? 'demais horários' : `${b.start.slice(0, 5)}–${b.end.slice(0, 5)}`}</td></tr>`).join('')}</tbody></table></div>`, 'Catálogo tarifário');
  },
  async budget() {
    const body = openSheet('Calculadora de error budget', `<form class="form" id="calc"><div class="form-row two"><label>Objetivo (%)<input type="number" name="objective" value="99.95" step="0.01" min="50" max="99.999"></label>
      <label>Janela (dias)<input type="number" name="window_days" value="30" min="1"></label></div>
      <div class="form-row two"><label>Requisições boas<input type="number" name="good" value="2998800" min="0"></label><label>Requisições totais<input type="number" name="total" value="3000000" min="1"></label></div>
      <label>Dias decorridos<input type="number" name="elapsed_days" value="10" min="0" step="0.5"></label>
      <div class="btn-row"><button class="btn primary">Calcular</button></div></form><div id="calc-out" style="margin-top:16px"></div>`, 'ocs-slo calc');
    const run = async (e) => {
      e?.preventDefault();
      const f = new FormData($('#calc', body));
      const r = await api.post('/api/slo/calc', Object.fromEntries([...f].map(([k, v]) => [k, Number(v)])));
      $('#calc-out').innerHTML = `<dl class="kv"><dt>SLI</dt><dd>${fmt.pct(r.sli_pct, 4)}</dd><dt>Burn rate</dt><dd>${fmt.num(r.burn_rate, 2)}×</dd>
        <dt>Eventos ruins permitidos</dt><dd>${fmt.int(r.allowed_bad_events)}</dd><dt>Budget consumido</dt><dd>${fmt.pct(r.budget_consumed * 100, 1)}</dd>
        <dt>Ruins ainda toleráveis</dt><dd>${fmt.int(r.bad_events_left)}</dd><dt>Esgota em</dt><dd>${r.days_to_exhaustion === null || r.days_to_exhaustion === undefined ? '—' : `${fmt.num(r.days_to_exhaustion, 1)} dias`}</dd></dl>`;
    };
    $('#calc', body).addEventListener('submit', (e) => run(e).catch((x) => toast(x.message, 'error')));
    run();
  },
  async vendor() {
    const r = await api.get('/api/vendor-sla?period=2026-11');
    const inc = r.incidents.map((i) => `<tr><td>${esc(i.id)}</td><td><span class="pill ${i.severity === 'P1' ? 'bad' : i.severity === 'P2' ? 'warn' : ''}">${i.severity}</span></td>
      <td class="num">${i.response_min ?? '—'}${i.response_breach ? ' ⚠' : ''}</td><td class="num">${i.open ? 'aberto' : `${i.restore_h}${i.restore_breach ? ' ⚠' : ''}`}</td>
      <td>${esc(i.attributable)}${i.maintenance ? ' (manut.)' : ''}</td><td class="num">${fmt.num(i.credit_pct, 1)}%</td><td style="white-space:normal;min-width:220px">${esc(i.summary)}</td></tr>`).join('');
    openSheet(`SLA · ${r.vendor}`, `<p class="muted small">Contrato fictício ${esc(r.contract_id)} · período ${esc(r.period)} · dados de <code>examples/vendor-sla/</code></p>
      <div class="stats three" style="margin:14px 0">
        <div class="stat ${r.availability_met ? 'good' : 'bad'}"><div class="k">Disponibilidade</div><div class="v">${fmt.pct(r.availability_pct, 3)}</div><div class="h">meta ${fmt.pct(r.availability_target_pct, 2)}</div></div>
        <div class="stat"><div class="k">Indisponível</div><div class="v">${fmt.num(r.downtime_minutes, 0)} min</div><div class="h">atribuível ao fornecedor</div></div>
        <div class="stat warn"><div class="k">Crédito</div><div class="v">${fmt.brl(r.credit_amount)}</div><div class="h">${fmt.num(r.credit_pct, 1)}% da mensalidade</div></div></div>
      <div class="table-wrap"><table><thead><tr><th>ID</th><th>Sev</th><th class="num">Resposta (min)</th><th class="num">Restauração (h)</th><th>Atribuição</th><th class="num">Crédito</th><th>Resumo</th></tr></thead><tbody>${inc}</tbody></table></div>
      <div class="section-title">Pauta da reunião mensal</div><ul class="list">${r.review_items.map((x) => `<li>${esc(x)}</li>`).join('')}</ul>
      <div class="btn-row" style="margin-top:12px"><button class="btn" id="copy-md">${icon('file')}Copiar relatório em Markdown</button></div>`, 'ocs-vendor-sla');
    $('#copy-md').addEventListener('click', async () => { try { await navigator.clipboard.writeText(r.markdown); toast('Markdown copiado'); } catch { toast('Não foi possível copiar', 'error'); } });
  },
  async oracle() {
    const r = await api.get('/api/oracle-doctor');
    openSheet('Oracle doctor', `<p class="muted small">${esc(r.source)}</p><div class="stack" style="margin-top:12px">${r.findings.map((f) => `
      <div class="finding ${f.severity}"><div><span class="pill ${f.severity === 'CRITICAL' ? 'bad' : f.severity === 'WARNING' ? 'warn' : 'info'}">${f.severity}</span> <span class="pill">${esc(f.area)}</span> <strong>${esc(f.title)}</strong></div>
      <div class="muted">causa provável: ${esc(f.detail)}</div><div>ação: ${esc(f.action)}</div></div>`).join('')}</div>
      <div class="section-title">Relatório completo (Markdown)</div><pre class="block">${esc(r.markdown)}</pre>`, 'ocs-oracle-doctor');
  },
  async about() {
    const repo = (state.info && state.info.repo_url) || '#';
    const link = (p) => `<a href="${esc(repo)}/tree/main/${p}" target="_blank" rel="noopener"><code>${esc(p)}</code></a>`;
    const rows = [
      ['OCS e tarifação (SBCF, EBCF, ABMF, RF)', 'Reserva em duas fases, franquia antes do saldo, tarifação incremental, CDR e ledger', ['src/ocs/charging/']],
      ['Core móvel: Diameter Gy/Ro e DRA', 'Codec RFC 6733, DCCA RFC 4006, CER/DWR/DPR, failover com bit T, afinidade por assinante', ['src/ocs/diameter/', 'src/ocs/dra/', 'src/ocs/interfaces/gy.py']],
      ['5G Nchf_ConvergedCharging', 'Create/Update/Release sobre o mesmo domínio', ['src/ocs/interfaces/nchf.py']],
      ['TCP/IP e análise de tráfego', 'Leitor pcap/pcapng com remontagem TCP, netprobe L3/L4/L7, triagem', ['src/ocs/tools/', 'scripts/net-triage.sh']],
      ['Observabilidade', 'Métricas, regras de SLO multi-janela, dashboards, logs JSON (Elastic, Splunk, Dynatrace)', ['deploy/helm/ocs/files/', 'deploy/observability/', 'docs/observability/']],
      ['Cloud, Kubernetes, IaC', 'Helm (StatefulSet, PDB, HPA, NetworkPolicy), Terraform EKS, Chaos Mesh', ['deploy/helm/ocs/', 'deploy/terraform/', 'deploy/chaos/']],
      ['DevSecOps', 'CI com testes, SAST, SBOM, Trivy, assinatura de imagem', ['.github/workflows/']],
      ['Oracle', 'Esquema com controle otimista, PL/SQL, consultas de tuning, doctor', ['db/oracle/', 'src/ocs/store/oracle.py', 'src/ocs/tools/oracle_doctor.py']],
      ['SRE', 'SLOs, error budget, runbooks, postmortem, plano de transformação', ['docs/sre/', 'docs/runbooks/', 'src/ocs/sre/slo.py']],
      ['Gestão de fornecedores', 'Apuração de SLA e créditos, governança', ['src/ocs/sre/vendor_sla.py', 'docs/sre/vendor-governance.md']],
    ];
    openSheet('Sobre o projeto', `<p>Plataforma de referência de <strong>tarifação online (OCS)</strong> para telecom, operada com práticas de <strong>SRE</strong>. Tudo nesta tela é executado de verdade: dois nós OCS, um DRA e as ferramentas de operação rodam neste contêiner.</p>
      <div class="table-wrap" style="margin-top:12px"><table><thead><tr><th>Área</th><th>O que demonstra</th><th>Onde</th></tr></thead><tbody>${rows.map(([a, d, ps]) => `<tr><td style="white-space:normal"><strong>${esc(a)}</strong></td><td style="white-space:normal">${esc(d)}</td><td style="white-space:normal">${ps.map(link).join('<br>')}</td></tr>`).join('')}</tbody></table></div>
      <div class="section-title">Acessar de fora</div><p class="small">Diameter (DRA) na porta <code>3868</code> e métricas Prometheus em <code>9300</code>–<code>9302</code> quando executado com <code>docker run -p</code>. Ex.: <code>ocs-loadgen --target localhost:3868 --pcap gy.pcap</code>.</p>`, 'README');
  },
};

// ------------------------------------------------------------------------------ live stream (Server-Sent Events)
// One frame per second, computed once on the server for everyone: KPIs, business impact, the
// open incident, the challenge, alerts, how many people are watching and the event feed.
const live = {
  es: null, connected: false, handle: '', lastId: null, timer: null,
  start() {
    // ?poll forces polling: for proxies that buffer streams, and for headless screenshots,
    // which never settle while a stream is open.
    if (!('EventSource' in window) || new URLSearchParams(location.search).has('poll')) { this.poll(); return; }
    const es = new EventSource(`/api/stream?cid=${encodeURIComponent(CID)}`);
    this.es = es;
    es.addEventListener('hello', (e) => { try { this.setHandle(JSON.parse(e.data).handle); } catch { /* ignore */ } });
    es.onmessage = (e) => {
      let p;
      try { p = JSON.parse(e.data); } catch { return; }
      this.connected = true;
      this.apply(p);
    };
    es.onerror = () => {
      this.connected = false;
      if (es.readyState === EventSource.CLOSED) { this.es = null; this.poll(); } // refused (server full): poll instead
    };
  },
  poll() {
    if (this.timer) return;
    api.get(`/api/whoami?cid=${encodeURIComponent(CID)}`).then((r) => this.setHandle(r.handle)).catch(() => {});
    const step = async () => { if (!document.hidden) { try { this.apply(await api.get('/api/pulse')); } catch { /* offline */ } } };
    step();
    this.timer = setInterval(step, 2000);
  },
  setHandle(h) {
    if (!h || h === this.handle) return;
    this.handle = h;
    const el = $('#sb-me');
    el.hidden = false;
    el.innerHTML = `Você opera como <strong>${esc(h)}</strong>`;
  },
  apply(p) {
    if (!p || !p.health) return;
    state.pulse = p;
    setLive(true);
    $('#viewers').hidden = false;
    $('#viewers-n').textContent = fmt.int(p.viewers || 1);
    $('#viewers').title = `${plural(p.viewers || 1, 'pessoa', 'pessoas')} com a console aberta agora`;
    shell.render();
    banner.render(p);
    if (state.view === 'overview') impact.render(p);
    if (state.view === 'chaos') challengeUi.render(p.challenge);
    this.feed(p.events || []);
    if (window.guide) guide.onPulse(p);
  },
  feed(events) {
    const maxId = events.reduce((m, e) => Math.max(m, e.id || 0), 0);
    if (this.lastId === null || maxId < this.lastId) { this.lastId = maxId; return; } // first frame, or the server restarted
    const fresh = events.filter((e) => e.id > this.lastId).reverse();
    this.lastId = maxId;
    for (const e of fresh) {
      if (e.kind === 'incident' || e.kind === 'recovery') notify(e.text, e.kind);
      else if (e.actor && e.actor !== this.handle && ['chaos', 'challenge', 'load', 'info', 'login'].includes(e.kind)) notify(e.text, e.kind, e.text.startsWith(e.actor) ? '' : e.actor);
    }
  },
};

// ------------------------------------------------------------------------------ purpose
function story() {
  const repo = (state.info && state.info.repo_url) || '#';
  const body = openSheet('Por que isto existe', `<div class="story">
    <h3>O problema</h3>
    <p>No pré-pago, a rede pergunta ao OCS antes de deixar o cliente usar: posso liberar mais 10 MB para este número? A pergunta é uma mensagem Diameter (CCR) no 4G ou uma chamada HTTP (Nchf) no 5G, e a resposta precisa chegar em milissegundos, milhares de vezes por segundo.</p>
    <p>Se o OCS demora ou cai, o gateway aplica o <em>Credit-Control-Failure-Handling</em>: ou derruba a sessão (cliente sem serviço, reclamação, cancelamento) ou deixa passar sem cobrar (receita perdida). Nenhuma das duas é boa. O caminho é evitar a falha e, quando ela acontece, perceber e recuperar em segundos.</p>
    <h3>A solução</h3>
    <ul>
      <li><strong>Redundância com failover</strong>: um DRA na frente de dois nós OCS, com afinidade por assinante.</li>
      <li><strong>SLOs medidos na borda</strong>: sucesso e latência das CCRs vistos do DRA, onde o cliente sente.</li>
      <li><strong>Alertas por burn rate em várias janelas</strong>: paginam rápido numa falha séria e não acordam ninguém por ruído.</li>
      <li><strong>Runbooks, postmortem e garantia de receita</strong>: cada alerta aponta para o procedimento, e os CDRs são conciliados com o saldo.</li>
    </ul>
    <h3>A prova, ao vivo</h3>
    <p>Tudo nesta console é real: dois nós OCS, o DRA e o tráfego de assinantes sintéticos rodam neste contêiner. Quebre um nó e acompanhe: o SLI cai, o alerta dispara, o impacto aparece em reais, o failover ou você recupera o serviço, e o incidente vira um postmortem com tempo de detecção e de recuperação.</p>
    <p class="muted small">Os valores em reais da demo são pequenos porque o tráfego é pequeno. A linha "na escala de uma operadora" aplica a mesma proporção de falhas a R$ 1 bilhão por ano de receita pré-paga, só como referência.</p>
    <div class="btn-row" style="margin-top:16px"><button class="btn primary" data-play>${icon('bell')}Assumir o plantão</button><a class="btn" href="${esc(repo)}" target="_blank" rel="noopener">${icon('github')}Ver o código</a></div>
  </div>`, 'Problema · solução · prova');
  $('[data-play]', body).addEventListener('click', (e) => { sheet.close(); challengeUi.start(e.currentTarget); });
}

function initMission() {
  let hidden = false;
  try { hidden = localStorage.getItem('ocs-mission') === 'hidden'; } catch { /* storage unavailable */ }
  $('#mission').hidden = hidden;
  $('#mission-close').addEventListener('click', () => {
    $('#mission').hidden = true;
    try { localStorage.setItem('ocs-mission', 'hidden'); } catch { /* ignore */ }
    toast('Apresentação oculta. Ela fica em "Por que isto existe", no menu.');
  });
  $('#mission-play').addEventListener('click', (e) => challengeUi.start(e.currentTarget));
  $('#mission-how').addEventListener('click', story);
  $('#sb-story').addEventListener('click', () => { sidebar.close(); story(); });
}

// ------------------------------------------------------------------------------ navigation and loop
const VIEWS = {
  overview,
  sre,
  subscribers,
  simulate: { refresh: () => sim.init() },
  chaos: { refresh: () => chaos.refresh() },
  tools: { refresh: async () => {} },
};
const POLLING = new Set(['overview', 'sre', 'chaos']);

const sidebar = {
  open() { $('#sidebar').classList.add('open'); $('#scrim').hidden = false; $('#menu-btn').setAttribute('aria-expanded', 'true'); },
  close() { $('#sidebar').classList.remove('open'); $('#scrim').hidden = true; $('#menu-btn').setAttribute('aria-expanded', 'false'); },
};
$('#menu-btn').addEventListener('click', () => sidebar.open());
$('#bnav-more').addEventListener('click', () => sidebar.open());
$('#scrim').addEventListener('click', () => sidebar.close());
$$('.sb-nav .nav-item').forEach((a) => a.addEventListener('click', () => sidebar.close()));
document.addEventListener('keydown', (e) => {
  if (e.key === 'Escape' && $('#sidebar').classList.contains('open')) sidebar.close();
  const typing = e.target.closest('input, select, textarea, [contenteditable]');
  if (e.key === '/' && !typing && !sheet.open) { e.preventDefault(); $('#gsearch-q').focus(); }
});

async function loadView(view) {
  try {
    await VIEWS[view].refresh();
    setLive(true);
  } catch (e) {
    setLive(false);
    toast(e.message, 'error');
  }
  shell.render();
}

function show(view, { load: doLoad = true } = {}) {
  if (!VIEWS[view]) view = 'overview';
  const changed = state.view !== view;
  state.view = view;
  $$('[data-view]').forEach((t) => (t.dataset.view === view ? t.setAttribute('aria-current', 'page') : t.removeAttribute('aria-current')));
  $$('.view').forEach((v) => { v.hidden = v.id !== `view-${view}`; });
  if (view === 'chaos' || view === 'tools') $('#bnav-more').setAttribute('aria-current', 'page');
  else $('#bnav-more').removeAttribute('aria-current');
  const [group, page] = NAV[view];
  $('#crumb-group').textContent = group;
  $('#crumb-page').textContent = page;
  document.title = `${page} · OCS SRE Platform`;
  if (location.hash !== `#${view}`) history.replaceState(null, '', `#${view}`);
  sidebar.close();
  if (doLoad) loadView(view);
  if (view === 'chaos') load.refresh().catch(() => {});
  if (changed) window.scrollTo({ top: 0 });
  if (window.guide) guide.onView(view);
}
window.addEventListener('hashchange', () => show(location.hash.slice(1)));

$('#gsearch').addEventListener('submit', async (e) => {
  e.preventDefault();
  const q = $('#gsearch-q').value.trim();
  if (!q) return;
  $('#sub-q').value = q;
  show('subscribers', { load: false });
  try {
    const r = await subscribers.refresh();
    setLive(true);
    if (r.matches === 1) subscribers.open(r.items[0].msisdn);
    else if (!r.matches) toast(`Nenhum assinante com “${q}”`, 'error');
  } catch (err) { toast(err.message, 'error'); }
  $('#gsearch-q').blur();
});

let ticking = false;
async function tick() {
  if (ticking || document.hidden) return;
  ticking = true;
  try {
    const polls = POLLING.has(state.view);
    if (polls) await VIEWS[state.view].refresh();
    await shell.refresh(polls ? 1500 : 5000);
    setLive(true);
  } catch (e) {
    setLive(false);
  } finally { ticking = false; }
}

function initTheme() {
  let saved = null;
  try { saved = localStorage.getItem('ocs-theme'); } catch { /* storage unavailable */ }
  if (saved) document.documentElement.dataset.theme = saved;
  $('#theme-btn').addEventListener('click', () => {
    const dark = document.documentElement.dataset.theme ? document.documentElement.dataset.theme === 'dark' : matchMedia('(prefers-color-scheme: dark)').matches;
    const next = dark ? 'light' : 'dark';
    document.documentElement.dataset.theme = next;
    try { localStorage.setItem('ocs-theme', next); } catch { /* ignore */ }
    if (POLLING.has(state.view)) loadView(state.view);
  });
}

async function boot() {
  initTheme();
  initMission();
  tools.render();
  load.bind();
  live.start();
  if (window.guide) guide.start();
  try {
    state.info = await api.get('/api/info');
    $('#repo-link').href = state.info.repo_url;
    $('#sb-repo').href = state.info.repo_url;
    setUptime(state.info.version, state.info.uptime_s);
  } catch { /* offline */ }
  show(location.hash.slice(1) || 'overview');
  shell.refresh(0).catch(() => {});
  setInterval(() => { renderUptime(); tick(); }, 2000);
  let resizeTimer;
  window.addEventListener('resize', () => { clearTimeout(resizeTimer); resizeTimer = setTimeout(() => { if (state.view === 'overview') loadView('overview'); }, 200); });
  document.addEventListener('visibilitychange', () => { if (!document.hidden) tick(); });
}
// login.js and guide.js load after this file (all deferred, in order); the console boots once the
// visitor is signed in, and right away on a return visit.
document.addEventListener('DOMContentLoaded', () => (window.gate ? gate.start(boot) : boot()));
