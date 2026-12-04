/* OCS SRE Platform - sign-in screen: fictitious on-call personas, the 3D network scene running on
   the demo's real traffic, and Giga saying hello. Signing in is the door into the demo, not
   security: the API stays open and every persona shares the password printed on the screen. */
(() => {
  'use strict';
  const KEY = 'ocs.session.v1';
  const AVATARS = [['#60a5fa', '#7c3aed'], ['#34d399', '#0ea5e9'], ['#fbbf24', '#f97316'], ['#f472b6', '#8b5cf6']];
  const initials = (name) => name.split(/\s+/).map((w) => w[0] || '').slice(0, 2).join('').toUpperCase();
  const tint = (user) => AVATARS[[...user].reduce((n, c) => n + c.charCodeAt(0), 0) % AVATARS.length];
  const reduced = () => window.matchMedia('(prefers-reduced-motion: reduce)').matches;

  const remember = (s) => {
    try { localStorage.setItem(KEY, JSON.stringify(s)); } catch { /* storage unavailable: signs in again next time */ }
  };
  const recall = () => {
    try {
      const s = JSON.parse(localStorage.getItem(KEY) || 'null');
      return s && typeof s.user === 'string' && typeof s.name === 'string' ? s : null;
    } catch {
      return null;
    }
  };

  // ------------------------------------------------------------------ the gate
  const gate = {
    session: null,
    /** Runs boot() right away when signed in (or with ?nologin, for screenshots), else after the sign-in. */
    start(boot) {
      if (new URLSearchParams(location.search).has('nologin')) {
        document.documentElement.classList.add('authed');
        boot();
        return;
      }
      const s = recall();
      if (s) {
        this.session = s;
        document.documentElement.classList.add('authed');
        boot();
        userChip.render(s);
        return;
      }
      screen.open(boot);
    },
    signOut() {
      try { localStorage.removeItem(KEY); } catch { /* ignore */ }
      location.replace(location.pathname);
    },
  };

  // ------------------------------------------------------------------ the sign-in screen
  const screen = {
    boot: null, scene: null, timer: 0, password: '', users: [], giga: null, hash: '',

    open(boot) {
      this.boot = boot;
      this.hash = location.hash.slice(1);
      document.documentElement.classList.remove('authed');
      for (const s of ['.main-col', '#sidebar', '.bottom-nav']) { const n = $(s); if (n) n.inert = true; }
      this.giga = giga.make('lg');
      $('#lg-giga').replaceChildren(this.giga);
      this.scene = window.scene3d ? scene3d($('#login-scene'), { reduced: reduced() }) : null;
      this.say('Oi! Eu sou a Giga, a assistente do plantão. Escolha um usuário de demonstração e entre: a senha já vem preenchida.');
      this.loadUsers();
      this.pulse();
      this.timer = setInterval(() => this.pulse(), 2000);
      api.get('/api/info').then((i) => { if (i.repo_url) $('#lg-repo').href = i.repo_url; }).catch(() => {});

      $('#login-form').addEventListener('submit', (e) => { e.preventDefault(); this.submit(); });
      $('#lg-eye').addEventListener('click', (e) => {
        const input = $('#lg-pass');
        const show = input.type === 'password';
        input.type = show ? 'text' : 'password';
        e.currentTarget.setAttribute('aria-pressed', String(show));
        e.currentTarget.setAttribute('aria-label', show ? 'Esconder a senha' : 'Mostrar a senha');
      });
      $('#personas').addEventListener('click', (e) => {
        const b = e.target.closest('.persona');
        if (b) this.select(b.dataset.user, true);
      });
      $('#personas').addEventListener('keydown', (e) => this.arrows(e));
      $('#personas').addEventListener('pointermove', (e) => {
        const b = e.target.closest('.persona');
        if (!b || reduced()) return;
        const r = b.getBoundingClientRect();
        const x = (e.clientX - r.left) / r.width;
        const y = (e.clientY - r.top) / r.height;
        b.style.setProperty('--ry', `${((x - 0.5) * 16).toFixed(1)}deg`);
        b.style.setProperty('--rx', `${((0.5 - y) * 14).toFixed(1)}deg`);
        b.style.setProperty('--gx', `${(x * 100).toFixed(0)}%`);
        b.style.setProperty('--gy', `${(y * 100).toFixed(0)}%`);
      });
      $('#personas').addEventListener('pointerout', (e) => {
        const b = e.target.closest('.persona');
        if (b && !b.contains(e.relatedTarget)) { b.style.removeProperty('--rx'); b.style.removeProperty('--ry'); }
      });
      // the glass card leans a little toward the pointer
      $('#login').addEventListener('pointermove', (e) => {
        if (reduced() || window.innerWidth < 960) return;
        const card = $('#login-form');
        card.style.setProperty('--ty', `${((e.clientX / window.innerWidth - 0.5) * 6).toFixed(2)}deg`);
        card.style.setProperty('--tx', `${((0.5 - e.clientY / window.innerHeight) * 5).toFixed(2)}deg`);
      }, { passive: true });
    },

    say(text) {
      giga.speak($('#lg-say'), text, this.giga);
    },

    async loadUsers() {
      try {
        const r = await api.get('/api/users');
        this.users = r.users;
        this.password = r.password;
        $('#lg-pw-hint').textContent = r.password;
        $('#personas').innerHTML = r.users.map((u, i) => {
          const [a1, a2] = AVATARS[i % AVATARS.length];
          return `<button type="button" class="persona" role="radio" aria-checked="false" tabindex="-1" data-user="${esc(u.user)}" style="--a1:${a1};--a2:${a2}">
            <span class="p-avatar">${esc(initials(u.name))}</span>
            <span class="p-text"><strong>${esc(u.name)}</strong><span>${esc(u.role)}</span></span></button>`;
        }).join('');
        this.select(r.users[0].user, false);
      } catch {
        $('#personas').innerHTML = '<p class="lg-wait">Acordando o servidor… isso leva alguns segundos no plano gratuito.</p>';
        setTimeout(() => this.loadUsers(), 2500);
      }
    },

    select(user, talk) {
      const u = this.users.find((x) => x.user === user);
      if (!u) return;
      for (const b of $$('.persona')) {
        const on = b.dataset.user === user;
        b.setAttribute('aria-checked', String(on));
        b.tabIndex = on ? 0 : -1;
      }
      $('#lg-user').value = u.user;
      $('#lg-pass').value = this.password;
      $('#lg-error').hidden = true;
      if (talk) {
        this.say(`${u.name.split(' ')[0]}, ${u.role}. Missão: ${u.mission}`);
        $('#lg-submit').focus({ preventScroll: true });
      }
    },

    arrows(e) {
      const keys = { ArrowRight: 1, ArrowDown: 1, ArrowLeft: -1, ArrowUp: -1 };
      if (!(e.key in keys)) return;
      e.preventDefault();
      const all = $$('.persona');
      const at = all.findIndex((b) => b.getAttribute('aria-checked') === 'true');
      const next = all[(at + keys[e.key] + all.length) % all.length];
      this.select(next.dataset.user, true);
      next.focus();
    },

    async pulse() {
      let p;
      try { p = await api.get('/api/pulse'); } catch { return; }
      if (this.scene) this.scene.pulse(p);
      const tps = this.giga && this.giga.querySelector('.g-tps');
      if (tps) tps.textContent = fmt.num(p.kpi.tps, 1);
      const h = p.health || {};
      const inc = p.incident;
      $('#lg-live').classList.toggle('bad', Boolean(inc));
      $('#lg-live-text').textContent = inc
        ? `Incidente #${inc.id} em andamento · ${fmt.brl(inc.revenue_at_risk_brl)} em risco · entre e ajude`
        : `ao vivo · ${fmt.num(p.kpi.tps, 1)} CCR/s · ${fmt.num(p.kpi.success_pct, 2)} % de sucesso · ${h.nodes_up}/${h.nodes} OCS no ar`;
    },

    async submit() {
      const user = $('#lg-user').value.trim();
      const password = $('#lg-pass').value;
      if (!user || !password) return this.fail('Preencha o usuário e a senha.');
      const btn = $('#lg-submit');
      btn.disabled = true;
      try {
        this.enter(await api.post('/api/login', { user, password }));
      } catch (e) {
        btn.disabled = false;
        this.fail(e.message);
      }
    },

    fail(msg) {
      const err = $('#lg-error');
      err.textContent = msg;
      err.hidden = false;
      const card = $('#login-form');
      card.classList.remove('shake');
      void card.offsetWidth; // restart the animation
      card.classList.add('shake');
      giga.setMood('alert');
      this.say(`Hmm, essa combinação não confere. Todos os usuários de demonstração usam a senha ${this.password || 'mostrada abaixo'}.`);
      setTimeout(() => giga.setMood('ok'), 2500);
    },

    enter(me) {
      const s = { user: me.user, name: me.name, role: me.role, mission: me.mission, start: me.start, handle: me.handle, at: Date.now() };
      remember(s);
      gate.session = s;
      clearInterval(this.timer);
      giga.setMood('happy');
      this.say(`Tudo certo, ${s.name.split(' ')[0]}! Entrando no plantão…`);
      const quick = reduced();
      setTimeout(() => {
        if (this.scene) this.scene.dive();
        $('#login').classList.add('leaving');
        setTimeout(() => {
          if (this.scene) this.scene.stop();
          $('#login').classList.remove('leaving');
          document.documentElement.classList.add('authed');
          for (const sel of ['.main-col', '#sidebar', '.bottom-nav']) { const n = $(sel); if (n) n.inert = false; }
          if (!this.hash) history.replaceState(null, '', `#${s.start}`);
          this.boot();
          userChip.render(s);
          guide.afterLogin(s, true);
        }, quick ? 0 : 700);
      }, quick ? 0 : 450);
    },
  };

  // ------------------------------------------------------------------ who is signed in (topbar)
  const userChip = {
    render(s) {
      const chip = $('#user-chip');
      const [a1, a2] = tint(s.user);
      for (const av of [$('#user-avatar')]) {
        av.textContent = initials(s.name);
        av.style.setProperty('--a1', a1);
        av.style.setProperty('--a2', a2);
      }
      $('#user-name').textContent = s.name;
      $('#user-role').textContent = s.role;
      chip.hidden = false;
      chip.addEventListener('click', () => this.toggle(s));
      document.addEventListener('pointerdown', (e) => {
        if (!$('#user-menu').hidden && !e.target.closest('#user-menu, #user-chip')) this.close();
      });
      document.addEventListener('keydown', (e) => { if (e.key === 'Escape' && !$('#user-menu').hidden) this.close(); });
    },
    toggle(s) {
      const menu = $('#user-menu');
      if (!menu.hidden) return this.close();
      const [a1, a2] = tint(s.user);
      menu.innerHTML = `<div class="um-head"><span class="avatar" style="--a1:${a1};--a2:${a2}">${esc(initials(s.name))}</span>
          <div><strong>${esc(s.name)}</strong><span class="muted small">${esc(s.role)} · usuário fictício</span></div></div>
        <p class="um-mission"><strong>Sua missão</strong>${esc(s.mission)}</p>
        <p class="small muted">No ranking do desafio você aparece como <strong>${esc(live.handle || s.handle || 'operador anônimo')}</strong>: o apelido é deste navegador, não do usuário.</p>
        <div class="um-actions">
          <button class="btn primary small" type="button" data-um="mission">${icon('bell')}Ir para a minha missão</button>
          <button class="btn small" type="button" data-um="giga">${icon('info')}Conversar com a Giga</button>
          <button class="btn small" type="button" data-um="out">${icon('logout')}Trocar de usuário</button>
        </div>`;
      menu.hidden = false;
      $('#user-chip').setAttribute('aria-expanded', 'true');
      menu.onclick = (e) => {
        const b = e.target.closest('[data-um]');
        if (!b) return;
        this.close();
        if (b.dataset.um === 'mission') location.hash = `#${s.start}`;
        else if (b.dataset.um === 'giga') $('.giga-bot').click();
        else gate.signOut();
      };
      menu.querySelector('button').focus({ preventScroll: true });
    },
    close() {
      $('#user-menu').hidden = true;
      $('#user-chip').setAttribute('aria-expanded', 'false');
    },
  };

  window.gate = gate;
})();
