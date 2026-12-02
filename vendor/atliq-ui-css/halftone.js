/*!
 * Atliq UI halftone (no dependencies).
 * Draws a black/white dither field (value noise through an ordered Bayer matrix) into any
 * canvas[data-au-halftone], in the current theme's foreground colour, drifting slowly.
 *
 * Attributes (all optional):
 *   data-variant="field|orb|rings"   (default field)
 *   data-cell="8"                    cell size in CSS px, 6 to 10
 *   data-seed="7"                    changes the pattern
 *   data-speed="1"                   drift speed multiplier, 0 = still
 *   data-density="0.5"               0 (sparse) to 1 (dense)
 *   data-contrast="1.4"              contrast of the noise
 *   data-fps="12"                    frame cap (default 12)
 *
 * Drawing pauses when the canvas is off screen or the tab is hidden, and stops (one still frame)
 * under prefers-reduced-motion. window.AtliqHalftone exposes { init, initAll, destroy }.
 */
(function (global) {
  "use strict";

  var doc = global.document;
  var BAYER = (function () {
    var m = [[0, 2], [3, 1]];
    for (var n = 2; n < 8; n *= 2) {
      var next = [];
      for (var y = 0; y < n * 2; y++) {
        next.push([]);
        for (var x = 0; x < n * 2; x++) {
          var base = m[y % n][x % n] * 4;
          var q = (y < n ? 0 : 2) + (x < n ? 0 : 1);
          next[y].push(base + [0, 2, 3, 1][q]);
        }
      }
      m = next;
    }
    var size = m.length * m.length;
    return m.map(function (row) {
      return row.map(function (v) {
        return (v + 0.5) / size;
      });
    });
  })();

  function hash(ix, iy, seed) {
    var h = Math.imul(ix, 374761393) + Math.imul(iy, 668265263) + Math.imul(seed | 0, 1442695041);
    h = Math.imul(h ^ (h >>> 13), 1274126177);
    h ^= h >>> 16;
    return (h >>> 0) / 4294967295;
  }
  function fade(t) {
    return t * t * (3 - 2 * t);
  }
  function noise(x, y, seed) {
    var ix = Math.floor(x), iy = Math.floor(y);
    var fx = fade(x - ix), fy = fade(y - iy);
    var a = hash(ix, iy, seed), b = hash(ix + 1, iy, seed);
    var c = hash(ix, iy + 1, seed), d = hash(ix + 1, iy + 1, seed);
    return a + (b - a) * fx + (c - a) * fy + (a - b - c + d) * fx * fy;
  }
  function fbm(x, y, seed) {
    return noise(x, y, seed) * 0.55 + noise(x * 2.03, y * 2.03, seed + 11) * 0.3 + noise(x * 4.1, y * 4.1, seed + 23) * 0.15;
  }
  function clamp01(v) {
    return v < 0 ? 0 : v > 1 ? 1 : v;
  }

  var variants = {
    // Soft terrain of dots, denser toward one corner.
    field: function (nx, ny, w, h, t, o) {
      var s = 2.6;
      var v = fbm(nx * s + t * 0.12, ny * s * 0.9 - t * 0.05, o.seed);
      var ridge = 1 - Math.abs(fbm(nx * 1.6 - t * 0.04, ny * 1.6 + 3, o.seed + 5) - 0.5) * 2;
      v = v * 0.7 + ridge * 0.3;
      var bias = 0.35 + 0.65 * (nx * 0.55 + (1 - ny) * 0.45);
      return (v - 0.5) * o.contrast + 0.5 + (o.density - 0.5) + (bias - 0.6) * 0.8;
    },
    // A dithered sphere with an orbit ring (the mark, enlarged).
    orb: function (nx, ny, w, h, t, o) {
      var aspect = w / h;
      var cx = aspect > 1.15 ? 0.74 : 0.5, cy = 0.5;
      var r = Math.min(0.4 * aspect, 0.4);
      var px = (nx - cx) * aspect, py = ny - cy;
      var rr = Math.min(0.4, 0.4 * aspect);
      var dx = px / rr, dy = py / rr;
      var d2 = dx * dx + dy * dy;
      var ang = -0.38;
      var ex = (dx * Math.cos(ang) + dy * Math.sin(ang)) / 1.5;
      var ey = (-dx * Math.sin(ang) + dy * Math.cos(ang)) / 0.42;
      var ring = Math.abs(Math.sqrt(ex * ex + ey * ey) - 1);
      var ringOn = ring < 0.035 / (0.6 + 0.4 * 1);
      var inFront = ey > 0 || d2 > 1;
      if (ringOn && inFront) {
        var phase = Math.atan2(ey, ex);
        return Math.sin(phase * 18 - t * 0.9) > -0.35 ? 1.2 : 0;
      }
      if (d2 < 1) {
        var nz = Math.sqrt(1 - d2);
        var lambert = Math.max(0, dx * -0.45 + dy * -0.55 + nz * 0.7);
        var n = fbm(dx * 2.2 + t * 0.08, dy * 2.2, o.seed);
        return lambert * 0.95 + (n - 0.5) * 0.45 * o.contrast + (o.density - 0.5) * 0.5 - 0.02;
      }
      // Sparse dust around the sphere.
      var dust = fbm(nx * 9 + t * 0.03, ny * 9, o.seed + 31);
      return (dust - 0.62) * 1.3 + (o.density - 0.5) * 0.25 - (Math.sqrt(d2) - 1) * 0.06;
    },
    // Concentric bands bent by noise.
    rings: function (nx, ny, w, h, t, o) {
      var aspect = w / h;
      var px = (nx - 0.68) * aspect, py = ny - 0.5;
      var dist = Math.sqrt(px * px + py * py);
      var warp = fbm(nx * 3 + t * 0.05, ny * 3, o.seed) * 0.35;
      var band = 0.5 + 0.5 * Math.sin((dist + warp) * 30 - t * 0.5);
      var fadeOut = clamp01(1.15 - dist * 1.1);
      return (band - 0.5) * o.contrast * 0.8 + 0.5 + (o.density - 0.5) - (1 - fadeOut) * 0.7;
    },
  };

  var instances = typeof WeakMap === "function" ? new WeakMap() : null;
  var reducedQuery = global.matchMedia ? global.matchMedia("(prefers-reduced-motion: reduce)") : null;
  function reduced() {
    return !!(reducedQuery && reducedQuery.matches);
  }

  function readOptions(el) {
    var d = el.dataset;
    var cell = parseFloat(d.cell);
    return {
      variant: variants[d.variant] ? d.variant : "field",
      cell: cell >= 4 && cell <= 16 ? cell : 8,
      seed: parseInt(d.seed, 10) || 7,
      speed: d.speed !== undefined && d.speed !== "" ? Math.max(0, parseFloat(d.speed) || 0) : 1,
      density: d.density !== undefined && d.density !== "" ? clamp01(parseFloat(d.density)) : 0.5,
      contrast: d.contrast !== undefined && d.contrast !== "" ? parseFloat(d.contrast) || 1.4 : 1.4,
      fps: Math.max(1, parseFloat(d.fps) || 12),
    };
  }

  function Halftone(canvas) {
    this.canvas = canvas;
    this.ctx = canvas.getContext("2d");
    this.opts = readOptions(canvas);
    this.t0 = performance.now();
    this.visible = true;
    this.last = 0;
    this.raf = 0;
    this.width = 0;
    this.height = 0;
    this.color = "#fff";
    var self = this;
    this.tick = function (now) {
      self.raf = 0;
      if (!self.shouldRun()) return;
      if (now - self.last >= 1000 / self.opts.fps) {
        self.last = now;
        self.draw((now - self.t0) / 1000);
      }
      self.schedule();
    };
    if (!canvas.hasAttribute("aria-label")) {
      canvas.setAttribute("aria-hidden", "true");
    } else if (!canvas.hasAttribute("role")) {
      canvas.setAttribute("role", "img");
    }
    this.measure();
    this.readColor();
    this.draw(0);

    if (global.ResizeObserver) {
      this.ro = new ResizeObserver(function () {
        self.measure();
        self.draw((performance.now() - self.t0) / 1000);
      });
      this.ro.observe(canvas);
    }
    if (global.IntersectionObserver) {
      this.io = new IntersectionObserver(function (entries) {
        self.visible = entries[entries.length - 1].isIntersecting;
        self.schedule();
      });
      this.io.observe(canvas);
    }
    this.onTheme = function () {
      self.readColor();
      self.draw((performance.now() - self.t0) / 1000);
    };
    this.mo = new MutationObserver(this.onTheme);
    this.mo.observe(doc.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
    if (global.matchMedia) {
      this.mq = global.matchMedia("(prefers-color-scheme: light)");
      if (this.mq.addEventListener) this.mq.addEventListener("change", this.onTheme);
    }
    this.onVis = function () {
      self.schedule();
    };
    doc.addEventListener("visibilitychange", this.onVis);
    if (reducedQuery && reducedQuery.addEventListener) {
      this.onMotion = function () {
        self.draw((performance.now() - self.t0) / 1000);
        self.schedule();
      };
      reducedQuery.addEventListener("change", this.onMotion);
    }
    this.schedule();
  }

  Halftone.prototype.shouldRun = function () {
    return this.visible && !doc.hidden && !reduced() && this.opts.speed > 0 && this.canvas.isConnected;
  };
  Halftone.prototype.schedule = function () {
    if (!this.raf && this.shouldRun()) this.raf = global.requestAnimationFrame(this.tick);
  };
  Halftone.prototype.readColor = function () {
    var style = global.getComputedStyle(this.canvas);
    var fg = style.getPropertyValue("--au-fg").trim();
    this.color = fg || style.color || "#fff";
  };
  Halftone.prototype.measure = function () {
    var rect = this.canvas.getBoundingClientRect();
    var dpr = Math.min(global.devicePixelRatio || 1, 2);
    this.width = Math.max(1, Math.round(rect.width));
    this.height = Math.max(1, Math.round(rect.height));
    this.canvas.width = Math.round(this.width * dpr);
    this.canvas.height = Math.round(this.height * dpr);
    this.dpr = dpr;
  };
  Halftone.prototype.draw = function (seconds) {
    var ctx = this.ctx;
    if (!ctx) return;
    var o = this.opts;
    var w = this.width, h = this.height;
    var cell = o.cell;
    var cols = Math.ceil(w / cell), rows = Math.ceil(h / cell);
    var t = reduced() ? 0 : seconds * o.speed;
    var fn = variants[o.variant];
    ctx.setTransform(this.dpr, 0, 0, this.dpr, 0, 0);
    ctx.clearRect(0, 0, w, h);
    ctx.fillStyle = this.color;
    var size = cell >= 8 ? cell - 1 : cell - 0.5;
    ctx.beginPath();
    for (var y = 0; y < rows; y++) {
      var ny = (y + 0.5) / rows;
      var brow = BAYER[y & 7];
      for (var x = 0; x < cols; x++) {
        var nx = (x + 0.5) / cols;
        var v = fn(nx, ny, w, h, t, o);
        if (v > brow[x & 7]) ctx.rect(x * cell, y * cell, size, size);
      }
    }
    ctx.fill();
  };
  Halftone.prototype.destroy = function () {
    if (this.raf) global.cancelAnimationFrame(this.raf);
    if (this.ro) this.ro.disconnect();
    if (this.io) this.io.disconnect();
    if (this.mo) this.mo.disconnect();
    if (this.mq && this.mq.removeEventListener) this.mq.removeEventListener("change", this.onTheme);
    if (reducedQuery && this.onMotion && reducedQuery.removeEventListener) reducedQuery.removeEventListener("change", this.onMotion);
    doc.removeEventListener("visibilitychange", this.onVis);
    this.raf = 0;
    this.visible = false;
  };

  function init(target) {
    var el = typeof target === "string" ? doc.querySelector(target) : target;
    if (!el || el.tagName !== "CANVAS") return null;
    if (instances && instances.has(el)) return instances.get(el);
    var instance = new Halftone(el);
    if (instances) instances.set(el, instance);
    return instance;
  }
  function destroy(target) {
    var el = typeof target === "string" ? doc.querySelector(target) : target;
    if (el && instances && instances.has(el)) {
      instances.get(el).destroy();
      instances.delete(el);
    }
  }
  function initAll(root) {
    var list = (root || doc).querySelectorAll("canvas[data-au-halftone]");
    for (var i = 0; i < list.length; i++) init(list[i]);
  }

  function boot() {
    initAll();
    // Canvases added later (HTMX swaps, client rendering) start themselves.
    new MutationObserver(function (mutations) {
      for (var i = 0; i < mutations.length; i++) {
        var added = mutations[i].addedNodes;
        for (var j = 0; j < added.length; j++) {
          var node = added[j];
          if (node.nodeType !== 1) continue;
          if (node.matches && node.matches("canvas[data-au-halftone]")) init(node);
          else if (node.querySelectorAll) initAll(node);
        }
      }
    }).observe(doc.documentElement, { childList: true, subtree: true });
  }

  global.AtliqHalftone = { init: init, initAll: initAll, destroy: destroy, version: "1.0.0" };

  if (doc.readyState === "loading") doc.addEventListener("DOMContentLoaded", boot);
  else boot();
})(window);
