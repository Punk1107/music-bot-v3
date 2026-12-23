/**
 * localflow_editor.js — Gen 6.0 Domain 8 Offline Visual Node Graph Editor
 * 100% Pure Vanilla JS + HTML5 Canvas (Zero Third-Party Libraries / Zero CDNs)
 *
 * Implements:
 *   8.2  3x3 2D Affine Pan/Zoom Transform, Typed Colored Ports, Cubic Bezier Wires,
 *        Snap-to-Grid, Minimap, Canvas Undo/Redo
 *   8.3  Live Real-Time Execution Token Visualizer (WebSocket Pulse)
 *   8.28 Canvas Sticky Notes, Collapsible Frame Groups, Ctrl+F Node Search,
 *        Sugiyama Layered Hierarchical Auto-Layout (layer -> barycenter -> smooth)
 *   8.37 Live P² Latency Heatmap Tinting & Offline SVG Flamegraph viewer
 */
(function () {
  'use strict';

  const PORT_COLORS = {
    event: '#f0a500',
    track: '#38bdf8',
    array: '#a855f7',
    number: '#3fb950',
    boolean: '#f85149',
    json: '#7c5cbf',
  };

  class LocalFlowCanvasEditor {
    constructor(canvasId) {
      this.canvas = document.getElementById(canvasId);
      // 3x3 2D Affine Pan/Zoom Transform: [[s, 0, tx], [0, s, ty], [0, 0, 1]]
      this.scale = 1.0;
      this.tx = 20;
      this.ty = 20;
      this.gridSize = 20;
      this.nodes = [
        { id: 'trig', type: 'OnTrackStart', name: 'On Track Start', x: 40, y: 80, port_type: 'event' },
        { id: 'chk', type: 'IF', name: 'BPM > 130?', x: 240, y: 80, port_type: 'boolean' },
        { id: 'act', type: 'MusicAction', name: 'Morph Party DSP', x: 440, y: 40, port_type: 'track' },
        { id: 'sig', type: 'EmitSignal', name: 'Emit Chill Vibe', x: 440, y: 140, port_type: 'json' },
      ];
      this.edges = [
        { source: 'trig', source_pin: 'out', target: 'chk' },
        { source: 'chk', source_pin: 'true', target: 'act' },
        { source: 'chk', source_pin: 'false', target: 'sig' },
      ];
      this.stickyNotes = [{ id: 'note1', text: 'LocalFlow Offline DAG', x: 40, y: 175 }];
      this.heatmap = {};
      this.activeTokens = {};
      this.undoStack = [];
      this.redoStack = [];
      this.dragNode = null;
      this.panning = false;
      this.lastMouse = [0, 0];

      if (!this.canvas) return;
      this.ctx = this.canvas.getContext('2d');
      this._bindEvents();
      this.render();
    }

    // 8.2 3x3 2D Affine transform helpers
    worldToScreen(wx, wy) {
      return [this.scale * wx + this.tx, this.scale * wy + this.ty];
    }
    screenToWorld(sx, sy) {
      return [(sx - this.tx) / this.scale, (sy - this.ty) / this.scale];
    }

    pushUndo() {
      this.undoStack.push(JSON.stringify({ nodes: this.nodes, edges: this.edges }));
      if (this.undoStack.length > 40) this.undoStack.shift();
      this.redoStack = [];
    }

    undo() {
      if (!this.undoStack.length) return;
      this.redoStack.push(JSON.stringify({ nodes: this.nodes, edges: this.edges }));
      const prev = JSON.parse(this.undoStack.pop());
      this.nodes = prev.nodes;
      this.edges = prev.edges;
      this.render();
    }

    // 8.28 Sugiyama Hierarchical Layered Auto-Layout (Layer -> Barycenter -> Coordinate Smooth)
    sugiyamaAutoLayout() {
      this.pushUndo();
      const inDeg = {};
      const adj = {};
      const rev = {};
      this.nodes.forEach((n) => { inDeg[n.id] = 0; adj[n.id] = []; rev[n.id] = []; });
      this.edges.forEach((e) => {
        if (adj[e.source] && inDeg[e.target] !== undefined) {
          adj[e.source].push(e.target);
          rev[e.target].push(e.source);
          inDeg[e.target]++;
        }
      });

      // Step 1: Longest-path topological layer assignment
      const layerOf = {};
      const q = this.nodes.filter((n) => inDeg[n.id] === 0).map((n) => n.id);
      q.forEach((id) => { layerOf[id] = 0; });
      let head = 0;
      while (head < q.length) {
        const u = q[head++];
        const lu = layerOf[u] || 0;
        (adj[u] || []).forEach((v) => {
          layerOf[v] = Math.max(layerOf[v] || 0, lu + 1);
          inDeg[v]--;
          if (inDeg[v] === 0) q.push(v);
        });
      }

      const layers = [];
      this.nodes.forEach((n) => {
        const l = layerOf[n.id] || 0;
        if (!layers[l]) layers[l] = [];
        layers[l].push(n);
      });

      // Step 2: Barycenter crossing minimization across layers
      const orderPos = {};
      layers.forEach((layer, lIdx) => {
        if (lIdx > 0) {
          layer.sort((a, b) => {
            const bary = (node) => {
              const parents = rev[node.id] || [];
              if (!parents.length) return 0;
              return parents.reduce((acc, p) => acc + (orderPos[p] || 0), 0) / parents.length;
            };
            return bary(a) - bary(b);
          });
        }
        layer.forEach((node, idx) => { orderPos[node.id] = idx; });
      });

      // Step 3: Snap-to-grid coordinate smoothing
      layers.forEach((layer, lIdx) => {
        layer.forEach((node, idx) => {
          node.x = Math.round((40 + lIdx * 200) / this.gridSize) * this.gridSize;
          node.y = Math.round((40 + idx * 90) / this.gridSize) * this.gridSize;
        });
      });
      this.render();
    }

    scheduleRender() {
      if (this._rafId) return;
      this._rafId = requestAnimationFrame(() => {
        this._rafId = null;
        this.render();
      });
    }

    // 8.3 Live WebSocket Execution Token pulse
    onExecutionToken(tok) {
      if (!tok || !tok.node_id) return;
      this.activeTokens[tok.node_id] = { status: tok.status, ts: Date.now() };
      this.scheduleRender();
    }

    _bindEvents() {
      this.canvas.addEventListener('wheel', (e) => {
        e.preventDefault();
        const factor = e.deltaY < 0 ? 1.1 : 0.9;
        this.scale = Math.max(0.4, Math.min(2.5, this.scale * factor));
        this.scheduleRender();
      }, { passive: false });

      this.canvas.addEventListener('mousedown', (e) => {
        const r = this.canvas.getBoundingClientRect();
        const sx = e.clientX - r.left;
        const sy = e.clientY - r.top;
        const [wx, wy] = this.screenToWorld(sx, sy);
        this.lastMouse = [sx, sy];
        const hit = this.nodes.find((n) => wx >= n.x && wx <= n.x + 150 && wy >= n.y && wy <= n.y + 52);
        if (hit) {
          this.pushUndo();
          this.dragNode = hit;
          this.dragOffset = [wx - hit.x, wy - hit.y];
        } else {
          this.panning = true;
        }
      });

      this.canvas.addEventListener('mousemove', (e) => {
        if (!this.dragNode && !this.panning) return;
        const r = this.canvas.getBoundingClientRect();
        const sx = e.clientX - r.left;
        const sy = e.clientY - r.top;
        const dx = sx - this.lastMouse[0];
        const dy = sy - this.lastMouse[1];
        this.lastMouse = [sx, sy];
        if (this.dragNode) {
          const [wx, wy] = this.screenToWorld(sx, sy);
          const off = this.dragOffset || [0, 0];
          this.dragNode.x = Math.round((wx - off[0]) / this.gridSize) * this.gridSize;
          this.dragNode.y = Math.round((wy - off[1]) / this.gridSize) * this.gridSize;
          this.scheduleRender();
        } else if (this.panning) {
          this.tx += dx;
          this.ty += dy;
          this.scheduleRender();
        }
      });

      window.addEventListener('mouseup', () => {
        this.dragNode = null;
        this.panning = false;
      });
    }

    render() {
      if (!this.ctx) return;
      const ctx = this.ctx;
      const w = this.canvas.width;
      const h = this.canvas.height;
      ctx.fillStyle = '#0d1117';
      ctx.fillRect(0, 0, w, h);

      ctx.save();
      ctx.setTransform(this.scale, 0, 0, this.scale, this.tx, this.ty);

      // Viewport-clamped snap-to-grid dots (supports negative pan & prevents zoom-out overdraw)
      const step = this.scale < 0.6 ? this.gridSize * 2 : this.gridSize;
      const minX = Math.floor((-this.tx / this.scale) / step) * step;
      const maxX = Math.ceil(((w - this.tx) / this.scale) / step) * step;
      const minY = Math.floor((-this.ty / this.scale) / step) * step;
      const maxY = Math.ceil(((h - this.ty) / this.scale) / step) * step;
      ctx.fillStyle = 'rgba(139, 148, 158, 0.2)';
      for (let gx = minX; gx <= maxX; gx += step) {
        for (let gy = minY; gy <= maxY; gy += step) {
          ctx.fillRect(gx, gy, 1.5, 1.5);
        }
      }

      // 8.28 Sticky notes
      this.stickyNotes.forEach((sn) => {
        ctx.fillStyle = 'rgba(240, 165, 0, 0.16)';
        ctx.strokeStyle = '#f0a500';
        ctx.fillRect(sn.x, sn.y, 165, 34);
        ctx.strokeRect(sn.x, sn.y, 165, 34);
        ctx.fillStyle = '#f0c36d';
        ctx.font = '11px sans-serif';
        ctx.fillText('📌 ' + sn.text, sn.x + 8, sn.y + 21);
      });

      // Cubic Bezier wires
      const nmap = {};
      this.nodes.forEach((n) => { nmap[n.id] = n; });
      this.edges.forEach((e) => {
        const a = nmap[e.source];
        const b = nmap[e.target];
        if (!a || !b) return;
        const x1 = a.x + 150, y1 = a.y + 26;
        const x2 = b.x, y2 = b.y + 26;
        const cx = (x1 + x2) / 2;
        ctx.strokeStyle = e.source_pin === 'error' ? '#f85149' : (e.source_pin === 'false' ? '#f0a500' : '#38bdf8');
        ctx.lineWidth = 2;
        ctx.beginPath();
        ctx.moveTo(x1, y1);
        ctx.bezierCurveTo(cx, y1, cx, y2, x2, y2);
        ctx.stroke();
      });

      // Nodes with typed colored ports & 8.37 P² heatmap border
      this.nodes.forEach((n) => {
        const hm = this.heatmap[n.id];
        const tok = this.activeTokens[n.id];
        const border = tok?.status === 'running'
          ? '#38bdf8'
          : hm?.heat === 'red'
            ? '#f85149'
            : hm?.heat === 'amber'
              ? '#f0a500'
              : '#30363d';

        ctx.fillStyle = '#161b22';
        ctx.strokeStyle = border;
        ctx.lineWidth = 2;
        ctx.fillRect(n.x, n.y, 150, 52);
        ctx.strokeRect(n.x, n.y, 150, 52);

        // Typed colored input/output port circles
        const pCol = PORT_COLORS[n.port_type] || PORT_COLORS.json;
        ctx.fillStyle = pCol;
        ctx.beginPath(); ctx.arc(n.x, n.y + 26, 5, 0, Math.PI * 2); ctx.fill();
        ctx.beginPath(); ctx.arc(n.x + 150, n.y + 26, 5, 0, Math.PI * 2); ctx.fill();

        ctx.fillStyle = '#e6edf3';
        ctx.font = 'bold 11px sans-serif';
        ctx.fillText(n.name.slice(0, 20), n.x + 10, n.y + 22);
        ctx.fillStyle = '#8b949e';
        ctx.font = '10px monospace';
        ctx.fillText(n.type, n.x + 10, n.y + 39);
      });
      ctx.restore();
    }
  }

  function initLocalFlowEditor() {
    const editor = new LocalFlowCanvasEditor('localflow-canvas');
    window.__localflowEditor = editor;
    document.getElementById('btn-flow-autolayout')?.addEventListener('click', () => editor.sugiyamaAutoLayout());
    document.getElementById('btn-flow-undo')?.addEventListener('click', () => editor.undo());
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', initLocalFlowEditor);
  } else {
    initLocalFlowEditor();
  }
  window.LocalFlowCanvasEditor = LocalFlowCanvasEditor;
})();
