"""Growth curves: cell counts from culture observations, plotted against time, with doubling time.

Counts are typed by hand, so the parser accepts the usual ways of writing them:
"1.2e6", "1.2 x 10^6", "1.2×10⁶ cells/mL", "1,200,000", "1.2M", "850k", "3.4 million".
"""
import math
from datetime import datetime, timedelta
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


# ---------------------------------------------------------------------------
# Forecast for one culture: where the counts and confluency should be by the next observation
# ---------------------------------------------------------------------------
_DT_RANGE = re.compile(r'(\d+(?:[.,]\d+)?)\s*(?:-|–|to)\s*(\d+(?:[.,]\d+)?)')
_DT_ONE = re.compile(r'(\d+(?:[.,]\d+)?)')


def parse_doubling_hours(text):
    """A typed doubling time in hours: '24 h', '~36 hours', '20-24h', '1.5 days'. None if unreadable."""
    if not text:
        return None
    s = str(text).lower()
    m = _DT_RANGE.search(s)
    if m:
        v = (float(m.group(1).replace(',', '.')) + float(m.group(2).replace(',', '.'))) / 2
    else:
        m = _DT_ONE.search(s)
        if not m:
            return None
        v = float(m.group(1).replace(',', '.'))
    if re.search(r'\bd(ay|ays)?\b', s):
        v *= 24
    elif re.search(r'\bmin', s):
        v /= 60
    return v if 1 <= v <= 24 * 30 else None


def _logit_rate(points):
    """Growth rate per hour from confluency points via the logistic model (logit is linear in time)."""
    pts = [(t, c / 100) for t, c in points if 0 < c < 100]
    if len(pts) < 2:
        return None
    n = len(pts)
    xs = [p[0] for p in pts]
    ys = [math.log(p[1] / (1 - p[1])) for p in pts]
    mx, my = sum(xs) / n, sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    if sxx == 0:
        return None
    slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sxx
    return slope if slope > 0 else None


def _grow_count(n, hours, td):
    return n * 2 ** (hours / td)


def _grow_confluency(c, hours, rate):
    """Logistic growth towards 100 %: fast while sparse, slowing as the flask fills."""
    c = min(max(c, 0.5), 99.5)
    return 100 / (1 + (100 / c - 1) * math.exp(-rate * hours))


def _hours_to_confluency(c, target, rate):
    if c >= target or not rate:
        return 0.0
    c = max(c, 0.5)
    return math.log((100 / c - 1) / (100 / target - 1)) / rate


def culture_forecast(culture, fallback=None, now=None, target_confluency=80):
    """Predicted growth for one culture, set against what was actually seen.

    fallback: (hours, source) to use when this culture has too few counts of its own, e.g. the
    median doubling time of the line's other cultures, or the doubling time recorded on the line.

    Returns dict with the doubling time used, the real points, the prediction made for each
    observation from the one before it (so you can see how close the forecast was), a forecast
    line from the last observation to the next planned one (or 48 h ahead), and when the flask
    should reach target_confluency.
    """
    now = now or datetime.utcnow()
    start = culture.start_date
    pts = culture_series(culture)
    counts = [(p['t'], p['count']) for p in pts if p['count']]
    confs = [(p['t'], p['confluency']) for p in pts if p['confluency'] is not None]

    own = doubling_time(counts)
    if own:
        td, source = own['hours'], 'this culture'
    elif fallback and fallback[0]:
        td, source = fallback
    else:
        td, source = None, None

    conf_rate = _logit_rate(confs)
    conf_source = 'this culture' if conf_rate else source
    if not conf_rate and td:
        conf_rate = math.log(2) / td

    # Prediction for each observation from the point before it, using only what was known then
    checks = []
    for metric, series in (('count', counts), ('confluency', confs)):
        for k in range(1, len(series)):
            if metric == 'count':
                known = doubling_time(series[:k])
                rate_td = known['hours'] if known else (fallback[0] if fallback and fallback[0] else None)
                if not rate_td:
                    continue
                pred = _grow_count(series[k - 1][1], series[k][0] - series[k - 1][0], rate_td)
            else:
                r = _logit_rate(series[:k]) or (math.log(2) / fallback[0] if fallback and fallback[0] else None)
                if not r:
                    continue
                pred = _grow_confluency(series[k - 1][1], series[k][0] - series[k - 1][0], r)
            real = series[k][1]
            checks.append(dict(metric=metric, t=series[k][0], predicted=pred, real=real,
                               error=(real - pred) / pred * 100 if pred else None))

    next_obs = getattr(culture, 'next_observation', None)
    t_now = max((now - start).total_seconds() / 3600, 0)
    t_next = (next_obs - start).total_seconds() / 3600 if next_obs else None
    last_t = max([p['t'] for p in pts], default=0.0)
    horizon = max(t_next or 0, last_t + 48, t_now)

    def line(series, step):
        if not series:
            return []
        t0, v0 = series[-1]
        out, t = [], t0
        while t < horizon:
            out.append({'x': round(t, 2), 'y': step(v0, t - t0)})
            t += max((horizon - t0) / 24, 1)
        out.append({'x': round(horizon, 2), 'y': step(v0, horizon - t0)})
        return out

    count_line = line(counts, lambda v, h: _grow_count(v, h, td)) if td and counts else []
    conf_line = line(confs, lambda v, h: _grow_confluency(v, h, conf_rate)) if conf_rate and confs else []

    at_next = None
    if t_next is not None:
        at_next = dict(
            date=next_obs, t=t_next, overdue=next_obs < now,
            count=_grow_count(counts[-1][1], t_next - counts[-1][0], td) if td and counts and t_next >= counts[-1][0] else None,
            confluency=_grow_confluency(confs[-1][1], t_next - confs[-1][0], conf_rate)
            if conf_rate and confs and t_next >= confs[-1][0] else None)

    reach = None
    if conf_rate and confs:
        t0, c0 = confs[-1]
        h = _hours_to_confluency(c0, target_confluency, conf_rate)
        reach = dict(target=target_confluency, date=start + timedelta(hours=t0 + h), already=c0 >= target_confluency)

    return dict(points=pts, doubling=td, source=source, own=own, conf_rate=conf_rate, conf_source=conf_source,
                checks=checks, count_line=count_line, conf_line=conf_line, at_next=at_next, reach=reach,
                t_now=t_now, last_t=last_t,
                has_counts=bool(counts), has_confluency=bool(confs),
                has_viability=any(p['viability'] is not None for p in pts))


def suggest_next_observation(culture, forecast, now=None):
    """A sensible time for the next look: when the flask nears target confluency, kept between 12 h and 3 days
    from now; one day ahead when there is nothing to go on."""
    now = now or datetime.utcnow()
    reach = forecast.get('reach') if forecast else None
    if reach and not reach['already']:
        when = min(max(reach['date'], now + timedelta(hours=12)), now + timedelta(days=3))
    else:
        when = now + timedelta(days=1)
    return when.replace(minute=0, second=0, microsecond=0)


def forecast_chart(forecast):
    """JSON for the culture page's chart."""
    p = forecast['points']
    at = forecast['at_next']
    return dict(
        count=[{'x': x['t'], 'y': x['count']} for x in p if x['count']],
        confluency=[{'x': x['t'], 'y': x['confluency']} for x in p if x['confluency'] is not None],
        viability=[{'x': x['t'], 'y': x['viability']} for x in p if x['viability'] is not None],
        count_pred=[{'x': c['t'], 'y': c['predicted']} for c in forecast['checks'] if c['metric'] == 'count'],
        confluency_pred=[{'x': c['t'], 'y': c['predicted']} for c in forecast['checks'] if c['metric'] == 'confluency'],
        count_line=forecast['count_line'], confluency_line=forecast['conf_line'],
        next=dict(x=at['t'], count=at['count'], confluency=at['confluency'],
                  label=f"{at['date']:%d %b %H:%M}") if at else None,
        now=forecast['t_now'],
    )
