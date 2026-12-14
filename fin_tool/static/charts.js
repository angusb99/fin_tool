/* Tiny dependency-free SVG charts for fin_tool.
 * - lineChart:   {dates: [iso], series: [{name, slot, values: [number|null]}]}
 * - columnChart: {categories: [label], titles: [label], series: [{name, slot, values}],
 *                 extra: [{name, values}], reference: {name, value} | null}
 * Every chart also has a server-rendered table view next to it, so tooltips never gate a value.
 * Labels are inserted with textContent only.
 */
(function () {
  'use strict';
  const NS = 'http://www.w3.org/2000/svg';
  const CUR = (document.body && document.body.dataset.currency) || '$';
  const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

  function svg(tag, attrs, parent) {
    const el = document.createElementNS(NS, tag);
    for (const k in attrs) el.setAttribute(k, attrs[k]);
    if (parent) parent.appendChild(el);
    return el;
  }

  function money(v, opts) {
    opts = opts || {};
    if (v == null || isNaN(v)) return '—';
    const a = Math.abs(v);
    let s;
    if (opts.compact && a >= 1e6) s = (a / 1e6).toFixed(1).replace(/\.0$/, '') + 'M';
    else if (opts.compact && a >= 1e4) s = (a / 1e3).toFixed(a >= 1e5 ? 0 : 1).replace(/\.0$/, '') + 'K';
    else if (opts.whole) s = Math.round(a).toLocaleString('en-AU');
    else s = a.toLocaleString('en-AU', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
    return (v < 0 && s !== '0' ? '−' : '') + CUR + s;
  }

  function niceScale(min, max, count) {
    if (min === max) {
      if (min === 0) max = 1;
      else { const pad = Math.abs(min) * 0.1; min -= pad; max += pad; }
    }
    const raw = (max - min) / count;
    const mag = Math.pow(10, Math.floor(Math.log10(raw)));
    const n = raw / mag;
    const step = (n >= 7.5 ? 10 : n >= 3.5 ? 5 : n >= 1.5 ? 2 : 1) * mag;
    const lo = Math.floor(min / step) * step;
    const hi = Math.ceil(max / step) * step;
    const ticks = [];
    for (let v = lo; v <= hi + step / 2; v += step) ticks.push(Math.round(v * 1e6) / 1e6);
    return { lo, hi, ticks };
  }

  function axisFormatter(ticks) {
    const compact = ticks.some((t) => Math.abs(t) >= 10000);
    return (v) => money(v, compact ? { compact: true } : { whole: true });
  }

  /* --- shared tooltip --- */
  const tip = (function () {
    let el = null;
    function ensure() {
      if (!el) { el = document.createElement('div'); el.className = 'chart-tip'; document.body.appendChild(el); }
      return el;
    }
    return {
      show(clientX, clientY, title, rows) {
        const e = ensure();
        e.replaceChildren();
        const t = document.createElement('div');
        t.className = 'tip-title';
        t.textContent = title;
        e.appendChild(t);
        rows.forEach((r) => {
          const row = document.createElement('div');
          row.className = 'tip-row';
          const key = document.createElement('span');
          key.className = 'tip-key' + (r.slot ? '' : ' none');
          if (r.slot) key.style.background = 'var(--s' + r.slot + ')';
          const v = document.createElement('strong');
          v.textContent = r.value;
          const n = document.createElement('span');
          n.className = 'tip-name';
          n.textContent = r.name;
          row.append(key, v, n);
          e.appendChild(row);
        });
        e.style.display = 'block';
        const w = e.offsetWidth, h = e.offsetHeight;
        let x = clientX + 14, y = clientY - h - 10;
        if (x + w > window.innerWidth - 8) x = clientX - w - 14;
        if (y < 8) y = clientY + 16;
        e.style.left = Math.max(8, x) + 'px';
        e.style.top = y + 'px';
      },
      hide() { if (el) el.style.display = 'none'; },
    };
  })();

  function legend(root, series, shape) {
    const lg = document.createElement('div');
    lg.className = 'legend';
    series.forEach((s) => {
      const item = document.createElement('span');
      const key = document.createElement('span');
      key.className = shape === 'rect' ? 'key-rect' : 'key-line';
      key.style.background = 'var(--s' + s.slot + ')';
      const name = document.createElement('span');
      name.textContent = s.name;
      item.append(key, name);
      lg.appendChild(item);
    });
    root.appendChild(lg);
  }

  function empty(root, msg) {
    const d = document.createElement('div');
    d.className = 'empty';
    d.textContent = msg || 'No data for this period.';
    root.appendChild(d);
  }

  function textWidth(str) { return String(str).length * 6.6; }

  function responsive(root, draw) {
    let lastW = -1;
    const run = () => {
      const w = root.clientWidth;
      if (w === lastW || w === 0) return;
      lastW = w;
      root.replaceChildren();
      draw(w);
    };
    run();
    let t = null;
    new ResizeObserver(() => { clearTimeout(t); t = setTimeout(run, 80); }).observe(root);
  }

  function parseDay(iso) { const [y, m, d] = iso.split('-').map(Number); return new Date(y, m - 1, d).getTime(); }
  function fmtDay(ms) { const d = new Date(ms); return d.getDate() + ' ' + MONTHS[d.getMonth()] + ' ' + d.getFullYear(); }

  function dateTicks(t0, t1, plotW) {
    const days = (t1 - t0) / 864e5;
    const ticks = [];
    if (days <= 45) {
      for (let t = t0; t <= t1; t += 7 * 864e5) {
        const d = new Date(t);
        ticks.push({ t, label: d.getDate() + ' ' + MONTHS[d.getMonth()] });
      }
    } else {
      const stepMonths = days <= 400 ? 1 : days <= 1100 ? 3 : 12;
      const d = new Date(t0);
      d.setDate(1);
      if (d.getTime() < t0) d.setMonth(d.getMonth() + 1);
      while (stepMonths > 1 && d.getMonth() % stepMonths !== 0) d.setMonth(d.getMonth() + 1);
      while (d.getTime() <= t1) {
        const m = d.getMonth();
        const label = stepMonths === 12 ? String(d.getFullYear())
          : (m === 0 || ticks.length === 0) ? MONTHS[m] + ' ' + d.getFullYear() : MONTHS[m];
        ticks.push({ t: d.getTime(), label });
        d.setMonth(d.getMonth() + stepMonths);
      }
    }
    const maxTicks = Math.max(2, Math.floor(plotW / 72));
    const k = Math.ceil(ticks.length / maxTicks);
    return ticks.filter((_, i) => i % k === 0);
  }

  /* ------------------------------------------------------------------ line chart */
  function lineChart(root, data) {
    const series = (data.series || []).filter((s) => s.values.some((v) => v != null));
    if (!series.length || !data.dates || !data.dates.length) { empty(root, 'No balance data for this period.'); return; }
    const H = Number(root.dataset.height) || 260;
    const times = data.dates.map(parseDay);
    const t0 = times[0], t1 = times[times.length - 1];
    const all = [];
    series.forEach((s) => s.values.forEach((v) => { if (v != null) all.push(v); }));
    let min = Math.min.apply(null, all), max = Math.max.apply(null, all);
    const sc = niceScale(min, max, 4);
    const fmtTick = axisFormatter(sc.ticks);

    responsive(root, (W) => {
      if (series.length >= 2) legend(root, series, 'line');
      const labelW = Math.max.apply(null, sc.ticks.map((t) => textWidth(fmtTick(t))));
      const endLabels = series.length <= 4;
      const M = { t: 10, r: endLabels ? 76 : 16, b: 26, l: labelW + 14 };
      const pw = W - M.l - M.r, ph = H - M.t - M.b;
      const x = (t) => M.l + (t1 === t0 ? pw / 2 : ((t - t0) / (t1 - t0)) * pw);
      const y = (v) => M.t + ((sc.hi - v) / (sc.hi - sc.lo)) * ph;
      const root_svg = svg('svg', { width: W, height: H, role: 'img', tabindex: 0,
        'aria-label': (root.dataset.label || 'Line chart') + '. Use left and right arrow keys to read values.' }, root);

      const grid = svg('g', { class: 'grid' }, root_svg);
      sc.ticks.forEach((t) => {
        svg('line', { x1: M.l, x2: W - M.r, y1: Math.round(y(t)) + 0.5, y2: Math.round(y(t)) + 0.5 }, grid);
        const lbl = svg('text', { x: M.l - 8, y: y(t) + 4, 'text-anchor': 'end', class: 'tick' }, root_svg);
        lbl.textContent = fmtTick(t);
      });
      if (sc.lo < 0 && sc.hi > 0) svg('line', { x1: M.l, x2: W - M.r, y1: y(0), y2: y(0), class: 'baseline' }, root_svg);
      else svg('line', { x1: M.l, x2: W - M.r, y1: M.t + ph + 0.5, y2: M.t + ph + 0.5, class: 'baseline' }, root_svg);
      dateTicks(t0, t1, pw).forEach((tk) => {
        const lbl = svg('text', { x: x(tk.t), y: H - 6, 'text-anchor': 'middle', class: 'tick' }, root_svg);
        lbl.textContent = tk.label;
      });

      series.forEach((s) => {
        let d = '', pen = false;
        s.values.forEach((v, i) => {
          if (v == null) { pen = false; return; }
          d += (pen ? 'L' : 'M') + x(times[i]).toFixed(1) + ',' + y(v).toFixed(1);
          pen = true;
        });
        if (series.length === 1) {
          const firstIdx = s.values.findIndex((v) => v != null);
          const area = d + 'L' + x(times[times.length - 1]).toFixed(1) + ',' + y(sc.lo) + 'L' + x(times[firstIdx]).toFixed(1) + ',' + y(sc.lo) + 'Z';
          svg('path', { d: area, fill: 'var(--s' + s.slot + ')', opacity: 0.1, stroke: 'none' }, root_svg);
        }
        svg('path', { d, fill: 'none', stroke: 'var(--s' + s.slot + ')', 'stroke-width': 2,
          'stroke-linejoin': 'round', 'stroke-linecap': 'round' }, root_svg);
      });

      // end dots + selective end labels (only when they don't collide)
      const ends = series.map((s) => {
        let i = s.values.length - 1;
        while (i >= 0 && s.values[i] == null) i--;
        return { s, i, v: s.values[i], y: y(s.values[i]) };
      });
      ends.forEach((e) => svg('circle', { cx: x(times[e.i]), cy: e.y, r: 4, fill: 'var(--s' + e.s.slot + ')',
        stroke: 'var(--surface)', 'stroke-width': 2 }, root_svg));
      if (endLabels) {
        const ys = ends.map((e) => e.y).sort((a, b) => a - b);
        const collide = ys.some((v, i) => i > 0 && v - ys[i - 1] < 14);
        if (!collide) ends.forEach((e) => {
          const lbl = svg('text', { x: x(times[e.i]) + 9, y: e.y + 4, class: 'end-label' }, root_svg);
          lbl.textContent = money(e.v, { compact: Math.abs(e.v) >= 10000, whole: true });
        });
      }

      // hover layer: crosshair snaps to nearest day, one tooltip lists every series
      const cross = svg('line', { y1: M.t, y2: M.t + ph, class: 'crosshair', visibility: 'hidden' }, root_svg);
      const dots = series.map((s) => svg('circle', { r: 4, fill: 'var(--s' + s.slot + ')', stroke: 'var(--surface)',
        'stroke-width': 2, visibility: 'hidden' }, root_svg));
      const hit = svg('rect', { x: M.l, y: M.t, width: pw, height: ph, fill: 'transparent' }, root_svg);
      let active = times.length - 1;
      function nearest(px) {
        let lo = 0, hi = times.length - 1;
        const t = t0 + ((px - M.l) / pw) * (t1 - t0);
        while (hi - lo > 1) { const mid = (lo + hi) >> 1; if (times[mid] < t) lo = mid; else hi = mid; }
        return Math.abs(times[lo] - t) <= Math.abs(times[hi] - t) ? lo : hi;
      }
      function showAt(i, clientX, clientY) {
        active = i;
        const cx = x(times[i]);
        cross.setAttribute('x1', cx); cross.setAttribute('x2', cx); cross.setAttribute('visibility', 'visible');
        const rows = [];
        series.forEach((s, k) => {
          const v = s.values[i];
          if (v == null) { dots[k].setAttribute('visibility', 'hidden'); return; }
          dots[k].setAttribute('cx', cx); dots[k].setAttribute('cy', y(v)); dots[k].setAttribute('visibility', 'visible');
          rows.push({ slot: s.slot, value: money(v), name: s.name });
        });
        if (clientX == null) {
          const box = root_svg.getBoundingClientRect();
          clientX = box.left + cx; clientY = box.top + M.t + 20;
        }
        tip.show(clientX, clientY, fmtDay(times[i]), rows);
      }
      function hide() {
        cross.setAttribute('visibility', 'hidden');
        dots.forEach((d) => d.setAttribute('visibility', 'hidden'));
        tip.hide();
      }
      hit.addEventListener('pointermove', (ev) => {
        const box = root_svg.getBoundingClientRect();
        showAt(nearest(ev.clientX - box.left), ev.clientX, ev.clientY);
      });
      hit.addEventListener('pointerleave', hide);
      root_svg.addEventListener('focus', () => showAt(active));
      root_svg.addEventListener('blur', hide);
      root_svg.addEventListener('keydown', (ev) => {
        if (ev.key === 'ArrowLeft') { showAt(Math.max(0, active - 1)); ev.preventDefault(); }
        if (ev.key === 'ArrowRight') { showAt(Math.min(times.length - 1, active + 1)); ev.preventDefault(); }
        if (ev.key === 'Escape') hide();
      });
    });
  }

  /* ---------------------------------------------------------------- column chart */
  function barPath(x, w, y0, y1, r) {
    // rounded data end, square baseline
    const h = Math.abs(y1 - y0);
    r = Math.min(r, w / 2, h);
    if (h < 0.5) return '';
    if (y1 < y0) {
      return 'M' + x + ',' + y0 + 'V' + (y1 + r) + 'A' + r + ',' + r + ' 0 0 1 ' + (x + r) + ',' + y1 +
        'H' + (x + w - r) + 'A' + r + ',' + r + ' 0 0 1 ' + (x + w) + ',' + (y1 + r) + 'V' + y0 + 'Z';
    }
    return 'M' + x + ',' + y0 + 'V' + (y1 - r) + 'A' + r + ',' + r + ' 0 0 0 ' + (x + r) + ',' + y1 +
      'H' + (x + w - r) + 'A' + r + ',' + r + ' 0 0 0 ' + (x + w) + ',' + (y1 - r) + 'V' + y0 + 'Z';
  }

  function columnChart(root, data) {
    const series = data.series || [];
    const n = (data.categories || []).length;
    if (!n || !series.length) { empty(root); return; }
    const H = Number(root.dataset.height) || 240;
    const vals = [];
    series.forEach((s) => s.values.forEach((v) => vals.push(v || 0)));
    if (data.reference) vals.push(data.reference.value);
    const sc = niceScale(Math.min(0, Math.min.apply(null, vals)), Math.max(0, Math.max.apply(null, vals)), 4);
    const fmtTick = axisFormatter(sc.ticks);

    responsive(root, (W) => {
      if (series.length >= 2) legend(root, series, 'rect');
      const labelW = Math.max.apply(null, sc.ticks.map((t) => textWidth(fmtTick(t))));
      const M = { t: data.reference ? 18 : 10, r: 12, b: 26, l: labelW + 14 };
      const pw = W - M.l - M.r, ph = H - M.t - M.b;
      const y = (v) => M.t + ((sc.hi - v) / (sc.hi - sc.lo)) * ph;
      const band = pw / n;
      const gap = 2, nS = series.length;
      const barW = Math.max(2, Math.min(24, (band * 0.72 - (nS - 1) * gap) / nS));
      const groupW = nS * barW + (nS - 1) * gap;
      const s_ = svg('svg', { width: W, height: H, role: 'img', tabindex: 0,
        'aria-label': (root.dataset.label || 'Column chart') + '. Use left and right arrow keys to read values.' }, root);

      const grid = svg('g', { class: 'grid' }, s_);
      sc.ticks.forEach((t) => {
        if (t !== 0) svg('line', { x1: M.l, x2: W - M.r, y1: Math.round(y(t)) + 0.5, y2: Math.round(y(t)) + 0.5 }, grid);
        const lbl = svg('text', { x: M.l - 8, y: y(t) + 4, 'text-anchor': 'end', class: 'tick' }, s_);
        lbl.textContent = fmtTick(t);
      });
      const hover = svg('rect', { y: M.t, height: ph, width: band, class: 'band-hover', visibility: 'hidden' }, s_);
      const y0 = y(0);
      for (let i = 0; i < n; i++) {
        const gx = M.l + i * band + (band - groupW) / 2;
        series.forEach((s, k) => {
          const v = s.values[i] || 0;
          const d = barPath(gx + k * (barW + gap), barW, y0, y(v), 4);
          if (d) svg('path', { d, fill: 'var(--s' + s.slot + ')' }, s_);
        });
      }
      svg('line', { x1: M.l, x2: W - M.r, y1: Math.round(y0) + 0.5, y2: Math.round(y0) + 0.5, class: 'baseline' }, s_);

      const maxLabel = Math.max.apply(null, data.categories.map(textWidth));
      const every = Math.max(1, Math.ceil(n / Math.max(1, Math.floor(pw / (maxLabel + 16)))));
      data.categories.forEach((c, i) => {
        if (i % every !== 0) return;
        const lbl = svg('text', { x: M.l + i * band + band / 2, y: H - 6, 'text-anchor': 'middle', class: 'tick' }, s_);
        lbl.textContent = c;
      });

      if (data.reference) {
        const ry = y(data.reference.value);
        svg('line', { x1: M.l, x2: W - M.r, y1: ry, y2: ry, class: 'ref-line' }, s_);
        const lbl = svg('text', { x: W - M.r, y: ry - 5, 'text-anchor': 'end', class: 'ref-label' }, s_);
        lbl.textContent = data.reference.name + ' ' + money(data.reference.value, { whole: true });
      }

      let active = n - 1;
      function rowsFor(i) {
        const rows = series.map((s) => ({ slot: s.slot, value: money(s.values[i]), name: s.name }));
        (data.extra || []).forEach((e) => rows.push({ value: money(e.values[i]), name: e.name }));
        return rows;
      }
      function showAt(i, cx, cy) {
        active = i;
        hover.setAttribute('x', M.l + i * band);
        hover.setAttribute('visibility', 'visible');
        if (cx == null) {
          const box = s_.getBoundingClientRect();
          cx = box.left + M.l + i * band + band / 2; cy = box.top + M.t + 20;
        }
        tip.show(cx, cy, (data.titles || data.categories)[i], rowsFor(i));
      }
      function hide() { hover.setAttribute('visibility', 'hidden'); tip.hide(); }
      for (let i = 0; i < n; i++) {
        const r = svg('rect', { x: M.l + i * band, y: M.t, width: band, height: ph, fill: 'transparent' }, s_);
        r.addEventListener('pointermove', (ev) => showAt(i, ev.clientX, ev.clientY));
        r.addEventListener('pointerleave', hide);
        if (data.links && data.links[i]) {
          r.style.cursor = 'pointer';
          r.addEventListener('click', () => { window.location.href = data.links[i]; });
        }
      }
      s_.addEventListener('focus', () => showAt(active));
      s_.addEventListener('blur', hide);
      s_.addEventListener('keydown', (ev) => {
        if (ev.key === 'ArrowLeft') { showAt(Math.max(0, active - 1)); ev.preventDefault(); }
        if (ev.key === 'ArrowRight') { showAt(Math.min(n - 1, active + 1)); ev.preventDefault(); }
        if (ev.key === 'Escape') hide();
      });
    });
  }

  window.FinCharts = { lineChart, columnChart, money };
})();
