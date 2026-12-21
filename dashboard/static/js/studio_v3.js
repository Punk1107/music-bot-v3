/**
 * studio_v3.js — Gen 6.0 Domain 5 Studio & Accessibility Controller
 * 100% Offline Pure Vanilla JS + Web Audio API (Zero Third-Party Libraries)
 *
 * Includes:
 *   5.2 PWA Offline-First Service Worker registration & Install button
 *   5.4 Unified Multi-Guild Tab Manager (single-socket /ws/dashboard switcher)
 *   5.5 Virtual Dual-Deck DJ Mixer (Equal-Power Sine/Cosine Crossfader Law)
 *   5.6 Offline Visual Embed Theme Designer (WYSIWYG persisted to MySQL)
 *   5.8 Cubic Hermite / Catmull-Rom Spline Automation Curve Editor
 *   5.9 Instant Fuzzy Command Palette (Ctrl+K / Cmd+K) & WCAG AA High-Contrast + ARIA
 */
(function () {
  'use strict';

  function announceARIA(msg) {
    const el = document.getElementById('aria-live-region');
    if (el) {
      el.textContent = '';
      setTimeout(() => { el.textContent = msg; }, 20);
    }
  }

  function authHeaders() {
    const h = { 'Content-Type': 'application/json' };
    const secret = window.DASHBOARD_CONFIG && window.DASHBOARD_CONFIG.apiSecret;
    if (secret) h['Authorization'] = 'Bearer ' + secret;
    return h;
  }

  // ── 5.2 PWA Service Worker Registration & Install Prompt ──────────────────
  let deferredInstallPrompt = null;
  function initPWA() {
    if ('serviceWorker' in navigator) {
      navigator.serviceWorker.register('/sw.js').catch(() => {});
    }
    const installBtn = document.getElementById('btn-pwa-install');
    window.addEventListener('beforeinstallprompt', (e) => {
      e.preventDefault();
      deferredInstallPrompt = e;
      if (installBtn) installBtn.style.display = 'inline-flex';
    });
    if (installBtn) {
      installBtn.addEventListener('click', async () => {
        if (!deferredInstallPrompt) return;
        deferredInstallPrompt.prompt();
        await deferredInstallPrompt.userChoice;
        deferredInstallPrompt = null;
        installBtn.style.display = 'none';
      });
    }
  }

  // ── 5.5 Virtual Dual-Deck DJ Mixer (Equal-Power Sine/Cosine Law) ──────────
  // g_A(x) = cos(π·x / 2), g_B(x) = sin(π·x / 2), g_A² + g_B² = 1
  class VirtualDualDeckMixer {
    constructor() {
      this.ctx = null;
      this.gainA = null;
      this.gainB = null;
      this.oscA = null;
      this.oscB = null;
      this.activeA = false;
      this.activeB = false;
      this.crossfade = 0.5;
      this._bindUI();
    }

    static equalPowerGains(x) {
      const xc = Math.max(0, Math.min(1, Number(x) || 0));
      const ang = (Math.PI * xc) / 2;
      return { gA: Math.cos(ang), gB: Math.sin(ang) };
    }

    _ensureAudio() {
      if (this.ctx) return;
      const AC = window.AudioContext || window.webkitAudioContext;
      if (!AC) return;
      this.ctx = new AC();
      this.gainA = this.ctx.createGain();
      this.gainB = this.ctx.createGain();
      this.gainA.connect(this.ctx.destination);
      this.gainB.connect(this.ctx.destination);
      this._applyCrossfade(this.crossfade);
    }

    _applyCrossfade(x) {
      this.crossfade = Math.max(0, Math.min(1, Number(x)));
      const { gA, gB } = VirtualDualDeckMixer.equalPowerGains(this.crossfade);
      if (this.gainA) this.gainA.gain.value = gA * 0.15;
      if (this.gainB) this.gainB.gain.value = gB * 0.15;
      const readout = document.getElementById('dj-xfade-readout');
      if (readout) {
        readout.textContent = `A: ${(gA * 100).toFixed(0)}% | B: ${(gB * 100).toFixed(0)}% (gA²+gB²=${(gA * gA + gB * gB).toFixed(2)})`;
      }
    }

    _toggleDeck(deck) {
      this._ensureAudio();
      if (!this.ctx) return;
      if (this.ctx.state === 'suspended') this.ctx.resume();
      if (deck === 'A') {
        if (this.activeA && this.oscA) {
          this.oscA.stop();
          this.oscA = null;
          this.activeA = false;
        } else {
          this.oscA = this.ctx.createOscillator();
          this.oscA.type = 'triangle';
          this.oscA.frequency.value = 220;
          this.oscA.connect(this.gainA);
          this.oscA.start();
          this.activeA = true;
        }
      } else {
        if (this.activeB && this.oscB) {
          this.oscB.stop();
          this.oscB = null;
          this.activeB = false;
        } else {
          this.oscB = this.ctx.createOscillator();
          this.oscB.type = 'sine';
          this.oscB.frequency.value = 329.63;
          this.oscB.connect(this.gainB);
          this.oscB.start();
          this.activeB = true;
        }
      }
    }

    _bindUI() {
      const slider = document.getElementById('dj-crossfader');
      if (slider) {
        slider.addEventListener('input', () => this._applyCrossfade(parseFloat(slider.value) / 100));
        this._applyCrossfade(0.5);
      }
      const btnA = document.getElementById('btn-deck-a');
      const btnB = document.getElementById('btn-deck-b');
      if (btnA) btnA.addEventListener('click', () => { this._toggleDeck('A'); btnA.classList.toggle('active', this.activeA); });
      if (btnB) btnB.addEventListener('click', () => { this._toggleDeck('B'); btnB.classList.toggle('active', this.activeB); });
    }
  }

  // ── 5.8 Cubic Hermite / Catmull-Rom Spline Automation Editor ──────────────
  class SplineAutomationEditor {
    constructor(canvasId) {
      this.canvas = document.getElementById(canvasId);
      this.lane = 'volume';
      this.curves = {
        volume: [[0, 0.5], [0.33, 0.7], [0.66, 0.45], [1, 0.5]],
        pan: [[0, 0.5], [0.5, 0.5], [1, 0.5]],
        filter: [[0, 1.0], [0.5, 0.8], [1, 1.0]],
      };
      this.dragIdx = -1;
      if (!this.canvas) return;
      this.ctx = this.canvas.getContext('2d');
      this._bindEvents();
      this.render();
    }

    static catmullRom1D(p0, p1, p2, p3, u) {
      const u2 = u * u, u3 = u2 * u;
      return 0.5 * (
        (2 * p1) +
        (-p0 + p2) * u +
        (2 * p0 - 5 * p1 + 4 * p2 - p3) * u2 +
        (-p0 + 3 * p1 - 3 * p2 + p3) * u3
      );
    }

    _bindEvents() {
      const getXY = (e) => {
        const r = this.canvas.getBoundingClientRect();
        return [
          Math.max(0, Math.min(1, (e.clientX - r.left) / (r.width || 1))),
          Math.max(0, Math.min(1, 1 - (e.clientY - r.top) / (r.height || 1))),
        ];
      };
      this.canvas.addEventListener('mousedown', (e) => {
        const [mx, my] = getXY(e);
        const pts = this.curves[this.lane];
        this.dragIdx = pts.findIndex((p) => Math.hypot(p[0] - mx, p[1] - my) < 0.08);
        if (this.dragIdx === -1 && pts.length < 10) {
          pts.push([mx, my]);
          pts.sort((a, b) => a[0] - b[0]);
          this.dragIdx = pts.findIndex((p) => p[0] === mx && p[1] === my);
          this.render();
        }
      });
      this.canvas.addEventListener('mousemove', (e) => {
        if (this.dragIdx < 0) return;
        const [mx, my] = getXY(e);
        const pts = this.curves[this.lane];
        if (this.dragIdx === 0) pts[0][1] = my;
        else if (this.dragIdx === pts.length - 1) pts[pts.length - 1][1] = my;
        else {
          pts[this.dragIdx][0] = Math.max(pts[this.dragIdx - 1][0] + 0.02, Math.min(pts[this.dragIdx + 1][0] - 0.02, mx));
          pts[this.dragIdx][1] = my;
        }
        this.render();
      });
      window.addEventListener('mouseup', () => { this.dragIdx = -1; });

      const laneSel = document.getElementById('automation-lane-select');
      if (laneSel) {
        laneSel.addEventListener('change', () => {
          this.lane = laneSel.value;
          this.render();
        });
      }
      const saveBtn = document.getElementById('btn-save-automation');
      if (saveBtn) {
        saveBtn.addEventListener('click', () => this.save());
      }
    }

    async save() {
      const gid = document.getElementById('guild-select')?.value;
      if (!gid) return;
      const enabled = !!document.getElementById('automation-enabled')?.checked;
      await fetch(`/api/v1/guild/${gid}/automation`, {
        method: 'POST',
        headers: authHeaders(),
        body: JSON.stringify({ enabled, ...this.curves }),
      }).catch(() => {});
      announceARIA('Saved spline automation curves');
    }

    render() {
      if (!this.ctx) return;
      const ctx = this.ctx;
      const w = this.canvas.width;
      const h = this.canvas.height;
      ctx.clearRect(0, 0, w, h);

      // Grid lines
      ctx.strokeStyle = 'rgba(139, 148, 158, 0.18)';
      ctx.beginPath();
      for (let g = 1; g < 4; g++) {
        ctx.moveTo(0, (h * g) / 4);
        ctx.lineTo(w, (h * g) / 4);
      }
      ctx.stroke();

      const pts = this.curves[this.lane];
      if (!pts || pts.length < 2) return;

      ctx.strokeStyle = '#38bdf8';
      ctx.lineWidth = 2;
      ctx.beginPath();
      for (let s = 0; s < pts.length - 1; s++) {
        const y0 = pts[Math.max(0, s - 1)][1];
        const y1 = pts[s][1];
        const y2 = pts[s + 1][1];
        const y3 = pts[Math.min(pts.length - 1, s + 2)][1];
        for (let k = 0; k <= 16; k++) {
          const u = k / 16;
          const x = pts[s][0] + (pts[s + 1][0] - pts[s][0]) * u;
          const y = Math.max(0, Math.min(1, SplineAutomationEditor.catmullRom1D(y0, y1, y2, y3, u)));
          const px = x * w;
          const py = (1 - y) * h;
          if (s === 0 && k === 0) ctx.moveTo(px, py);
          else ctx.lineTo(px, py);
        }
      }
      ctx.stroke();

      // Control knots
      pts.forEach((p) => {
        ctx.fillStyle = '#7c5cbf';
        ctx.beginPath();
        ctx.arc(p[0] * w, (1 - p[1]) * h, 5, 0, Math.PI * 2);
        ctx.fill();
        ctx.strokeStyle = '#ffffff';
        ctx.lineWidth = 1.5;
        ctx.stroke();
      });
    }
  }

  // ── 5.6 Offline Visual Embed Theme Designer (WYSIWYG -> MySQL) ────────────
  function initEmbedThemeDesigner() {
    const colorIn = document.getElementById('theme-accent-color');
    const layoutIn = document.getElementById('theme-layout-select');
    const footerIn = document.getElementById('theme-footer-input');
    const wfCheck = document.getElementById('theme-show-waveform');
    const preview = document.getElementById('embed-wysiwyg-preview');
    const saveBtn = document.getElementById('btn-save-embed-theme');
    if (!preview) return;

    const updatePreview = () => {
      const hex = colorIn?.value || '#7c5cbf';
      const layout = layoutIn?.value || 'classic';
      const footer = footerIn?.value || 'Music Bot V3 · Now Playing';
      const showWf = wfCheck ? wfCheck.checked : true;
      preview.style.borderLeftColor = hex;
      const fEl = document.getElementById('wysiwyg-footer');
      const mEl = document.getElementById('wysiwyg-meta');
      const wEl = document.getElementById('wysiwyg-wf');
      if (fEl) fEl.textContent = footer;
      if (mEl) mEl.textContent = `Layout: ${layout.toUpperCase()} · Accent: ${hex}`;
      if (wEl) wEl.style.display = showWf ? 'block' : 'none';
    };

    [colorIn, layoutIn, footerIn, wfCheck].forEach((el) => {
      if (el) el.addEventListener('input', updatePreview);
      if (el) el.addEventListener('change', updatePreview);
    });
    updatePreview();

    if (saveBtn) {
      saveBtn.addEventListener('click', async () => {
        const gid = document.getElementById('guild-select')?.value;
        if (!gid) return;
        await fetch(`/api/v1/guild/${gid}/theme`, {
          method: 'POST',
          headers: authHeaders(),
          body: JSON.stringify({
            layout: layoutIn?.value || 'classic',
            accent_hex: colorIn?.value || '#7c5cbf',
            footer_text: footerIn?.value || 'Music Bot V3 · Now Playing',
            show_waveform: wfCheck ? wfCheck.checked : true,
            show_thumbnail: true,
          }),
        }).catch(() => {});
        announceARIA('Saved Discord embed theme to server config');
      });
    }
  }

  // ── 5.9 Instant Fuzzy Command Palette (Ctrl+K / Cmd+K) & Accessibility ────
  function initCommandPaletteAndA11y() {
    const modal = document.getElementById('cmd-palette-modal');
    const input = document.getElementById('cmd-palette-input');
    const list = document.getElementById('cmd-palette-results');
    const hcBtn = document.getElementById('btn-high-contrast');

    if (hcBtn) {
      hcBtn.addEventListener('click', () => {
        const on = document.body.classList.toggle('high-contrast');
        hcBtn.setAttribute('aria-pressed', String(on));
        announceARIA(on ? 'WCAG AA High-Contrast mode enabled' : 'High-Contrast mode disabled');
      });
    }

    if (!modal || !input || !list) return;

    const getCommands = () => {
      const cmds = [
        { label: 'Toggle Play / Pause', run: () => document.getElementById('btn-play-pause')?.click() },
        { label: 'Skip Current Track', run: () => document.getElementById('btn-skip')?.click() },
        { label: 'Shuffle Queue', run: () => document.getElementById('btn-shuffle')?.click() },
        { label: 'Visualizer: 3D Sphere', run: () => window.__webglVis?.setMode('sphere') },
        { label: 'Visualizer: Holographic Ribbons', run: () => window.__webglVis?.setMode('ribbons') },
        { label: 'Visualizer: Matrix Rain', run: () => window.__webglVis?.setMode('matrix') },
        { label: 'Toggle WCAG AA High-Contrast Mode', run: () => hcBtn?.click() },
        { label: 'Focus Track Search Bar', run: () => document.getElementById('search-input')?.focus() },
      ];
      // Add live guilds from selector
      const sel = document.getElementById('guild-select');
      if (sel) {
        Array.from(sel.options).forEach((opt) => {
          if (opt.value) {
            cmds.push({
              label: `Switch Guild: ${opt.textContent}`,
              run: () => {
                sel.value = opt.value;
                sel.dispatchEvent(new Event('change'));
              },
            });
          }
        });
      }
      return cmds;
    };

    const fuzzyMatch = (q, text) => {
      if (!q) return true;
      const lq = q.toLowerCase();
      const lt = text.toLowerCase();
      let qi = 0;
      for (let i = 0; i < lt.length && qi < lq.length; i++) {
        if (lt[i] === lq[qi]) qi++;
      }
      return qi === lq.length;
    };

    const renderList = (query) => {
      const matches = getCommands().filter((c) => fuzzyMatch(query, c.label));
      list.innerHTML = '';
      matches.slice(0, 12).forEach((c) => {
        const li = document.createElement('li');
        li.className = 'cmd-palette-item';
        li.tabIndex = 0;
        li.setAttribute('role', 'option');
        li.textContent = c.label;
        li.addEventListener('click', () => {
          c.run();
          closePalette();
          announceARIA(`Executed ${c.label}`);
        });
        list.appendChild(li);
      });
    };

    const openPalette = () => {
      modal.style.display = 'flex';
      input.value = '';
      renderList('');
      input.focus();
      announceARIA('Command palette opened');
    };
    const closePalette = () => {
      modal.style.display = 'none';
    };

    document.addEventListener('keydown', (e) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault();
        if (modal.style.display === 'flex') closePalette();
        else openPalette();
      } else if (e.key === 'Escape' && modal.style.display === 'flex') {
        closePalette();
      }
    });
    input.addEventListener('input', () => renderList(input.value));
    modal.addEventListener('click', (e) => { if (e.target === modal) closePalette(); });
    document.getElementById('btn-cmd-palette')?.addEventListener('click', openPalette);
  }

  // ── 5.4 Unified Multi-Guild Tab Bar Sync & Live Telemetry Polling ─────────
  function initStudioV3() {
    initPWA();
    initEmbedThemeDesigner();
    initCommandPaletteAndA11y();
    window.__djMixer = new VirtualDualDeckMixer();
    window.__splineEditor = new SplineAutomationEditor('automation-spline-canvas');

    const wfSeek = new window.InteractiveWaveformSeekbar('waveform-seekbar-canvas', async (sec) => {
      const gid = document.getElementById('guild-select')?.value;
      if (!gid) return;
      await fetch(`/api/v1/guild/${gid}/seek`, {
        method: 'POST',
        headers: authHeaders(),
        body: JSON.stringify({ position: sec }),
      }).catch(() => {});
    });
    const webglVis = new window.WebGLAudioVisualizer('webgl-visualizer-canvas');
    const cqtVis = new window.CQTSpectrumRenderer('cqt-spectrum-canvas');
    const bcastVis = new window.BroadcastTelemetryRenderer('lufs-meter-canvas', 'lissajous-canvas');
    window.__webglVis = webglVis;

    document.querySelectorAll('.btn-webgl-mode').forEach((btn) => {
      btn.addEventListener('click', () => {
        document.querySelectorAll('.btn-webgl-mode').forEach((b) => b.classList.remove('active'));
        btn.classList.add('active');
        webglVis.setMode(btn.dataset.mode || 'sphere');
      });
    });

    // Multi-guild tab bar mirror of #guild-select for zero-reload switching
    const renderGuildTabs = () => {
      const bar = document.getElementById('multi-guild-tabs');
      const sel = document.getElementById('guild-select');
      if (!bar || !sel) return;
      bar.innerHTML = '';
      Array.from(sel.options).forEach((opt) => {
        if (!opt.value) return;
        const btn = document.createElement('button');
        btn.className = 'guild-tab-btn' + (opt.selected ? ' active' : '');
        btn.setAttribute('role', 'tab');
        btn.setAttribute('aria-selected', String(opt.selected));
        btn.textContent = opt.textContent;
        btn.addEventListener('click', () => {
          sel.value = opt.value;
          sel.dispatchEvent(new Event('change'));
          renderGuildTabs();
          announceARIA(`Switched to server ${opt.textContent}`);
        });
        bar.appendChild(btn);
      });
    };

    const sel = document.getElementById('guild-select');
    if (sel) {
      new MutationObserver(renderGuildTabs).observe(sel, { childList: true });
      sel.addEventListener('change', renderGuildTabs);
      renderGuildTabs();
    }

    // Feed live telemetry from WebSocket guild_state pushes (zero redundant HTTP polling while WS connected)
    let lastWsTelTs = 0;
    let lastTrackKey = '';
    const applyTelemetry = (tel, np) => {
      if (!tel) return;
      cqtVis.update(tel.cqt, tel.cqt_labels);
      bcastVis.update(tel.lufs);
      const m = Number(tel.lufs?.momentary ?? -70);
      webglVis.setEnergy(Math.max(0.1, (m + 60) / 50));
      if (tel.waveform_peaks && np) {
        const dur = Number(np.duration || 0);
        const prog = dur > 0 ? Math.min(1, Number(np.elapsed || 0) / dur) : 0;
        wfSeek.setData(tel.waveform_peaks, prog, dur);
      }
    };
    window.__onDashboardTelemetry = (tel, np) => {
      lastWsTelTs = Date.now();
      applyTelemetry(tel, np);
    };

    // Fallback HTTP telemetry poll ONLY when tab is visible AND WebSocket hasn't pushed in >4s
    setInterval(async () => {
      if (document.hidden) return;
      const gid = document.getElementById('guild-select')?.value;
      if (!gid) return;
      const wsFresh = (Date.now() - lastWsTelTs) < 4000;
      try {
        if (!wsFresh) {
          const res = await fetch(`/api/v1/guild/${gid}/telemetry`, { headers: authHeaders() });
          if (res.ok) {
            const tel = await res.json();
            applyTelemetry(tel, null);
          }
        }
        const title = document.getElementById('track-title')?.textContent || '';
        const key = `${gid}|${title}`;
        if (key !== lastTrackKey) {
          lastTrackKey = key;
          const wfRes = await fetch(`/api/v1/guild/${gid}/waveform`, { headers: authHeaders() });
          if (wfRes.ok) {
            const wf = await wfRes.json();
            wfSeek.setData(wf.peaks, wf.progress, wf.duration);
          }
        }
      } catch (_) {}
    }, 3000);
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', initStudioV3);
  } else {
    initStudioV3();
  }
  window.VirtualDualDeckMixer = VirtualDualDeckMixer;
  window.SplineAutomationEditor = SplineAutomationEditor;
})();
