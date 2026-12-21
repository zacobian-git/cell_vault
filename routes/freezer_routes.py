"""Freezer temperature and liquid-nitrogen level logs."""
from datetime import datetime, timedelta

from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from core.db import db
from core.helpers import external_url
from core.freezers import (KINDS, LN2_RANGE, TEMP_RANGE, can_manage_unit, can_see_unit, check_reading, fmt_ln2, fmt_temp,
                           labs_for, parse_number, status, sync_units)
from core.helpers import csv_response, is_safe_redirect
from core.plans import has_feature, redirect_to_upgrade, requires_feature
from models import FreezerReading, FreezerUnit, User

freezers_bp = Blueprint('freezers', __name__, url_prefix='/freezers')
CHART_DAYS = 90


def _unit_or_404(unit_id):
    unit = db.session.get(FreezerUnit, unit_id)
    if unit is None or not can_see_unit(unit):
        abort(404)
    return unit


def _back(unit):
    nxt = request.form.get('next')
    return redirect(nxt if nxt and is_safe_redirect(nxt) else url_for('freezers.unit', unit_id=unit.id))


@freezers_bp.app_template_filter('temp')
def _temp_filter(v):
    return fmt_temp(v)


@freezers_bp.route('/')
@login_required
def index():
    labs = labs_for(current_user)
    if not labs:
        if not has_feature(current_user, 'monitoring'):
            return redirect_to_upgrade('monitoring')
        # On a plan with logs through a workspace, but no lab of theirs has them: nothing to show
    groups = []
    for owner in labs:
        units = sync_units(owner)
        groups.append(dict(owner=owner, own=owner.id == current_user.id,
                           units=[dict(unit=u, **status(u)) for u in units]))
    counts = {k: sum(1 for g in groups for u in g['units'] if u['state'] == k) for k in ('alert', 'overdue', 'ok', 'never')}
    return render_template('freezers/index.html', title='Freezer logs', groups=groups, counts=counts, kinds=KINDS,
                           now=datetime.utcnow())


@freezers_bp.route('/add', methods=['POST'])
@login_required
def add():
    if not any(o.id == current_user.id for o in labs_for(current_user)):
        return redirect_to_upgrade('monitoring')
    room = (request.form.get('room') or '').strip()[:50]
    name = (request.form.get('name') or '').strip()[:100]
    kind = request.form.get('kind') if request.form.get('kind') in KINDS else 'm80'
    if not name:
        flash('Give the freezer a name, the same one you use for storage positions.', 'warning')
        return redirect(url_for('freezers.index'))
    exists = FreezerUnit.query.filter(FreezerUnit.owner_id == current_user.id,
                                      db.func.lower(FreezerUnit.room_number) == room.lower(),
                                      db.func.lower(FreezerUnit.freezer_name) == name.lower()).first()
    if exists:
        flash(f'{name} is already on the list.', 'info')
        return redirect(url_for('freezers.unit', unit_id=exists.id))
    unit = FreezerUnit(owner_id=current_user.id, room_number=room, freezer_name=name, kind=kind,
                       temp_max=KINDS[kind][1], ln2_min=KINDS[kind][2])
    db.session.add(unit)
    db.session.commit()
    flash(f'{name} added. Log its first reading below.', 'success')
    return redirect(url_for('freezers.unit', unit_id=unit.id))


@freezers_bp.route('/<int:unit_id>')
@login_required
def unit(unit_id):
    unit = _unit_or_404(unit_id)
    since = datetime.utcnow() - timedelta(days=CHART_DAYS)
    recent = unit.readings.filter(FreezerReading.recorded_at >= since).all()
    page = max(request.args.get('page', 1, type=int), 1)
    per = 30
    readings = unit.readings.offset((page - 1) * per).limit(per + 1).all()
    more = len(readings) > per
    readings = readings[:per]
    people = {r.user_id for r in readings if r.user_id}
    chart = dict(
        temp=[dict(x=int(r.recorded_at.timestamp() * 1000), y=r.temperature) for r in reversed(recent) if r.temperature is not None],
        ln2=[dict(x=int(r.recorded_at.timestamp() * 1000), y=r.ln2_level) for r in reversed(recent) if r.ln2_level is not None],
        temp_max=unit.temp_max, ln2_min=unit.ln2_min, ln2_unit=unit.ln2_unit)
    return render_template('freezers/unit.html', title=unit.freezer_name, unit=unit, st=status(unit), kinds=KINDS,
                           readings=readings, page=page, more=more,
                           show_temp=unit.kind != 'ln2' or any(r.temperature is not None for r in readings),
                           show_ln2=unit.kind == 'ln2' or any(r.ln2_level is not None for r in readings), chart=chart, chart_days=CHART_DAYS,
                           users={u.id: u for u in User.query.filter(User.id.in_(people)).all()} if people else {},
                           owner=db.session.get(User, unit.owner_id), can_manage=can_manage_unit(unit),
                           now=datetime.utcnow(), fmt_ln2=fmt_ln2, problems_of=check_reading)


@freezers_bp.route('/<int:unit_id>/log', methods=['POST'])
@login_required
def log(unit_id):
    unit = _unit_or_404(unit_id)
    try:
        temperature = parse_number(request.form.get('temperature'))
        ln2_level = parse_number(request.form.get('ln2_level'))
    except ValueError:
        flash('Readings must be numbers, e.g. -80 or 45.', 'warning')
        return _back(unit)
    if temperature is None and ln2_level is None:
        flash('Enter a temperature or an LN2 level.', 'warning')
        return _back(unit)
    if temperature is not None and not TEMP_RANGE[0] <= temperature <= TEMP_RANGE[1]:
        flash(f'{fmt_temp(temperature)} is not a possible freezer temperature. Check the sign and the number.', 'warning')
        return _back(unit)
    lo, hi = LN2_RANGE[unit.ln2_unit]
    if ln2_level is not None and not lo <= ln2_level <= hi:
        flash(f'The LN2 level must be between {lo:g} and {hi:g} {unit.ln2_unit}.', 'warning')
        return _back(unit)
    when = datetime.utcnow()
    raw_when = request.form.get('recorded_at')
    if raw_when:
        try:
            # The picker gives the reader's local time; the page also sends its UTC offset (minutes, as JS
            # getTimezoneOffset gives it) so the reading is stored in UTC like every other time in the app
            when = datetime.strptime(raw_when, '%Y-%m-%dT%H:%M')
            offset = request.form.get('tz', type=int)
            if offset is not None and -900 <= offset <= 900:
                when += timedelta(minutes=offset)
        except ValueError:
            flash('Use the date picker for the time of the reading.', 'warning')
            return _back(unit)
        if when > datetime.utcnow() + timedelta(days=1):
            flash('That time is in the future.', 'warning')
            return _back(unit)

    before = status(unit)
    reading = FreezerReading(unit=unit, recorded_at=when, temperature=temperature, ln2_level=ln2_level,
                             note=(request.form.get('note') or '').strip()[:200] or None, user_id=current_user.id)
    db.session.add(reading)
    db.session.commit()

    problems = check_reading(unit, temperature, ln2_level)
    if problems:
        flash(f'{unit.freezer_name}: ' + '; '.join(problems) + '. Check the freezer now.', 'danger')
        if before['state'] != 'alert':        # e-mail once when it goes out of range, not on every reading
            _email_alert(unit, problems)
    else:
        flash(f'Logged {unit.freezer_name}: ' + ', '.join(
            x for x in [fmt_temp(temperature) if temperature is not None else None,
                        ('LN2 ' + fmt_ln2(ln2_level, unit.ln2_unit)) if ln2_level is not None else None] if x) + '.', 'success')
    return _back(unit)


def _email_alert(unit, problems):
    owner = db.session.get(User, unit.owner_id)
    if not owner or not owner.email:
        return
    try:
        from core.email_utils import send_templated_email
        who = current_user.full_name or current_user.username
        send_templated_email(
            f'Freezer alert: {unit.freezer_name}', owner.email, f'{unit.freezer_name} is out of range',
            [f'{who} logged a reading for {unit.freezer_name} ({unit.room_number or "no room"}) that is outside its limits:',
             '; '.join(problems) + '.',
             'Check the freezer and move samples if needed. You will get this email again only after a reading '
             'back within limits.'],
            button=('Open freezer log', external_url('freezers.unit', unit_id=unit.id)))
    except Exception as e:      # an alert that cannot be sent must not lose the reading
        current_app.logger.warning('Freezer alert email failed for unit %s: %s', unit.id, e)


@freezers_bp.route('/<int:unit_id>/settings', methods=['POST'])
@login_required
def settings(unit_id):
    unit = _unit_or_404(unit_id)
    if not can_manage_unit(unit):
        flash('Only the lab owner can change alarm limits.', 'warning')
        return _back(unit)
    kind = request.form.get('kind')
    if kind in KINDS:
        unit.kind = kind
    try:
        temp_max = parse_number(request.form.get('temp_max'))
        ln2_min = parse_number(request.form.get('ln2_min'))
    except ValueError:
        flash('Limits must be numbers, e.g. -70 or 30.', 'warning')
        return _back(unit)
    unit_ln2 = request.form.get('ln2_unit') if request.form.get('ln2_unit') in LN2_RANGE else unit.ln2_unit
    if temp_max is not None and not TEMP_RANGE[0] <= temp_max <= TEMP_RANGE[1]:
        flash('The temperature limit is not a possible temperature.', 'warning')
        return _back(unit)
    if ln2_min is not None and not LN2_RANGE[unit_ln2][0] <= ln2_min <= LN2_RANGE[unit_ln2][1]:
        flash('The LN2 limit is outside the possible range.', 'warning')
        return _back(unit)
    every = request.form.get('check_every_days', type=int)
    unit.temp_max, unit.ln2_min, unit.ln2_unit = temp_max, ln2_min, unit_ln2
    if every and 1 <= every <= 90:
        unit.check_every_days = every
    db.session.commit()
    flash('Alarm limits saved.', 'success')
    return _back(unit)


@freezers_bp.route('/<int:unit_id>/delete', methods=['POST'])
@login_required
def delete(unit_id):
    unit = _unit_or_404(unit_id)
    if not can_manage_unit(unit):
        abort(403)
    name = unit.freezer_name
    db.session.delete(unit)
    db.session.commit()
    flash(f'{name} and its readings were removed from the log. It comes back if vials are stored in it.', 'success')
    return redirect(url_for('freezers.index'))


@freezers_bp.route('/reading/<int:reading_id>/delete', methods=['POST'])
@login_required
def delete_reading(reading_id):
    reading = db.session.get(FreezerReading, reading_id)
    if reading is None or not can_see_unit(reading.unit):
        abort(404)
    unit = reading.unit
    if reading.user_id != current_user.id and not can_manage_unit(unit):
        flash('Only the person who logged a reading, or the lab owner, can delete it.', 'warning')
        return _back(unit)
    db.session.delete(reading)
    db.session.commit()
    flash('Reading deleted.', 'success')
    return _back(unit)


def _cell(text):
    """Stop spreadsheet apps from running a note as a formula."""
    return "'" + text if text[:1] in ('=', '+', '-', '@') else text


@freezers_bp.route('/<int:unit_id>/export.csv')
@login_required
@requires_feature('export')
def export(unit_id):
    unit = _unit_or_404(unit_id)
    people = {u.id: (u.full_name or u.username) for u in User.query.filter(
        User.id.in_({r.user_id for r in unit.readings if r.user_id})).all()}
    rows = [['recorded_at_utc', 'room', 'freezer', 'temperature_c', f'ln2_level_{"pct" if unit.ln2_unit == "%" else "cm"}',
             'within_limits', 'logged_by', 'note']]
    for r in unit.readings.all():
        rows.append([r.recorded_at.strftime('%Y-%m-%d %H:%M'), unit.room_number, unit.freezer_name,
                     '' if r.temperature is None else r.temperature, '' if r.ln2_level is None else r.ln2_level,
                     'no' if check_reading(unit, r.temperature, r.ln2_level) else 'yes',
                     people.get(r.user_id, ''), _cell(r.note or '')])
    safe = ''.join(ch if ch.isalnum() or ch in '-_' else '_' for ch in unit.freezer_name)[:40] or 'freezer'
    return csv_response(rows, f'freezer_log_{safe}.csv')
