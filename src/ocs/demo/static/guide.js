/* OCS SRE Platform - Giga, the on-call assistant.
   - the mascot: CSS 3D layers (antenna, head, face, eyes, torso) that turn toward the pointer;
     the chest screen shows the live CCR/s and the mood follows the platform (blue all good,
     red incident, amber challenge running, green just recovered);
   - guided tours per page: a spotlight on each part, a balloon that explains it, step by step;
   - live comments: an incident opening or closing, the challenge starting or being solved.
   What the visitor has already seen is remembered in localStorage, so nothing repeats. */
(() => {
  'use strict';
  const KEY = 'ocs.guide.v1';

  // ------------------------------------------------------------------ memory
  const store = (() => {
    const base = { views: {}, welcomed: false, quiet: false };
    try {
      return Object.assign(base, JSON.parse(localStorage.getItem(KEY) || '{}'));
    } catch {
      return base;
    }
  })();
  const save = () => {
    try {
      localStorage.setItem(KEY, JSON.stringify(store));
    } catch {
      /* private browsing without storage: Giga just forgets sooner */
    }
  };
  const reduced = () => window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  const narrow = () => window.matchMedia('(max-width: 719px)').matches;

  /** el('div.a.b', {attr}, ...children): small DOM builder (text children are escaped). */
  function el(spec, attrs = {}, ...kids) {
    const [tag, ...cls] = spec.split('.');
    const node = document.createElement(tag || 'div');
    if (cls.length) node.className = cls.join(' ');
    for (const [k, v] of Object.entries(attrs || {})) {
      if (v === false || v === null || v === undefined) continue;
      if (k.startsWith('on')) node.addEventListener(k.slice(2), v);
      else node.setAttribute(k, v === true ? '' : v);
    }
    for (const k of kids.flat()) if (k !== null && k !== undefined && k !== false) node.append(k);
    return node;
  }
  const svgIcon = (name) => {
    const s = el('span.g-ico');
    s.innerHTML = icon(name);
    return s;
  };

  // ------------------------------------------------------------------ the mascot
  const mounted = new Set();
  let tpsText = '—';
  let currentMood = 'ok';

  /** A Giga: size 'sm' (tour balloon), 'md' (dock) or 'lg' (sign-in screen). */
  function make(size = 'md') {
    const g = el('div', { class: `giga giga-${size}`, 'aria-hidden': 'true', 'data-mood': currentMood });
    g.innerHTML = `<div class="g-rig"><div class="g-float">
        <div class="g-antenna"><span class="g-stem"></span><span class="g-wave"></span><span class="g-wave w2"></span><span class="g-tip"></span></div>
        <span class="g-ear l"></span><span class="g-ear r"></span>
        <div class="g-head"><div class="g-face"><span class="g-eye l"></span><span class="g-eye r"></span><span class="g-mouth"></span></div>
          <span class="g-cheek l"></span><span class="g-cheek r"></span></div>
        <span class="g-arm l"></span><span class="g-arm r"></span>
        <div class="g-torso"><div class="g-screen"><b class="g-tps"></b><i>CCR/s</i></div></div>
      </div></div><span class="g-shadow"></span>`;
    g.querySelector('.g-tps').textContent = tpsText;
    mounted.add(g);
    return g;
  }
  const alive = () => [...mounted].filter((g) => g.isConnected);
  function setMood(m) {
    currentMood = m;
    for (const g of alive()) g.dataset.mood = m;
  }

  // The head follows the pointer (a few degrees, so it reads as 3D without getting dizzy).
  let aim = null;
  let aimRaf = 0;
  window.addEventListener(
    'pointermove',
    (e) => {
      aim = [e.clientX, e.clientY];
      if (!aimRaf && !reduced()) aimRaf = requestAnimationFrame(follow);
    },
    { passive: true },
  );
  function follow() {
    aimRaf = 0;
    if (!aim) return;
    for (const g of alive()) {
      const r = g.getBoundingClientRect();
      if (!r.width) continue;
      const dx = aim[0] - (r.left + r.width / 2);
      const dy = aim[1] - (r.top + r.height * 0.35);
      g.style.setProperty('--ry', `${clamp(dx / 14, -32, 32).toFixed(1)}deg`);
      g.style.setProperty('--rx', `${clamp(-dy / 18, -20, 20).toFixed(1)}deg`);
    }
  }

  // ------------------------------------------------------------------ speech
  const typers = new WeakMap();
  /** Types the text letter by letter with Giga's mouth moving. The full text is reserved
      (invisible) so the balloon does not grow while typing; screen readers get it at once. */
  function speak(target, text, who) {
    silence(target, who);
    if (reduced()) {
      target.textContent = text;
      return;
    }
    const typed = el('span.type-live', { 'aria-hidden': 'true' });
    target.replaceChildren(el('span.type-room', { 'aria-hidden': 'true' }, text), typed, el('span.sr-only', {}, text));
    const gs = who ? [who].flat() : [];
    gs.forEach((g) => g.classList.add('talking'));
    let i = 0;
    const timer = setInterval(() => {
      i += 2;
      typed.textContent = text.slice(0, i);
      if (i >= text.length) silence(target, who);
    }, 16);
    typers.set(target, timer);
  }
  function silence(target, who) {
    clearInterval(typers.get(target));
    typers.delete(target);
    if (who) [who].flat().forEach((g) => g.classList.remove('talking'));
  }

  // ------------------------------------------------------------------ dock: Giga in the corner
  const dockGiga = make('md');
  const bot = el('button.giga-bot', { type: 'button', 'data-tour': 'giga', 'aria-label': 'Giga, a assistente do plantão: pedir ajuda', 'aria-expanded': 'false', 'aria-controls': 'giga-say' }, dockGiga, el('span.giga-ping', { 'aria-hidden': 'true' }));
  const sayText = el('p.say-text', { 'aria-live': 'polite' });
  const sayActions = el('div.say-actions');
  const sayClose = el('button.icon-btn.say-close', { type: 'button', 'aria-label': 'Fechar o balão', onclick: () => hush() }, svgIcon('close'));
  const say = el('div.giga-say', { id: 'giga-say', role: 'dialog', 'aria-label': 'Giga, a assistente do plantão', hidden: true }, sayClose, el('div.say-name', {}, 'Giga ', el('span', {}, '· assistente do plantão')), sayText, sayActions);
  const dock = el('div.giga-dock', { hidden: true }, say, bot);
  let sayTimer = null;

  /** Giga speaks in the balloon. actions: [{ label, primary, run }]. */
  function talk(text, actions = [], opts = {}) {
    clearTimeout(sayTimer);
    say.hidden = false;
    bot.setAttribute('aria-expanded', 'true');
    dockGiga.classList.toggle('waving', Boolean(opts.wave));
    speak(sayText, text, dockGiga);
    sayActions.replaceChildren(
      ...actions.map((a) =>
        el(`button.btn.small${a.primary ? '.primary' : ''}`, {
          type: 'button',
          onclick: () => {
            hush();
            a.run();
          },
        }, a.label),
      ),
    );
    if (opts.timeout) sayTimer = setTimeout(hush, opts.timeout);
  }
  function hush() {
    clearTimeout(sayTimer);
    silence(sayText, dockGiga);
    dockGiga.classList.remove('waving');
    bot.classList.remove('hint');
    say.hidden = true;
    bot.setAttribute('aria-expanded', 'false');
  }

  const first = () => (window.gate && gate.session ? gate.session.name.split(' ')[0] : '');
  const pageTitle = (view) => (NAV[view] ? NAV[view][1] : 'esta tela');

  bot.addEventListener('click', () => {
    if (!say.hidden) return hush();
    talk(`Oi${first() ? `, ${first()}` : ''}! Posso explicar ${pageTitle(state.view)} passo a passo, contar o que está acontecendo agora ou te levar ao desafio.`, [
      { label: 'Tour desta tela', primary: true, run: () => tour(state.view) },
      { label: 'O que está acontecendo?', run: () => talk(summary(state.pulse), [], { timeout: 16000 }) },
      { label: 'Como jogar o desafio', run: () => go('chaos', () => tour('chaos')) },
      { label: store.quiet ? 'Ligar meus avisos' : 'Silenciar meus avisos', run: () => setQuiet(!store.quiet) },
    ]);
  });

  function setQuiet(on) {
    store.quiet = on;
    save();
    talk(on ? 'Combinado, fico quietinha. Continuo mudando de cor quando algo acontecer, e é só clicar em mim para conversar.' : 'Avisos ligados: eu falo quando um incidente abrir, fechar ou quando o pager tocar.', [], { timeout: 6000 });
  }

  /** What is happening right now, in one paragraph, from the live pulse. */
  function summary(p) {
    if (!p || !p.kpi) return 'Ainda estou conectando no fluxo ao vivo. Tente de novo em um segundo.';
    const h = p.health || {};
    const parts = [`Agora passam ${fmt.num(p.kpi.tps, 1)} CCR/s, com ${fmt.num(p.kpi.success_pct, 2)} % de sucesso e p99 de ${fmt.num(p.kpi.p99_ms, 1)} ms.`, `${h.nodes_up} de ${h.nodes} nós OCS no ar${h.alerts ? `, ${plural(h.alerts, 'alerta ativo', 'alertas ativos')}` : ', nenhum alerta ativo'}.`];
    if (p.incident) parts.push(`Atenção: o incidente #${p.incident.id} (${p.incident.kind}) está aberto há ${fmt.dur(Math.round(p.incident.duration_s))}, com ${fmt.brl(p.incident.revenue_at_risk_brl)} em risco.`);
    else parts.push('Nenhum incidente aberto.');
    if (p.challenge && p.challenge.status === 'running') parts.push(`E tem um desafio do plantão correndo: ${p.challenge.started_by} está com o pager.`);
    parts.push(`${plural(p.viewers || 1, 'pessoa está', 'pessoas estão')} com a console aberta.`);
    return parts.join(' ');
  }

  /** Go to a page and run something once it has rendered. */
  function go(view, then) {
    if (state.view === view) return then && setTimeout(then, 60);
    location.hash = `#${view}`;
    if (then) setTimeout(then, reduced() ? 80 : 650);
  }

  // ------------------------------------------------------------------ tours
  // t: selector or list of selectors (the first visible wins). optional: skipped when absent.
  const T = (name) => `[data-tour="${name}"]`;
  const HEAD = (view) => `#view-${view} .page-head`;
  const NAVS = [T('nav'), T('bnav')];

  const TOURS = {
    overview: () => [
      { title: `Oi${first() ? `, ${first()}` : ''}! Eu sou a Giga`, text: 'A assistente do plantão. Em um minuto eu mostro como este sistema de tarifação funciona e onde agir quando ele falha. Use os botões ou as setas do teclado; Esc encerra.' },
      { t: T('mission'), optional: true, title: 'Por que isto existe', text: 'No pré-pago, a rede pede ao OCS autorização para cada MB, minuto e SMS, em milissegundos. Se ele falha, a operadora perde receita ou o cliente fica sem serviço.' },
      { t: T('live'), title: 'Ao vivo de verdade', text: 'Este ponto verde é o fluxo em tempo real: um quadro por segundo, enviado pelo servidor (Server-Sent Events). Nada aqui é vídeo ou dado gravado.' },
      { t: T('viewers'), optional: true, title: 'Você não está sozinho', text: 'Quantas pessoas estão com a console aberta agora. O que uma delas quebra, todas veem.' },
      { t: T('impact'), title: 'Impacto no negócio', text: 'Quanto de receita está passando e quanto está em risco, em reais, a cada segundo. Num incidente é o primeiro número que a gerência pergunta.' },
      { t: T('kpis'), title: 'Os sinais vitais', text: 'Vazão, sucesso, latência p99, sessões, receita e CDRs. Sucesso e latência são os SLIs: o que o cliente sente.' },
      { t: T('topology'), title: 'Como o tráfego anda', text: 'O gateway da rede fala Diameter com o DRA, que distribui entre dois nós OCS. Se um cai, o DRA desvia para o outro: é o failover. Embaixo você aumenta o tráfego.' },
      { t: T('nodes'), title: 'Onde o diagnóstico começa', text: 'Erros e lentidão de cada nó nos últimos 10 s. Quando algo quebra, compare as linhas: o nó doente se destaca.' },
      { t: NAVS, title: 'O resto da console', text: 'SLO e alertas: error budget e incidentes. Assinantes: saldos e CDRs. Simulador: uma sessão 4G ou 5G passo a passo. Caos e carga: quebrar e consertar. Ferramentas: as CLIs do projeto.' },
      { t: T('giga'), title: 'Estou sempre aqui', text: 'Clique em mim para ver o tour da tela em que você estiver ou perguntar o que está acontecendo. Quando um incidente abrir, eu aviso e fico vermelha.' },
    ],
    diagnose: () => [
      { t: T('impact'), title: 'O tamanho do problema', text: 'Receita em risco e clientes afetados neste minuto. É assim que um incidente vira número de negócio.' },
      { t: T('nodes'), title: 'Qual nó está doente?', text: 'Compare Erros 10 s e Lentas 10 s de cada linha. Muitos erros: o nó devolve falha. Muita lentidão: ele atrasa as respostas. Fora do ar: o DRA já desviou o tráfego.' },
      { t: T('kpis'), title: 'Confirme nos sinais', text: 'Sucesso abaixo de 99 % ou p99 acima de 50 ms quebram o SLO. Eles voltam ao normal quando você cura o nó certo.' },
      { title: 'Hora de agir', text: 'Em Caos e carga, clique em Curar no nó doente. Se errar, sem drama: no desafio custa 20 s de penalidade.' },
    ],
    sre: () => [
      { t: HEAD('sre'), title: 'SLO e alertas', text: 'O serviço medido como manda o SRE: um objetivo (SLO), quanto de falha ainda cabe no mês (error budget) e a velocidade com que ele queima (burn rate).' },
      { t: T('slo-stats'), title: 'O resumo', text: 'Disponibilidade e latência medidas no DRA, o orçamento que resta e os alertas ativos.' },
      { t: T('slo-cards'), title: 'Burn rate por janela', text: 'Cada barra é uma janela de tempo. Queimar o orçamento muito rápido em duas janelas ao mesmo tempo dispara page; um soluço curto não acorda ninguém.' },
      { t: T('alerts'), title: 'Alertas', text: 'As mesmas regras multi-janela do Prometheus do projeto, cada uma com o seu runbook.' },
      { t: T('incidents'), title: 'Incidentes e postmortem', text: 'Abrem sozinhos quando o cliente sentiria a falha e fecham depois de 10 s normais. Clique num incidente para ler o postmortem, com tempo de detecção e de recuperação.' },
    ],
    subscribers: () => [
      { t: HEAD('subscribers'), title: 'Assinantes', text: 'Os clientes pré-pagos da demo: saldo (ABMF), reservas em aberto, ledger e CDRs.' },
      { t: T('sub-toolbar'), title: 'Busca', text: 'Filtre pelo número (MSISDN). A busca do topo, com a tecla /, também chega aqui.' },
      { t: T('sub-list'), title: 'Abra um assinante', text: 'Recarregue ou suspenda e a próxima CCR já sente o efeito: suspenso é recusado, sem saldo recebe 4012.' },
    ],
    simulate: () => [
      { t: HEAD('simulate'), title: 'Simulador de rede', text: 'Aqui você é o gateway da operadora (PGW no 4G, SMF no 5G). Cada botão manda uma mensagem real pelo DRA até um nó OCS.' },
      { t: T('sim-mode'), title: 'Escolha a rede', text: '4G usa Diameter Gy; 5G usa HTTP (Nchf); Eventos cobra SMS e consulta saldo e preço.' },
      { t: T('sim-params'), title: 'Monte a sessão', text: 'Assinante, serviço, lugar e horário. Roaming e horário de pico mudam a tarifa; o app da operadora é zero-rating.' },
      { t: ['#gy-open', '#nchf-create', '[data-event="sms"]'], title: 'Inicie, consuma, encerre', text: 'CCR-I reserva saldo, CCR-U informa o consumo e pede mais, CCR-T fecha a sessão e gera o CDR.' },
      { t: T('ladder'), title: 'O diagrama', text: 'Cada seta é uma mensagem de verdade. Clique numa seta para ver os AVPs, os campos do Diameter.' },
      { t: T('balance'), title: 'O saldo mexe', text: 'Reservado, consumido e disponível, atualizados a cada mensagem.' },
    ],
    chaos: () => [
      { t: T('challenge'), title: 'Desafio do plantão', text: 'Uma falha oculta num dos nós e um cronômetro. Ache o nó doente pelos sinais e cure. Curar o errado custa 20 s. Os 10 melhores tempos entram no ranking.' },
      { t: T('chaos'), title: 'Injeção de falhas', text: 'Derrube um nó, deixe-o lento ou faça-o devolver erros. O DRA tenta desviar; o SLO e o impacto em R$ contam o resto. Depois, Curar.' },
      { t: T('load'), title: 'Teste de carga', text: 'Dispare milhares de sessões pelo DRA e baixe a captura pcap para abrir no Wireshark.' },
    ],
    tools: () => [
      { t: HEAD('tools'), title: 'Ferramentas', text: 'As mesmas linhas de comando do repositório, rodando aqui no servidor.' },
      { t: T('tools'), title: 'Experimente', text: 'Sonda de rede, conciliação de receita, SLA de fornecedor e diagnóstico de Oracle. Cada cartão mostra o comando equivalente.' },
    ],
  };

  function visible(node) {
    const r = node.getBoundingClientRect();
    if (r.width < 2 || r.height < 2) return false;
    if (r.right <= 0 || r.left >= window.innerWidth) return false; // sidebar closed on phones
    return window.getComputedStyle(node).visibility !== 'hidden';
  }
  function find(sel) {
    if (!sel) return null;
    for (const s of [sel].flat()) for (const node of document.querySelectorAll(s)) if (visible(node)) return node;
    return null;
  }
  const inChrome = (node) => Boolean(node.closest('.topbar, .bottom-nav, .sidebar, .giga-dock'));

  let st = null;
  const layer = el('div.guide-layer', { hidden: true });
  const block = el('div.guide-block');
  const spot = el('div.guide-spot', { 'aria-hidden': 'true' });
  const popGiga = make('sm');
  const popStep = el('span.pop-step');
  const popTitle = el('h3', { id: 'guide-pop-title' });
  const popText = el('p.pop-text', { id: 'guide-pop-text' });
  const popDots = el('div.pop-dots', { 'aria-hidden': 'true' });
  const prevBtn = el('button.btn.small', { type: 'button' }, 'Voltar');
  const nextBtn = el('button.btn.small.primary', { type: 'button' });
  const closeBtn = el('button.icon-btn.pop-close', { type: 'button', 'aria-label': 'Encerrar o tour' }, svgIcon('close'));
  const pop = el('div.guide-pop', { role: 'dialog', 'aria-modal': 'true', 'aria-labelledby': 'guide-pop-title', 'aria-describedby': 'guide-pop-text' },
    el('span.pop-arrow', { 'aria-hidden': 'true' }),
    el('div.pop-head', {}, el('span.pop-giga', {}, popGiga), el('div.grow', {}, popStep, popTitle), closeBtn),
    popText,
    el('div.pop-foot', {}, popDots, el('span.spacer'), prevBtn, nextBtn));
  layer.append(block, spot, pop);

  function tour(key = state.view) {
    hush();
    const steps = (TOURS[key] || (() => [{ t: HEAD(key), title: pageTitle(key), text: 'O título e a descrição no alto explicam o que esta tela faz.' }]))().filter((s) => !s.optional || find(s.t));
    if (!steps.length) return;
    endTour(false);
    st = { key, steps, i: 0, target: null, raf: 0, last: '' };
    store.views[key] = true;
    save();
    layer.hidden = false;
    document.body.classList.add('touring');
    popDots.replaceChildren(...steps.map(() => el('span')));
    showStep(0);
    loop();
  }

  function showStep(i) {
    if (!st) return;
    st.i = clamp(i, 0, st.steps.length - 1);
    const step = st.steps[st.i];
    st.target = find(step.t);
    st.last = '';
    popStep.textContent = `Passo ${st.i + 1} de ${st.steps.length}`;
    popTitle.textContent = step.title;
    speak(popText, step.text, popGiga);
    [...popDots.children].forEach((d, k) => d.classList.toggle('on', k === st.i));
    prevBtn.hidden = st.i === 0;
    nextBtn.textContent = st.i === st.steps.length - 1 ? 'Concluir' : 'Próximo';
    pop.classList.toggle('centered', !st.target);
    spot.classList.toggle('off', !st.target);
    if (st.target && !inChrome(st.target)) {
      const r = st.target.getBoundingClientRect();
      const topGap = 84;
      const bottom = window.innerHeight * (narrow() ? 0.5 : 0.82);
      if (r.top < topGap || r.bottom > bottom) {
        const y = window.scrollY + r.top - (narrow() ? topGap : Math.max(topGap, (window.innerHeight - Math.min(r.height, window.innerHeight * 0.55)) / 2));
        window.scrollTo({ top: Math.max(0, y), behavior: reduced() ? 'auto' : 'smooth' });
      }
    }
    nextBtn.focus({ preventScroll: true });
  }

  function loop() {
    if (!st) return;
    place();
    st.raf = requestAnimationFrame(loop);
  }

  /** Re-places the spotlight and the balloon every frame (the page scrolls and re-renders). */
  function place() {
    const step = st.steps[st.i];
    if (st.target && !st.target.isConnected) st.target = find(step.t);
    const vw = window.innerWidth;
    const vh = window.innerHeight;
    const r = st.target ? st.target.getBoundingClientRect() : null;
    const key = r ? `${r.left | 0},${r.top | 0},${r.width | 0},${r.height | 0},${vw},${vh}` : `c,${vw},${vh}`;
    if (key === st.last) return;
    st.last = key;
    const sheet = narrow();
    pop.classList.toggle('sheet', sheet);
    if (!r) {
      spot.classList.add('off');
      pop.classList.add('centered');
      pop.classList.remove('sheet-top');
      pop.style.left = '';
      pop.style.top = '';
      return;
    }
    spot.classList.remove('off');
    pop.classList.remove('centered');
    const pad = 8;
    const sx = Math.max(4, r.left - pad);
    const sy = Math.max(4, r.top - pad);
    spot.style.left = `${sx}px`;
    spot.style.top = `${sy}px`;
    spot.style.width = `${Math.max(0, Math.min(vw - 4, r.right + pad) - sx)}px`;
    spot.style.height = `${Math.max(0, Math.min(vh - 4, r.bottom + pad) - sy)}px`;
    if (sheet) {
      pop.classList.toggle('sheet-top', r.top + r.height / 2 > vh * 0.5);
      pop.style.left = '';
      pop.style.top = '';
      return;
    }
    const pw = pop.offsetWidth;
    const ph = pop.offsetHeight;
    const gap = 16;
    const m = 12;
    const cx = r.left + r.width / 2;
    let side = 'below';
    let topY = r.bottom + gap;
    let left = clamp(cx - pw / 2, m, vw - pw - m);
    if (topY + ph > vh - m) {
      const fitsRight = r.right + gap + pw <= vw - m;
      if (r.top - gap - ph >= m) {
        side = 'above';
        topY = r.top - gap - ph;
      } else if (fitsRight || r.left - gap - pw >= m) {
        // tall targets (the side menu): the balloon goes beside them, not over them
        side = fitsRight ? 'right' : 'left';
        left = fitsRight ? r.right + gap : r.left - gap - pw;
        topY = clamp(r.top + 24, m, vh - ph - m);
      } else {
        side = 'inside';
        topY = clamp(r.top + 24, m, vh - ph - m);
      }
    }
    pop.dataset.side = side;
    pop.style.left = `${Math.round(left)}px`;
    pop.style.top = `${Math.round(topY)}px`;
    pop.style.setProperty('--ax', `${Math.round(clamp(cx - left, 22, pw - 22))}px`);
    pop.style.setProperty('--ay', `${Math.round(clamp(Math.max(r.top, 0) + 44 - topY, 22, ph - 22))}px`);
  }

  function endTour(completed) {
    if (!st) return;
    cancelAnimationFrame(st.raf);
    silence(popText, popGiga);
    const { key } = st;
    st = null;
    layer.hidden = true;
    document.body.classList.remove('touring');
    // something that happened during the tour (an incident, the pager) beats the "what next" tip
    if (queued) flushQueue();
    else if (completed) afterTour(key);
  }

  function afterTour(key) {
    const s = window.gate && gate.session;
    if (key === 'overview' && s && s.start && s.start !== 'overview') {
      talk(`Pronto! Agora a sua missão como ${s.role}: ${s.mission}`, [{ label: `Ir para ${pageTitle(s.start)}`, primary: true, run: () => go(s.start, () => tour(s.start)) }, { label: 'Depois', run: () => {} }], { wave: true });
    } else if (key === 'overview') {
      talk('Pronto! Quer sentir na pele? Assuma o pager no desafio do plantão e tente entrar no ranking.', [{ label: 'Assumir o plantão', primary: true, run: () => go('chaos', () => tour('chaos')) }, { label: 'Depois', run: () => {} }], { wave: true });
    } else if (key === 'diagnose') {
      talk('Achou o suspeito? É em Caos e carga que se cura o nó.', [{ label: 'Ir para Caos e carga', primary: true, run: () => go('chaos') }], { timeout: 14000 });
    }
  }

  prevBtn.addEventListener('click', () => showStep(st.i - 1));
  nextBtn.addEventListener('click', () => (st.i >= st.steps.length - 1 ? endTour(true) : showStep(st.i + 1)));
  closeBtn.addEventListener('click', () => endTour(false));
  block.addEventListener('click', () => nextBtn.focus());
  document.addEventListener('keydown', (e) => {
    if (st) {
      if (e.key === 'Escape') {
        e.preventDefault();
        endTour(false);
      } else if (e.key === 'ArrowRight') {
        e.preventDefault();
        nextBtn.click();
      } else if (e.key === 'ArrowLeft' && st.i > 0) {
        e.preventDefault();
        showStep(st.i - 1);
      } else if (e.key === 'Tab') {
        // focus stays inside the balloon while the tour is open
        const items = [...pop.querySelectorAll('button')].filter((b) => !b.hidden);
        const at = items.indexOf(document.activeElement);
        e.preventDefault();
        items[(at + (e.shiftKey ? -1 : 1) + items.length) % items.length].focus();
      }
      return;
    }
    if (e.key === 'Escape' && !say.hidden) hush();
  });
  window.addEventListener('resize', () => {
    if (st) st.last = '';
  });

  // ------------------------------------------------------------------ live comments
  const seen = { inc: new Set(), res: new Set(), ch: new Set(), solved: new Set() };
  let queued = null;
  let happyUntil = 0;
  let passive = false;

  /** Say it now, or right after the tour the visitor is watching. */
  function notice(text, actions, opts) {
    if (st) {
      queued = [text, actions, opts];
      return;
    }
    talk(text, actions, opts);
  }
  function flushQueue() {
    const q = queued;
    queued = null;
    if (q) setTimeout(() => talk(...q), 400);
  }

  function onPulse(p) {
    if (!p || !p.kpi) return;
    tpsText = fmt.num(p.kpi.tps, 1);
    for (const g of alive()) g.querySelector('.g-tps').textContent = tpsText;
    const inc = p.incident;
    const ch = p.challenge;
    const lastInc = p.last_incident;
    const now = Date.now();
    setMood(inc ? 'alert' : ch && ch.status === 'running' ? 'focus' : happyUntil > now ? 'happy' : 'ok');
    if (passive || dock.hidden) return;
    const me = live.handle;
    const loud = !store.quiet;

    if (inc && !seen.inc.has(inc.id)) {
      seen.inc.add(inc.id);
      if (loud) notice(`Alerta! Incidente #${inc.id}: ${inc.kind}. ${fmt.int(inc.failed_ccr)} CCRs com falha e ${fmt.brl(inc.revenue_at_risk_brl)} em risco até agora. Quer ajuda para achar a causa?`, [{ label: 'Me mostre onde olhar', primary: true, run: () => go('overview', () => tour('diagnose')) }, { label: 'Agora não', run: () => {} }], { wave: true });
    }
    if (lastInc && lastInc.resolved_at && !seen.res.has(lastInc.id) && p.t - lastInc.resolved_at < 30) {
      seen.res.add(lastInc.id);
      happyUntil = now + 9000;
      setMood('happy');
      if (loud) notice(`Recuperado! O incidente #${lastInc.id} durou ${secs(lastInc.ttr_s)}${lastInc.ttd_s !== null && lastInc.ttd_s !== undefined ? ` e foi detectado em ${secs(lastInc.ttd_s)}` : ''}. O postmortem já está pronto.`, [{ label: 'Ler o postmortem', primary: true, run: () => incidents.open(lastInc.id) }], { timeout: 15000, wave: true });
    }
    if (ch && ch.status === 'running' && !seen.ch.has(ch.id)) {
      seen.ch.add(ch.id);
      if (ch.started_by === me) notice('O pager tocou! Um nó ficou doente e o cronômetro está correndo. Quer uma dica de onde olhar?', [{ label: 'Quero a dica', primary: true, run: () => go('overview', () => tour('diagnose')) }, { label: 'Vou sozinho', run: () => {} }]);
      else if (loud) notice(`${ch.started_by} assumiu o pager: tem um desafio do plantão correndo. Dá para ajudar a achar o nó doente!`, [{ label: 'Ver o desafio', primary: true, run: () => go('chaos') }], { timeout: 12000 });
    }
    if (ch && ch.status === 'solved' && !seen.solved.has(ch.id) && ch.solved_by === me) {
      seen.solved.add(ch.id);
      happyUntil = now + 9000;
      setMood('happy');
      notice(`Mandou bem! Plantão resolvido em ${fmt.num(ch.score_s, 1)} s.`, [], { timeout: 7000, wave: true });
    }
  }

  // ------------------------------------------------------------------ wiring with the console
  let offerTimer = 0;
  let greeting = false;

  function onView(view) {
    if (st) endTour(false);
    clearTimeout(offerTimer);
    if (passive || dock.hidden || !TOURS[view]) return;
    offerTimer = setTimeout(() => {
      if (st || greeting || !say.hidden || store.views[view] || state.view !== view) return;
      store.views[view] = true;
      save();
      bot.classList.add('hint');
      talk(`Primeira vez em ${pageTitle(view)}? Posso mostrar como esta tela funciona.`, [{ label: 'Mostrar', primary: true, run: () => tour(view) }, { label: 'Agora não', run: () => {} }], { timeout: 12000, wave: true });
    }, 900);
  }

  function start() {
    passive = new URLSearchParams(location.search).has('nologin');
    document.body.append(layer, dock);
    dock.hidden = false;
    if (state.pulse) onPulse(state.pulse);
  }

  /** Right after signing in. fresh: the visitor just typed the password (not a reload). */
  function afterLogin(session, fresh) {
    if (!fresh) return;
    greeting = true;
    store.views[session.start] = true;
    const welcome = !store.welcomed;
    store.welcomed = true;
    save();
    setTimeout(() => {
      greeting = false;
      if (welcome) {
        talk(`Oi, ${first()}! Eu sou a Giga, a assistente do plantão. Você entrou como ${session.role}. Sua missão: ${session.mission}`, [{ label: 'Fazer o tour', primary: true, run: () => go('overview', () => tour('overview')) }, { label: 'Explorar sozinho', run: () => talk('Combinado! Se precisar, é só clicar em mim aqui no canto.', [], { timeout: 5000 }) }], { wave: true });
      } else {
        talk(`Oi de novo, ${first()}! Missão de ${session.role}: ${session.mission}`, [{ label: 'Tour desta tela', primary: true, run: () => tour(state.view) }, { label: 'Valeu', run: () => {} }], { timeout: 14000, wave: true });
      }
    }, reduced() ? 100 : 900);
  }

  window.giga = { make, speak, silence, setMood };
  window.guide = { start, onView, onPulse, afterLogin, tour, talk, hush };
})();
