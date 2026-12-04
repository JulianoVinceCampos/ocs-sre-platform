/* OCS SRE Platform - 3D scene behind the sign-in screen. Canvas 2D with a hand-written
   perspective projection: no library and no build step, like the rest of the console.

   A field of cell towers sends credit requests (CCR) to the DRA, which forwards each one to one
   of the two OCS nodes; the answers (CCA) fly back in green. The packet rate and the failures
   follow the demo's real traffic (/api/pulse): when the platform is in trouble the scene turns
   red, and with a node down every packet goes to the survivor, which is the DRA failover. */
(() => {
  'use strict';

  const C = {
    grid: [96, 140, 220],
    tower: [125, 160, 215],
    ccr: [96, 165, 250],
    cca: [52, 211, 153],
    err: [248, 113, 113],
    dra: [167, 139, 250],
    ocs: [96, 165, 250],
  };
  const rgba = (c, a) => `rgba(${c[0]},${c[1]},${c[2]},${Math.max(0, Math.min(1, a)).toFixed(3)})`;
  const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
  const quad = (a, c, b, t) => {
    const u = 1 - t;
    return [u * u * a[0] + 2 * u * t * c[0] + t * t * b[0], u * u * a[1] + 2 * u * t * c[1] + t * t * b[1], u * u * a[2] + 2 * u * t * c[2] + t * t * b[2]];
  };

  /** Draws the scene on the canvas. Returns { stop, pulse(p), dive() }. */
  function scene3d(canvas, opts = {}) {
    const ctx = canvas.getContext('2d');
    if (!ctx) return { stop() {}, pulse() {}, dive() {} };
    const reduced = Boolean(opts.reduced);

    // ------------------------------------------------------------------ world
    const DRA = [0, 0.56, 0.05];
    const NODES = {
      a: { name: 'OCS-A', at: [-0.62, 0, -0.5], flash: 0, err: 0 },
      b: { name: 'OCS-B', at: [0.62, 0, -0.5], flash: 0, err: 0 },
    };
    const BOX = { w: 0.15, h: 0.44 };
    const top = (n) => [n.at[0], BOX.h + 0.02, n.at[2]];
    let seed = 7;
    const rnd = () => ((seed = (seed * 16807) % 2147483647) / 2147483647);
    const towers = Array.from({ length: 18 }, (_, i) => {
      const a = (i / 18) * Math.PI * 2 + rnd() * 0.25;
      const r = 1.05 + rnd() * 0.75;
      const h = 0.22 + rnd() * 0.2;
      return { at: [Math.cos(a) * r, 0, Math.sin(a) * r * 0.85 + 0.15], h, phase: rnd() * 6.28, ring: 0 };
    });
    const tip = (t) => [t.at[0], t.h, t.at[2]];
    const stars = Array.from({ length: 120 }, () => [Math.random(), Math.random() * 0.7, Math.random() * 1.3 + 0.2, Math.random() * 6.28]);
    const packets = [];

    // ------------------------------------------------------------------ live inputs
    let tps = 8;
    let errRatio = 0;
    let nodesUp = 2;

    // ------------------------------------------------------------------ camera
    let w = 0;
    let h = 0;
    let L = { cx: 0, cy: 0, F: 1 };
    let yaw = -0.35;
    const pitch = 0.44;
    let D = 3.7;
    let aimX = 0;
    let aimY = 0;
    let lookX = 0;
    let lookY = 0;
    let diveAt = 0;
    let frame = 0;
    let last = performance.now();
    let spawnIn = 0;
    let raf = 0;
    let running = true;

    function layout() {
      const wide = w >= 960;
      L = wide
        ? { cx: w * 0.33, cy: h * 0.6, F: Math.min(w * 0.62, h * 1.15) }
        : { cx: w * 0.5, cy: Math.min(h * 0.27, 250), F: Math.min(w * 1.05, 430) };
    }

    function resize() {
      const dpr = Math.min(2, window.devicePixelRatio || 1);
      w = canvas.clientWidth || window.innerWidth;
      h = canvas.clientHeight || window.innerHeight;
      canvas.width = Math.round(w * dpr);
      canvas.height = Math.round(h * dpr);
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      layout();
      if (reduced) draw(0);
    }

    /** World point to screen: orbit around the target, camera above looking down. */
    function P(p) {
      const x = p[0];
      const y = p[1] - 0.22;
      const z = p[2];
      const a = yaw + lookX;
      const b = pitch + lookY;
      const ca = Math.cos(a);
      const sa = Math.sin(a);
      const cb = Math.cos(b);
      const sb = Math.sin(b);
      const x1 = x * ca - z * sa;
      const z1 = x * sa + z * ca;
      const y1 = y * cb + z1 * sb;
      const z2 = z1 * cb - y * sb;
      const d = Math.max(0.2, D + z2);
      const f = L.F / d;
      // near: 1, far: 0 (used to fade what is behind)
      const near = clamp((D + 1.9 - d) / 3.8, 0, 1);
      return { x: L.cx + x1 * f, y: L.cy - y1 * f, d, f, near };
    }

    function line(a, b, color, alpha, width = 1) {
      const pa = P(a);
      const pb = P(b);
      ctx.strokeStyle = rgba(color, alpha * (0.35 + 0.65 * (pa.near + pb.near) / 2));
      ctx.lineWidth = width;
      ctx.beginPath();
      ctx.moveTo(pa.x, pa.y);
      ctx.lineTo(pb.x, pb.y);
      ctx.stroke();
    }

    function glow(p, r, color, alpha) {
      const g = ctx.createRadialGradient(p.x, p.y, 0, p.x, p.y, r);
      g.addColorStop(0, rgba(color, alpha));
      g.addColorStop(1, rgba(color, 0));
      ctx.fillStyle = g;
      ctx.beginPath();
      ctx.arc(p.x, p.y, r, 0, Math.PI * 2);
      ctx.fill();
    }

    function label(p, text, color, alpha) {
      ctx.font = '600 11px "JetBrains Mono", ui-monospace, Consolas, monospace';
      ctx.textAlign = 'center';
      ctx.fillStyle = rgba(color, alpha);
      ctx.fillText(text, p.x, p.y);
    }

    function spawn() {
      const i = Math.floor(Math.random() * towers.length);
      const to = nodesUp < 2 ? 'a' : Math.random() < 0.5 ? 'a' : 'b';
      packets.push({ from: i, to, leg: 0, t: 0, speed: 1.7 + Math.random() * 0.9, fail: Math.random() < errRatio, trail: [] });
      towers[i].ring = 1;
    }

    /** Where a packet is on its current leg: tower -> DRA -> OCS -> back to the tower. */
    function where(k) {
      const t0 = tip(towers[k.from]);
      const node = NODES[k.to];
      if (k.leg === 0) return quad(t0, [(t0[0] + DRA[0]) / 2, Math.max(t0[1], DRA[1]) + 0.32, (t0[2] + DRA[2]) / 2], DRA, k.t);
      if (k.leg === 1) return quad(DRA, [(DRA[0] + node.at[0]) / 2, DRA[1] + 0.12, (DRA[2] + node.at[2]) / 2], top(node), k.t);
      return quad(top(node), [DRA[0], DRA[1] + 0.42, DRA[2]], t0, k.t);
    }

    function drawBox(n) {
      const [x, , z] = n.at;
      const { w: s, h: hh } = BOX;
      const down = n === NODES.b && nodesUp < 2;
      const color = down || n.err > 0.05 ? C.err : C.ocs;
      const v = [];
      for (const yy of [0, hh]) for (const [dx, dz] of [[-s, -s], [s, -s], [s, s], [-s, s]]) v.push([x + dx, yy, z + dz]);
      const pc = P([x, hh * 0.5, z]);
      glow(pc, 70 * pc.f / 140 + 26, color, (down ? 0.18 : 0.22) + n.flash * 0.35);
      // faces: a faint fill on the top so the box reads as solid
      const tp = [4, 5, 6, 7].map((i) => P(v[i]));
      ctx.fillStyle = rgba(color, 0.08 + n.flash * 0.12);
      ctx.beginPath();
      tp.forEach((p, i) => (i ? ctx.lineTo(p.x, p.y) : ctx.moveTo(p.x, p.y)));
      ctx.closePath();
      ctx.fill();
      const edges = [[0, 1], [1, 2], [2, 3], [3, 0], [4, 5], [5, 6], [6, 7], [7, 4], [0, 4], [1, 5], [2, 6], [3, 7]];
      for (const [a, b] of edges) line(v[a], v[b], color, down ? 0.4 : 0.75 + n.flash * 0.25, 1.2);
      // rack units with blinking leds
      for (let u = 1; u <= 3; u++) {
        const yy = (hh * u) / 4;
        line([x - s, yy, z + s], [x + s, yy, z + s], color, 0.35);
        const led = P([x - s * 0.6, yy + hh * 0.06, z + s]);
        const on = down ? 0.15 : 0.5 + 0.5 * Math.sin(frame * 0.2 + u * 1.7 + x * 4);
        ctx.fillStyle = rgba(down ? C.err : C.cca, 0.35 + on * 0.6);
        ctx.fillRect(led.x - 1.5, led.y - 1.5, 3, 3);
      }
      const lp = P([x, hh + 0.13, z]);
      label(lp, down ? `${n.name} · fora` : n.name, color, 0.85);
    }

    function draw(dt) {
      ctx.clearRect(0, 0, w, h);
      // stars
      for (const s of stars) {
        const tw = reduced ? 0.6 : 0.45 + 0.35 * Math.sin(s[3] + frame * 0.02);
        ctx.fillStyle = `rgba(200,215,240,${(0.22 * tw * s[2]).toFixed(3)})`;
        ctx.fillRect(s[0] * w, s[1] * h, s[2], s[2]);
      }

      // floor grid, fading into the distance
      const G = 2;
      for (let i = -G; i <= G + 1e-6; i += 0.25) {
        line([i, 0, -G], [i, 0, G], C.grid, 0.16);
        line([-G, 0, i], [G, 0, i], C.grid, 0.16);
      }
      // light pool under the DRA
      const pool = P([DRA[0], 0, DRA[2]]);
      ctx.save();
      ctx.translate(pool.x, pool.y);
      ctx.scale(1, 0.42);
      glow({ x: 0, y: 0 }, 1.1 * pool.f, C.dra, 0.22);
      ctx.restore();

      // DRA -> OCS links
      for (const n of Object.values(NODES)) {
        const down = n === NODES.b && nodesUp < 2;
        line(DRA, top(n), down ? C.err : C.dra, down ? 0.12 : 0.3, 1);
      }

      // boxes and towers, far first
      const drawables = [
        ...Object.values(NODES).map((n) => ({ d: P(n.at).d, run: () => drawBox(n) })),
        ...towers.map((t) => ({ d: P(t.at).d, run: () => drawTower(t, dt) })),
      ].sort((a, b) => b.d - a.d);
      for (const it of drawables) it.run();

      drawDra();

      // packets
      for (let i = packets.length - 1; i >= 0; i--) {
        const k = packets[i];
        k.t += (dt / 1000) * k.speed;
        if (k.t >= 1) {
          if (k.leg === 1) {
            const n = NODES[k.to];
            n.flash = Math.min(1, n.flash + 0.5);
            if (k.fail) n.err = Math.min(1, n.err + 0.4);
          }
          k.leg += 1;
          k.t = 0;
          if (k.leg > 2) {
            packets.splice(i, 1);
            continue;
          }
        }
        const p = P(where(k));
        k.trail.push([p.x, p.y]);
        if (k.trail.length > 10) k.trail.shift();
        const color = k.leg === 2 ? (k.fail ? C.err : C.cca) : C.ccr;
        for (let j = 1; j < k.trail.length; j++) {
          ctx.strokeStyle = rgba(color, (j / k.trail.length) * 0.6);
          ctx.lineWidth = 1.8;
          ctx.beginPath();
          ctx.moveTo(k.trail[j - 1][0], k.trail[j - 1][1]);
          ctx.lineTo(k.trail[j][0], k.trail[j][1]);
          ctx.stroke();
        }
        glow(p, 7 * p.f / 140 + 4, color, 0.5);
        ctx.fillStyle = rgba(k.leg === 2 ? color : [215, 232, 255], 0.95);
        ctx.beginPath();
        ctx.arc(p.x, p.y, 1.6 + p.f / 260, 0, Math.PI * 2);
        ctx.fill();
      }
      for (const n of Object.values(NODES)) {
        n.flash *= 0.9;
        n.err *= 0.97;
      }
    }

    function drawTower(t, dt) {
      const [x, , z] = t.at;
      const s = 0.035;
      const tp = tip(t);
      line([x - s, 0, z - s], tp, C.tower, 0.5);
      line([x + s, 0, z + s], tp, C.tower, 0.5);
      line([x - s, 0, z + s], tp, C.tower, 0.3);
      line([x - s * 0.55, t.h * 0.45, z], [x + s * 0.55, t.h * 0.45, z], C.tower, 0.3);
      const p = P(tp);
      const blink = reduced ? 0.6 : 0.5 + 0.5 * Math.sin(frame * 0.07 + t.phase);
      glow(p, 9 + p.f / 40, C.ccr, 0.25 + blink * 0.25);
      ctx.fillStyle = rgba([220, 235, 255], 0.6 + blink * 0.4);
      ctx.beginPath();
      ctx.arc(p.x, p.y, 1.3 + p.f / 300, 0, Math.PI * 2);
      ctx.fill();
      if (t.ring > 0) {
        t.ring -= dt / 900;
        const r = (1 - t.ring) * (14 + p.f / 18);
        ctx.strokeStyle = rgba(C.ccr, t.ring * 0.6);
        ctx.lineWidth = 1.2;
        ctx.beginPath();
        ctx.ellipse(p.x, p.y, r, r * 0.45, 0, 0, Math.PI * 2);
        ctx.stroke();
      }
    }

    function drawDra() {
      const r = 0.1;
      const spin = frame * 0.02;
      const cs = Math.cos(spin);
      const sn = Math.sin(spin);
      const v = [[r, 0, 0], [-r, 0, 0], [0, r * 1.4, 0], [0, -r * 1.4, 0], [0, 0, r], [0, 0, -r]].map(([x, y, z]) => [DRA[0] + x * cs - z * sn, DRA[1] + y, DRA[2] + x * sn + z * cs]);
      const c = P(DRA);
      glow(c, 18 + c.f / 6, C.dra, 0.35);
      const edges = [[0, 2], [0, 3], [1, 2], [1, 3], [4, 2], [4, 3], [5, 2], [5, 3], [0, 4], [4, 1], [1, 5], [5, 0]];
      for (const [a, b] of edges) line(v[a], v[b], C.dra, 0.9, 1.3);
      label(P([DRA[0], DRA[1] + 0.24, DRA[2]]), 'DRA', C.dra, 0.9);
    }

    function tick(now) {
      if (!running) return;
      const dt = Math.min(48, now - last);
      last = now;
      frame += dt / 16.7;
      yaw += dt * 0.00005;
      lookX += (aimX - lookX) * 0.04;
      lookY += (aimY - lookY) * 0.04;
      if (diveAt) D = Math.max(0.9, 3.7 - ((now - diveAt) / 700) ** 2 * 2.8);
      spawnIn -= dt;
      const rate = clamp(tps * 0.75, 2.5, 12);
      if (spawnIn <= 0 && packets.length < 70) {
        spawn();
        spawnIn = (1000 / rate) * (0.6 + Math.random() * 0.8);
      }
      draw(dt);
      raf = requestAnimationFrame(tick);
    }

    const onPointer = (e) => {
      aimX = (e.clientX / window.innerWidth - 0.5) * 0.5;
      aimY = (e.clientY / window.innerHeight - 0.5) * 0.12;
    };
    const onVisibility = () => {
      if (reduced) return;
      if (document.hidden) {
        running = false;
        cancelAnimationFrame(raf);
      } else if (!running) {
        running = true;
        last = performance.now();
        raf = requestAnimationFrame(tick);
      }
    };

    resize();
    window.addEventListener('resize', resize);
    if (reduced) {
      for (let i = 0; i < 16; i++) {
        spawn();
        Object.assign(packets[i], { leg: i % 3, t: Math.random() });
      }
      draw(0);
    } else {
      window.addEventListener('pointermove', onPointer, { passive: true });
      document.addEventListener('visibilitychange', onVisibility);
      raf = requestAnimationFrame(tick);
    }

    return {
      stop() {
        running = false;
        cancelAnimationFrame(raf);
        window.removeEventListener('resize', resize);
        window.removeEventListener('pointermove', onPointer);
        document.removeEventListener('visibilitychange', onVisibility);
      },
      /** Feed the live pulse: rate from the real throughput, failures from the real SLI. */
      pulse(p) {
        if (!p || !p.kpi) return;
        tps = p.kpi.tps || 0;
        errRatio = clamp(1 - (p.kpi.success_pct ?? 100) / 100, 0, 0.7);
        nodesUp = p.health ? p.health.nodes_up : 2;
        if (reduced) draw(0);
      },
      /** The camera dives into the network (the exit after signing in). */
      dive() {
        if (!reduced) diveAt = performance.now();
      },
    };
  }

  window.scene3d = scene3d;
})();
