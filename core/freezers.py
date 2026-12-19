"""Freezer monitoring: which freezers a user can log for, their alarm limits, and their current status."""
import re
from datetime import datetime, timedelta

from flask_login import current_user
from sqlalchemy.exc import IntegrityError

from core.db import db
from core.plans import account_features, feature_blocked
from models import FreezerReading, FreezerUnit, StorageLocation, StoragePlace, User, Workspace, WorkspaceMember

# kind: (label, default "too warm" limit in °C, default lowest LN2 level in %)
KINDS = {
    'm80':    ('−80 °C freezer', -70.0, None),
    'm20':    ('−20 °C freezer', -15.0, None),
    'ln2':    ('Liquid nitrogen tank', -150.0, 30.0),
    'fridge': ('Fridge (+4 °C)', 8.0, None),
    'other':  ('Other', None, None),
}
TEMP_RANGE = (-273.0, 60.0)
LN2_RANGE = {'%': (0.0, 100.0), 'cm': (0.0, 300.0)}


def guess_kind(name):
    n = (name or '').lower()
    if re.search(r'ln2|ln₂|nitrogen|dewar|tank|cryo|vapou?r', n):
        return 'ln2'
    if re.search(r'(^|[^0-9])-?\s?20\b|minus ?20', n):
        return 'm20'
    if re.search(r'fridge|refrigerator|\+\s?4\b|\b4\s?°|cold room', n):
        return 'fridge'
    return 'm80'


def parse_number(text):
    """'-80', '−80 °C', ' 45 %', '32cm' -> float; '' -> None; junk -> ValueError."""
    t = (text or '').strip().replace('−', '-').replace('–', '-').replace(',', '.')
    t = re.sub(r'\s*(°\s*c|°|c|%|cm)\s*$', '', t, flags=re.I).strip()
    if not t:
        return None
    return float(t)


def fmt_temp(v):
    return '—' if v is None else (f'{v:.1f}'.rstrip('0').rstrip('.') + ' °C').replace('-', '−')


def fmt_ln2(v, unit):
    return '—' if v is None else f'{v:.1f}'.rstrip('0').rstrip('.') + (' %' if unit == '%' else ' cm')


# ---------------------------------------------------------------------------
# Which labs and freezers
# ---------------------------------------------------------------------------

def _lab_has_monitoring(owner):
    return 'monitoring' in account_features(owner)


def labs_for(user):
    """Lab owners whose freezers `user` may see and log: their own lab and the workspaces they belong to,
    each only while that lab's plan includes freezer logs."""
    if feature_blocked(user, 'monitoring'):
        return []
    owners = [user]
    rows = db.session.query(Workspace.owner_id).join(WorkspaceMember, WorkspaceMember.workspace_id == Workspace.id) \
        .filter(WorkspaceMember.user_id == user.id, Workspace.owner_id != user.id).distinct()
    ids = [oid for (oid,) in rows]
    if ids:
        owners += User.query.filter(User.id.in_(ids)).order_by(User.username).all()
    return [o for o in owners if _lab_has_monitoring(o)]


def sync_units(owner):
    """Make sure every freezer used in the lab's storage has a FreezerUnit row. Returns the lab's units."""
    # The freezers of the lab this owner runs: theirs and their members' (not those of a lab they joined)
    users = {owner.id} | {uid for (uid,) in db.session.query(WorkspaceMember.user_id)
                          .join(Workspace, Workspace.id == WorkspaceMember.workspace_id)
                          .filter(Workspace.owner_id == owner.id, Workspace.is_active.is_(True))}
    names = {(r, f) for r, f in db.session.query(StorageLocation.room_number, StorageLocation.freezer_name)
             .filter(StorageLocation.user_id.in_(users)).distinct()}
    names |= {(r or '', f) for r, f in db.session.query(StoragePlace.room, StoragePlace.name)
              .filter(StoragePlace.user_id.in_(users), StoragePlace.kind == 'freezer').distinct()}
    units = FreezerUnit.query.filter_by(owner_id=owner.id).all()
    have = {(u.room_number.strip().lower(), u.freezer_name.strip().lower()) for u in units}
    added = False
    for room, name in sorted(names):
        if not name or (room.strip().lower(), name.strip().lower()) in have:
            continue
        kind = guess_kind(name)
        db.session.add(FreezerUnit(owner_id=owner.id, room_number=room.strip(), freezer_name=name.strip(), kind=kind,
                                   temp_max=KINDS[kind][1], ln2_min=KINDS[kind][2]))
        have.add((room.strip().lower(), name.strip().lower()))
        added = True
    if added:
        try:
            db.session.commit()
        except IntegrityError:          # another request added the same freezer a moment ago
            db.session.rollback()
        units = FreezerUnit.query.filter_by(owner_id=owner.id).all()
    return sorted(units, key=lambda u: (u.room_number.lower(), u.freezer_name.lower()))


def can_see_unit(unit, user=None):
    user = user or current_user
    return any(o.id == unit.owner_id for o in labs_for(user))


def can_manage_unit(unit, user=None):
    """Limits, renaming and removal: the lab owner."""
    return (user or current_user).id == unit.owner_id


# ---------------------------------------------------------------------------
# Status
# ---------------------------------------------------------------------------

def check_reading(unit, temperature, ln2_level):
    """Plain-language problems with one reading (empty list = within limits)."""
    problems = []
    if temperature is not None and unit.temp_max is not None and temperature > unit.temp_max:
        problems.append(f'{fmt_temp(temperature)}, warmer than the {fmt_temp(unit.temp_max)} limit')
    if ln2_level is not None and unit.ln2_min is not None and ln2_level < unit.ln2_min:
        problems.append(f'LN2 at {fmt_ln2(ln2_level, unit.ln2_unit)}, below {fmt_ln2(unit.ln2_min, unit.ln2_unit)}')
    return problems


def status(unit, now=None):
    now = now or datetime.utcnow()
    last = unit.readings.first()
    last_temp = unit.readings.filter(FreezerReading.temperature.isnot(None)).first()
    last_ln2 = unit.readings.filter(FreezerReading.ln2_level.isnot(None)).first()
    problems = check_reading(unit, last_temp.temperature if last_temp else None, last_ln2.ln2_level if last_ln2 else None)
    if last is None:
        state, text = 'never', 'No readings yet'
    elif problems:
        state, text = 'alert', '; '.join(problems)
    elif now - last.recorded_at > timedelta(days=unit.check_every_days):
        days = (now - last.recorded_at).days
        state, text = 'overdue', f'Not checked for {days} day{"" if days == 1 else "s"} (every {unit.check_every_days} d)'
    else:
        state, text = 'ok', 'Within limits'
    return dict(state=state, text=text, last=last, temp=last_temp.temperature if last_temp else None,
                ln2=last_ln2.ln2_level if last_ln2 else None)


def alerts_for(user):
    """Freezers needing a look, for the dashboard: out of range first, then overdue checks."""
    items = []
    for owner in labs_for(user):
        for unit in FreezerUnit.query.filter_by(owner_id=owner.id).all():
            st = status(unit)
            if st['state'] in ('alert', 'overdue'):
                items.append(dict(unit=unit, **st))
    return sorted(items, key=lambda i: (i['state'] != 'alert', i['unit'].freezer_name.lower()))
