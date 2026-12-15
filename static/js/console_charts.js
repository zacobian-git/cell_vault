// Draws the super admin graphs as SVG: <div data-chart="key"> plus the JSON in #chart-data.
(function () {
  var source = document.getElementById('chart-data');
  if (!source) return;
  var data = JSON.parse(source.textContent);
  var NS = 'http://www.w3.org/2000/svg', H = 210, TOP = 22, BOTTOM = 26, RIGHT = 14;

  function el(name, attrs, parent, text) {
    var n = document.createElementNS(NS, name);
    for (var k in attrs) n.setAttribute(k, attrs[k]);
    if (text !== undefined) n.textContent = text;
    parent.appendChild(n);
    return n;
  }
  function number(c, v) {
    var cents = v % 1 ? 2 : 0;
    return c.prefix + v.toLocaleString('en-US', { minimumFractionDigits: cents, maximumFractionDigits: cents });
  }
  function full(c, v) { return number(c, v) + (c.unit[0] ? ' ' + (v === 1 ? c.unit[0] : c.unit[1]) : ''); }
  function short(c, v, max) {
    return max < 10000 ? number(c, v) : c.prefix + v.toLocaleString('en-US', { notation: 'compact', maximumFractionDigits: 1 });
  }
  // Round axis steps (1, 2, 5, 10, ...), never below 1
  function stepFor(max) {
    var raw = Math.max(max / 4, 1), p = Math.pow(10, Math.floor(Math.log10(raw)));
    return [1, 2, 5, 10].map(function (m) { return m * p; }).find(function (s) { return s >= raw; });
  }

  function draw(box, c) {
    var W = box.clientWidth, n = c.values.length, last = n - 1;
    box.textContent = '';
    var max = Math.max.apply(null, c.values);
    if (!max) {
      var none = document.createElement('p');
      none.className = 'empty';
      none.textContent = 'Nothing in this period yet.';
      box.appendChild(none);
      return;
    }
    var step = stepFor(max), top = Math.ceil(max / step) * step, ticks = [];
    for (var t = 0; t <= top; t += step) ticks.push(t);
    var left = 12 + 7 * Math.max.apply(null, ticks.map(function (v) { return short(c, v, top).length; }));
    var band = (W - left - RIGHT) / n, plot = H - TOP - BOTTOM, peak = c.values.indexOf(max);
    function x(i) { return left + band * (i + 0.5); }
    function y(v) { return TOP + plot * (1 - v / top); }

    var svg = el('svg', {
      width: W, height: H, role: 'img', tabindex: 0,
      'aria-label': c.title + '. Highest: ' + full(c, max) + ', ' + data.titles[peak] + '. Latest: ' + full(c, c.values[last]) +
        '. Use the left and right arrow keys to read each value.'
    }, box);
    ticks.forEach(function (v) {
      el('line', { x1: left, x2: W - RIGHT, y1: y(v), y2: y(v), 'class': v ? 'grid-line' : 'base-line' }, svg);
      el('text', { x: left - 8, y: y(v) + 4, 'text-anchor': 'end' }, svg, short(c, v, top));
    });
    var every = Math.ceil(n / Math.max(Math.floor((W - left) / 62), 1));
    for (var i = last; i >= 0; i -= every) {
      el('text', { x: Math.min(x(i), W - 20), y: H - 7, 'text-anchor': 'middle' }, svg, data.labels[i]);
    }

    var bars = [], cursor = null, dot = null;
    if (c.kind === 'line') {
      var path = c.values.map(function (v, i) { return (i ? 'L' : 'M') + x(i) + ' ' + y(v); }).join('');
      el('path', { d: path + 'L' + x(last) + ' ' + y(0) + 'L' + x(0) + ' ' + y(0) + 'Z', 'class': 'wash' }, svg);
      el('path', { d: path, 'class': 'line' }, svg);
      cursor = el('line', { y1: TOP, y2: y(0), 'class': 'cursor', visibility: 'hidden' }, svg);
      dot = el('circle', { r: 5, 'class': 'dot', cx: x(last), cy: y(c.values[last]) }, svg);
    } else {
      var w = Math.max(Math.min(24, band - 2), 1);
      c.values.forEach(function (v, i) {
        if (!v) return;
        var r = Math.min(4, w / 2, y(0) - y(v)), l = x(i) - w / 2, e = l + w;
        bars[i] = el('path', {
          'class': 'bar',
          d: ['M', l, y(0), 'V', y(v) + r, 'Q', l, y(v), l + r, y(v), 'H', e - r, 'Q', e, y(v), e, y(v) + r, 'V', y(0), 'Z'].join(' ')
        }, svg);
      });
    }
    // One label only: the end of the line, or the tallest bar
    var marked = c.kind === 'line' ? last : peak, text = number(c, c.values[marked]), half = text.length * 4;
    var label = el('text', {
      x: Math.min(Math.max(x(marked), left + half), W - half - 2), y: y(c.values[marked]) - 9, 'text-anchor': 'middle', 'class': 'value'
    }, svg, text);

    var tip = document.createElement('div'), strong = document.createElement('strong'), when = document.createElement('span'), at = -1;
    tip.className = 'tip';
    tip.hidden = true;
    tip.setAttribute('role', 'status');
    tip.append(strong, when);
    box.appendChild(tip);

    function show(i) {
      at = Math.max(0, Math.min(last, i));
      strong.textContent = full(c, c.values[at]);
      when.textContent = data.titles[at];
      tip.hidden = false;
      label.setAttribute('visibility', 'hidden');       // the tooltip would cover it
      tip.style.left = Math.max(0, Math.min(W - tip.offsetWidth, x(at) - tip.offsetWidth / 2)) + 'px';
      tip.style.top = y(c.values[at]) - tip.offsetHeight - 12 + 'px';
      bars.forEach(function (b, j) { b.classList.toggle('dim', j !== at); });
      if (dot) {
        cursor.setAttribute('x1', x(at));
        cursor.setAttribute('x2', x(at));
        cursor.setAttribute('visibility', 'visible');
        dot.setAttribute('cx', x(at));
        dot.setAttribute('cy', y(c.values[at]));
      }
    }
    function hide() {
      at = -1;
      tip.hidden = true;
      label.setAttribute('visibility', 'visible');
      bars.forEach(function (b) { b.classList.remove('dim'); });
      if (dot) {
        cursor.setAttribute('visibility', 'hidden');
        dot.setAttribute('cx', x(last));
        dot.setAttribute('cy', y(c.values[last]));
      }
    }
    function follow(e) { show(Math.floor((e.clientX - svg.getBoundingClientRect().left - left) / band)); }
    svg.addEventListener('pointermove', follow);
    svg.addEventListener('pointerdown', follow);
    svg.addEventListener('pointerleave', hide);
    svg.addEventListener('focus', function () { if (at < 0) show(last); });
    svg.addEventListener('blur', hide);
    svg.addEventListener('keydown', function (e) {
      if (e.key === 'ArrowLeft') show((at < 0 ? n : at) - 1);
      else if (e.key === 'ArrowRight') show(at + 1);
      else if (e.key === 'Escape') hide();
      else return;
      e.preventDefault();
    });
  }

  document.querySelectorAll('[data-chart]').forEach(function (box) {
    var c = data.charts.find(function (c) { return c.key === box.dataset.chart; }), width = 0;
    new ResizeObserver(function () {
      if (box.clientWidth && box.clientWidth !== width) {
        width = box.clientWidth;
        draw(box, c);
      }
    }).observe(box);
  });
})();
