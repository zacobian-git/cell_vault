"""Growth curves: cell counts from culture observations, plotted against time, with doubling time.

Counts are typed by hand, so the parser accepts the usual ways of writing them:
"1.2e6", "1.2 x 10^6", "1.2×10⁶ cells/mL", "1,200,000", "1.2M", "850k", "3.4 million".
"""
import math
import re

SUPERSCRIPTS = str.maketrans('⁰¹²³⁴⁵⁶⁷⁸⁹⁻', '0123456789-')
_NUM = r'[-+]?\d+(?:[.,]\d+)*(?:\.\d+)?'
_SCI = re.compile(rf'({_NUM})\s*(?:x|×|\*|·)\s*10\s*\^?\s*([-+]?\d+)', re.I)
_E = re.compile(r'([-+]?\d*\.?\d+)\s*e\s*([-+]?\d+)', re.I)
_PLAIN = re.compile(rf'({_NUM})\s*(million|mio|mil|m|thousand|k)?\b', re.I)
_MULT = {'million': 1e6, 'mio': 1e6, 'mil': 1e6, 'm': 1e6, 'thousand': 1e3, 'k': 1e3}


def _to_float(text):
    text = text.strip()
    if text.count(',') and '.' not in text and re.fullmatch(r'\d{1,3}(,\d{3})+', text):
        text = text.replace(',', '')                # 1,200,000
    elif re.fullmatch(r'\d{1,3}(,\d{3})+\.\d+', text):
        text = text.replace(',', '')                # 1,200,000.5
    else:
        text = text.replace(',', '.')               # 1,2 (decimal comma)
    return float(text)


def parse_count(value):
    """A cell count or density as a float, or None if it can't be read."""
    if value is None:
        return None
    s = str(value).translate(SUPERSCRIPTS).strip()
    if not s:
        return None
    try:
        m = _SCI.search(s)
        if m:
            return _to_float(m.group(1)) * 10 ** int(m.group(2))
        m = _E.search(s)
        if m:
            return float(f'{m.group(1)}e{m.group(2)}')
        m = _PLAIN.search(s)
        if m:
            n = _to_float(m.group(1))
            return n * _MULT.get((m.group(2) or '').lower(), 1)
    except (ValueError, OverflowError):
        return None
    return None


def parse_percent(value):
    if value is None:
        return None
    m = re.search(r'\d+(?:[.,]\d+)?', str(value))
    if not m:
        return None
    v = float(m.group(0).replace(',', '.'))
    return v if 0 <= v <= 100 else None


def _fit(points):
    """Least-squares fit of ln(count) against hours. Returns (slope per hour, r²)."""
    n = len(points)
    xs = [p[0] for p in points]
    ys = [math.log(p[1]) for p in points]
    mx, my = sum(xs) / n, sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    if sxx == 0:
        return None, None
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    slope = sxy / sxx
    syy = sum((y - my) ** 2 for y in ys)
    r2 = 1.0 if syy == 0 else (sxy * sxy) / (sxx * syy)
    return slope, r2


def doubling_time(points, min_r2=0.9):
    """Doubling time in hours from (hours, count) points, using the log (exponential) phase.

    Looks at every run of 3+ consecutive counts and keeps the steepest one that fits a straight
    line on a log scale (r² >= min_r2): that is the log phase, before the plateau. With only two
    counts it falls back to those two. Returns dict(hours, r2, start, end, n) or None.
    """
    pts = [(t, c) for t, c in points if c and c > 0]
    if len(pts) < 2:
        return None
    best = None
    for i in range(len(pts)):
        for j in range(i + 3, len(pts) + 1):
            slope, r2 = _fit(pts[i:j])
            if not (slope and slope > 0 and r2 >= min_r2):
                continue
            # steepest clean run wins; nearly-equal slopes (within 3%) prefer more points
            if best is None or slope > best[0] * 1.03 or (slope >= best[0] * 0.97 and j - i > best[3] - best[2]):
                best = (slope, r2, i, j)
    if best is None:
        # two points, or no clean log phase: use the first count and the peak
        peak = max(range(len(pts)), key=lambda k: pts[k][1])
        if peak == 0:
            return None
        slope, r2 = _fit([pts[0], pts[peak]])
        if not slope or slope <= 0:
            return None
        best = (slope, None, 0, peak + 1)
    slope, r2, i, j = best
    return dict(hours=math.log(2) / slope, r2=r2, start=pts[i][0], end=pts[j - 1][0], n=j - i)


def culture_series(culture):
    """Points for one culture: seeding (time 0) then each observation, oldest first."""
    start = culture.start_date
    pts = []
    seed = parse_count(culture.seeding_density)
    if seed:
        pts.append(dict(t=0.0, date=start, count=seed, viability=None,
                        confluency=parse_percent(culture.initial_confluency), seeding=True))
    for o in sorted(culture.observations, key=lambda o: o.observation_date):
        hours = max((o.observation_date - start).total_seconds() / 3600, 0)
        p = dict(t=round(hours, 2), date=o.observation_date, count=parse_count(o.cell_count),
                 viability=parse_percent(o.viability), confluency=parse_percent(o.confluency), seeding=False)
        if p['count'] or p['viability'] is not None or p['confluency'] is not None:
            pts.append(p)
    return pts


def growth_summary(cultures):
    """Everything the cell line's Growth tab shows."""
    series = []
    for c in sorted(cultures, key=lambda c: c.start_date):
        pts = culture_series(c)
        counts = [(p['t'], p['count']) for p in pts if p['count']]
        dt = doubling_time(counts)
        series.append(dict(
            culture=c, points=pts, doubling=dt,
            label=f"{c.start_date:%d %b %Y}" + (f" · {c.flask_type}" if c.flask_type else ''),
            counts=len([p for p in pts if p['count'] and not p['seeding']]),
            peak=max((p['count'] for p in pts if p['count']), default=None),
            last_viability=next((p['viability'] for p in reversed(pts) if p['viability'] is not None), None),
        ))
    doublings = sorted(s['doubling']['hours'] for s in series if s['doubling'])
    median = None
    if doublings:
        mid = len(doublings) // 2
        median = doublings[mid] if len(doublings) % 2 else (doublings[mid - 1] + doublings[mid]) / 2
    has = lambda key: any(p[key] is not None and p[key] != 0 and not p['seeding'] for s in series for p in s['points'])
    return dict(series=series, median_doubling=median, n_doublings=len(doublings),
                has_counts=has('count'), has_confluency=has('confluency'), has_viability=has('viability'),
                observations=sum(len(s['culture'].observations) for s in series))


def chart_data(summary):
    """JSON for Chart.js: one dataset per culture and metric."""
    out = []
    for s in summary['series']:
        out.append(dict(
            label=s['label'], url_id=s['culture'].id,
            count=[{'x': p['t'], 'y': p['count']} for p in s['points'] if p['count']],
            confluency=[{'x': p['t'], 'y': p['confluency']} for p in s['points'] if p['confluency'] is not None],
            viability=[{'x': p['t'], 'y': p['viability']} for p in s['points'] if p['viability'] is not None],
            fit=[s['doubling']['start'], s['doubling']['end']] if s['doubling'] else None,
        ))
    return out


def format_cells(n):
    """1400000 -> '1.4 M', 300000 -> '300 k'."""
    if n is None:
        return '—'
    if n >= 1e9:
        return f'{n / 1e9:.3g} B'
    if n >= 1e6:
        return f'{n / 1e6:.3g} M'
    if n >= 1e3:
        return f'{n / 1e3:.3g} k'
    return f'{n:.3g}'
