/**
 * visuals_v3.js — Gen 6.0 Domain 5 Native Offline Web Dashboard v3 Visuals
 * 100% Pure Vanilla JS + WebGL GLSL + HTML5 Canvas (Zero Third-Party Libraries)
 *
 * Includes:
 *   5.1 Interactive 128-bin Peak Waveform Seekbar (click-to-seek SoundCloud style)
 *   5.3 3D WebGL Audio Visualizers (60 FPS GLSL: 3D Sphere, Holographic Ribbons, Matrix Rain)
 *   5.7 Constant-Q Transform (CQT) Logarithmic Musical Spectrum Renderer
 *   5.10 Broadcast ITU-R BS.1770 LUFS Loudness Bargraphs + 2D Lissajous Stereo Goniometer
 */
(function () {
  'use strict';

  // ── 5.1 Interactive 128-bin Peak Waveform Seekbar ─────────────────────────
  class InteractiveWaveformSeekbar {
    constructor(canvasId, onSeek) {
      this.canvas = document.getElementById(canvasId);
      this.onSeek = typeof onSeek === 'function' ? onSeek : () => {};
      this.peaks = new Array(128).fill(0.18);
      this.progress = 0;
      this.duration = 0;
      this.hoverX = -1;
      if (!this.canvas) return;
      this.ctx = this.canvas.getContext('2d');
      this._bindEvents();
      this._resize();
      window.addEventListener('resize', () => this._resize());
      this.render();
    }

    _resize() {
      if (!this.canvas) return;
      const rect = this.canvas.getBoundingClientRect();
      const dpr = window.devicePixelRatio || 1;
      this.w = rect.width || 360;
      this.h = rect.height || 56;
      this.canvas.width = this.w * dpr;
      this.canvas.height = this.h * dpr;
      this.ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      this.render();
    }

    _bindEvents() {
      this.canvas.addEventListener('mousemove', (e) => {
        const rect = this.canvas.getBoundingClientRect();
        this.hoverX = Math.max(0, Math.min(1, (e.clientX - rect.left) / (rect.width || 1)));
        this.render();
      });
      this.canvas.addEventListener('mouseleave', () => {
        this.hoverX = -1;
        this.render();
      });
      this.canvas.addEventListener('click', (e) => {
        if (!this.duration || this.duration <= 0) return;
        const rect = this.canvas.getBoundingClientRect();
        const frac = Math.max(0, Math.min(1, (e.clientX - rect.left) / (rect.width || 1)));
        this.progress = frac;
        this.render();
        this.onSeek(Math.floor(frac * this.duration));
      });
    }

    setData(peaks, progress, duration) {
      if (Array.isArray(peaks) && peaks.length > 0) this.peaks = peaks;
      if (typeof progress === 'number') this.progress = Math.max(0, Math.min(1, progress));
      if (typeof duration === 'number') this.duration = duration;
      this.render();
    }

    render() {
      if (!this.ctx || !this.w) return;
      const ctx = this.ctx;
      const w = this.w;
      const h = this.h;
      const mid = h * 0.56;
      ctx.clearRect(0, 0, w, h);

      const n = this.peaks.length;
      const step = w / n;
      const barW = Math.max(1.2, step - 1);

      for (let i = 0; i < n; i++) {
        const frac = i / n;
        const amp = Math.max(0.06, Math.min(1, this.peaks[i] || 0.1));
        const topH = amp * (mid - 4);
        const botH = topH * 0.45;
        const played = frac <= this.progress;
        const hovered = this.hoverX >= 0 && frac <= this.hoverX;

        ctx.fillStyle = played
          ? '#7c5cbf'
          : hovered
            ? 'rgba(88, 166, 255, 0.7)'
            : 'rgba(139, 148, 158, 0.38)';
        ctx.fillRect(i * step, mid - topH, barW, topH);

        ctx.fillStyle = played
          ? 'rgba(124, 92, 191, 0.42)'
          : 'rgba(139, 148, 158, 0.18)';
        ctx.fillRect(i * step, mid + 1, barW, botH);
      }

      // Playhead line
      const px = this.progress * w;
      ctx.fillStyle = '#38bdf8';
      ctx.fillRect(px - 1, 0, 2, h);
    }
  }

  // ── 5.3 3D WebGL Audio Visualizers (60 FPS GLSL Shaders) ──────────────────
  const VERT_SRC = `
    attribute vec2 a_pos;
    varying vec2 v_uv;
    void main() {
      v_uv = a_pos * 0.5 + 0.5;
      gl_Position = vec4(a_pos, 0.0, 1.0);
    }
  `;

  const FRAG_SRC = `
    precision mediump float;
    varying vec2 v_uv;
    uniform float u_time;
    uniform float u_energy;
    uniform int u_mode; // 0 = 3D Sphere, 1 = Holographic Ribbons, 2 = Matrix Rain

    float hash(vec2 p) {
      return fract(sin(dot(p, vec2(127.1, 311.7))) * 43758.5453123);
    }

    void main() {
      vec2 uv = v_uv * 2.0 - 1.0;
      uv.x *= 1.8;
      vec3 col = vec3(0.04, 0.06, 0.10);

      if (u_mode == 0) {
        // Mode 0: 3D Audio-Reactive Raymarched Sphere
        float r = 0.52 + 0.14 * u_energy + 0.05 * sin(uv.y * 8.0 + u_time * 3.0);
        float d = length(uv);
        if (d < r) {
          float z = sqrt(max(0.0, r * r - d * d));
          vec3 n = normalize(vec3(uv, z));
          float lat = sin(n.y * 14.0 + u_time * 2.2) * cos(n.x * 14.0 - u_time * 1.7);
          float fresnel = pow(1.0 - max(0.0, n.z), 2.5);
          col = mix(vec3(0.28, 0.22, 0.72), vec3(0.0, 0.82, 0.96), fresnel + 0.35 * lat);
          col *= (0.75 + 0.65 * u_energy);
        } else {
          float glow = exp(-5.0 * (d - r));
          col += vec3(0.45, 0.32, 0.88) * glow * (0.5 + u_energy);
        }
      } else if (u_mode == 1) {
        // Mode 1: Holographic Ribbons
        for (int i = 0; i < 4; i++) {
          float fi = float(i);
          float wave = sin(uv.x * (2.5 + fi * 0.9) + u_time * (1.4 + fi * 0.35)) * (0.28 + 0.22 * u_energy);
          float dist = abs(uv.y - wave * cos(fi + u_time * 0.5));
          float band = 0.025 / (dist + 0.015);
          vec3 tint = vec3(0.35 + 0.18 * fi, 0.52 - 0.06 * fi, 0.95);
          col += tint * band * 0.28;
        }
      } else {
        // Mode 2: Matrix Digital Rain
        vec2 grid = vec2(floor(v_uv.x * 48.0), v_uv.y);
        float speed = 0.4 + hash(vec2(grid.x, 1.0)) * 0.9 + u_energy * 0.7;
        float drop = fract(grid.y + u_time * speed + hash(vec2(grid.x, 2.0)));
        float trail = smoothstep(0.0, 0.35, drop) * (1.0 - smoothstep(0.35, 0.42, drop));
        float cell = step(0.25, fract(v_uv.x * 48.0)) * step(0.15, fract(v_uv.y * 24.0));
        col += vec3(0.10, 0.92, 0.48) * trail * cell * (0.7 + 0.8 * u_energy);
      }
      gl_FragColor = vec4(col, 1.0);
    }
  `;

  class WebGLAudioVisualizer {
    constructor(canvasId) {
      this.canvas = document.getElementById(canvasId);
      this.mode = 0; // 0=sphere, 1=ribbons, 2=matrix
      this.energy = 0.2;
      this.targetEnergy = 0.2;
      this.time = 0;
      this.gl = null;
      this.program = null;
      if (!this.canvas) return;
      this._initGL();
      this._loop();
    }

    setMode(modeName) {
      const map = { sphere: 0, ribbons: 1, matrix: 2 };
      this.mode = map[modeName] !== undefined ? map[modeName] : 0;
    }

    setEnergy(val) {
      this.targetEnergy = Math.max(0.05, Math.min(1.5, Number(val) || 0.1));
    }

    _initGL() {
      const gl = this.canvas.getContext('webgl') || this.canvas.getContext('experimental-webgl');
      if (!gl) {
        this.ctx2d = this.canvas.getContext('2d');
        return;
      }
      this.gl = gl;
      const compile = (type, src) => {
        const s = gl.createShader(type);
        gl.shaderSource(s, src);
        gl.compileShader(s);
        return s;
      };
      const prog = gl.createProgram();
      gl.attachShader(prog, compile(gl.VERTEX_SHADER, VERT_SRC));
      gl.attachShader(prog, compile(gl.FRAGMENT_SHADER, FRAG_SRC));
      gl.linkProgram(prog);
      gl.useProgram(prog);
      this.program = prog;

      const buf = gl.createBuffer();
      gl.bindBuffer(gl.ARRAY_BUFFER, buf);
      gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 1, -1, -1, 1, 1, 1]), gl.STATIC_DRAW);
      const loc = gl.getAttribLocation(prog, 'a_pos');
      gl.enableVertexAttribArray(loc);
      gl.vertexAttribPointer(loc, 2, gl.FLOAT, false, 0, 0);

      this.uTime = gl.getUniformLocation(prog, 'u_time');
      this.uEnergy = gl.getUniformLocation(prog, 'u_energy');
      this.uMode = gl.getUniformLocation(prog, 'u_mode');
    }

    _loop() {
      this._rafId = null;
      const tick = () => {
        if (document.hidden) {
          this._rafId = null;
          return;
        }
        this.time += 0.016;
        this.energy += (this.targetEnergy - this.energy) * 0.12;
        if (this.gl && this.program) {
          const gl = this.gl;
          gl.viewport(0, 0, this.canvas.width, this.canvas.height);
          gl.uniform1f(this.uTime, this.time);
          gl.uniform1f(this.uEnergy, this.energy);
          gl.uniform1i(this.uMode, this.mode);
          gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
        } else if (this.ctx2d) {
          const ctx = this.ctx2d;
          const w = this.canvas.width;
          const h = this.canvas.height;
          ctx.fillStyle = '#0a0f1a';
          ctx.fillRect(0, 0, w, h);
          ctx.strokeStyle = this.mode === 2 ? '#3fb950' : '#7c5cbf';
          ctx.beginPath();
          ctx.arc(w / 2, h / 2, 24 + this.energy * 36, 0, Math.PI * 2);
          ctx.stroke();
        }
        this._rafId = requestAnimationFrame(tick);
      };
      document.addEventListener('visibilitychange', () => {
        if (!document.hidden && !this._rafId) {
          this._rafId = requestAnimationFrame(tick);
        }
      });
      this._rafId = requestAnimationFrame(tick);
    }
  }

  // ── 5.7 Constant-Q Transform (CQT) Logarithmic Musical Spectrum ───────────
  class CQTSpectrumRenderer {
    constructor(canvasId) {
      this.canvas = document.getElementById(canvasId);
      this.bins = new Array(36).fill(0.05);
      this.labels = ['C2', 'C3', 'C4', 'B4'];
      if (!this.canvas) return;
      this.ctx = this.canvas.getContext('2d');
      this.render();
    }

    update(bins, labels) {
      if (Array.isArray(bins) && bins.length > 0) this.bins = bins;
      if (Array.isArray(labels) && labels.length > 0) this.labels = labels;
      this.render();
    }

    render() {
      if (!this.ctx) return;
      const ctx = this.ctx;
      const w = this.canvas.width;
      const h = this.canvas.height;
      ctx.clearRect(0, 0, w, h);

      const n = this.bins.length;
      const padBottom = 16;
      const plotH = h - padBottom;
      const step = w / n;
      const grad = ctx.createLinearGradient(0, plotH, 0, 0);
      grad.addColorStop(0, '#5865f2');
      grad.addColorStop(0.6, '#7c5cbf');
      grad.addColorStop(1, '#38bdf8');

      for (let i = 0; i < n; i++) {
        const val = Math.max(0.03, Math.min(1, this.bins[i] || 0));
        const bh = val * (plotH - 4);
        ctx.fillStyle = grad;
        ctx.fillRect(i * step + 1, plotH - bh, Math.max(2, step - 2), bh);

        if (i % 12 === 0 && this.labels[i]) {
          ctx.fillStyle = '#8b949e';
          ctx.font = '10px monospace';
          ctx.fillText(this.labels[i], i * step + 2, h - 3);
        }
      }
    }
  }

  // ── 5.10 Broadcast LUFS Bargraphs & 2D Lissajous Stereo Goniometer ────────
  class BroadcastTelemetryRenderer {
    constructor(lufsCanvasId, gonioCanvasId) {
      this.lufsCanvas = document.getElementById(lufsCanvasId);
      this.gonioCanvas = document.getElementById(gonioCanvasId);
      this.lufs = { momentary: -70, short_term: -70, integrated: -70, lissajous: [] };
      this.render();
    }

    update(lufsPayload) {
      if (lufsPayload && typeof lufsPayload === 'object') {
        this.lufs = lufsPayload;
      }
      this.render();
    }

    render() {
      this._renderLUFS();
      this._renderGoniometer();
    }

    _renderLUFS() {
      if (!this.lufsCanvas) return;
      const ctx = this.lufsCanvas.getContext('2d');
      const w = this.lufsCanvas.width;
      const h = this.lufsCanvas.height;
      ctx.clearRect(0, 0, w, h);

      const meters = [
        { label: 'M (400ms)', val: Number(this.lufs.momentary ?? -70), color: '#38bdf8' },
        { label: 'S (3.0s)', val: Number(this.lufs.short_term ?? -70), color: '#7c5cbf' },
        { label: 'I (Integ)', val: Number(this.lufs.integrated ?? -70), color: '#3fb950' },
      ];
      const rowH = h / meters.length;
      meters.forEach((m, idx) => {
        const y = idx * rowH + 6;
        const frac = Math.max(0, Math.min(1, (m.val + 70) / 70));
        ctx.fillStyle = '#8b949e';
        ctx.font = '11px monospace';
        ctx.fillText(m.label, 4, y + 11);

        const barX = 76;
        const barW = Math.max(40, w - 134);
        ctx.fillStyle = 'rgba(48, 54, 61, 0.7)';
        ctx.fillRect(barX, y + 2, barW, 12);

        ctx.fillStyle = m.val > -9 ? '#f85149' : m.color;
        ctx.fillRect(barX, y + 2, barW * frac, 12);

        ctx.fillStyle = '#e6edf3';
        ctx.fillText(`${m.val.toFixed(1)}`, barX + barW + 6, y + 12);
      });
    }

    _renderGoniometer() {
      if (!this.gonioCanvas) return;
      const ctx = this.gonioCanvas.getContext('2d');
      const w = this.gonioCanvas.width;
      const h = this.gonioCanvas.height;
      const cx = w / 2;
      const cy = h / 2;
      const rad = Math.min(cx, cy) - 8;

      ctx.fillStyle = 'rgba(13, 17, 23, 0.45)';
      ctx.fillRect(0, 0, w, h);

      // Graticule circle + M/S crosshairs
      ctx.strokeStyle = 'rgba(139, 148, 158, 0.25)';
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.arc(cx, cy, rad, 0, Math.PI * 2);
      ctx.moveTo(cx, cy - rad);
      ctx.lineTo(cx, cy + rad);
      ctx.moveTo(cx - rad, cy);
      ctx.lineTo(cx + rad, cy);
      ctx.stroke();

      // Plot Lissajous points: X = (L-R)/sqrt(2), Y = (L+R)/sqrt(2)
      const pts = Array.isArray(this.lufs.lissajous) ? this.lufs.lissajous : [];
      if (pts.length > 0) {
        ctx.strokeStyle = '#38bdf8';
        ctx.lineWidth = 1.5;
        ctx.beginPath();
        pts.forEach((pt, idx) => {
          const px = cx + (pt[0] || 0) * rad;
          const py = cy - (pt[1] || 0) * rad;
          if (idx === 0) ctx.moveTo(px, py);
          else ctx.lineTo(px, py);
        });
        ctx.stroke();
      }
    }
  }

  window.InteractiveWaveformSeekbar = InteractiveWaveformSeekbar;
  window.WebGLAudioVisualizer = WebGLAudioVisualizer;
  window.CQTSpectrumRenderer = CQTSpectrumRenderer;
  window.BroadcastTelemetryRenderer = BroadcastTelemetryRenderer;
})();
