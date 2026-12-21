"""Shared helpers: access checks, stock maths, parsing and CSV responses."""
import csv
import io
import os
import re
from datetime import datetime, timedelta
from urllib.parse import urlparse

from flask import current_app, make_response, url_for
from flask_login import current_user

from core.db import db
from models import (User, CellLine, StorageLocation, StorageBox, StoragePlace, Batch, UsageLog, Document, Permission, UserPermission,
                    Workspace, WorkspaceMember, Role)

LOW_STOCK_THRESHOLD = 3
HIGH_PASSAGE = 30            # passages above this drift phenotypically for most lines
MYCO_RETEST_DAYS = 90        # common lab SOP: mycoplasma test every ~3 months
BOX_ROWS = 'ABCDEFGHI'       # rows of a standard 9 × 9 cryobox
BOX_COLS = 9


def is_safe_redirect(target):
    """Only allow relative redirects to this site (prevents open redirects)."""
    if not target:
        return False
    # Browsers treat '\\' like '/', so '/\\evil.com' would leave the site; control characters are stripped by browsers too
    if '\\' in target or any(ord(c) < 32 for c in target):
        return False
    parsed = urlparse(target)
    return not parsed.scheme and not parsed.netloc and target.startswith('/') and not target.startswith('//')


def external_url(endpoint, **values):
    """An absolute link for emails and printed QR codes. Built from APP_BASE_URL when it is set, never from the
    request's Host header, which the sender of the request chooses: otherwise an attacker could make the app
    email real users a link to their own site (host header poisoning)."""
    base = current_app.config.get('APP_BASE_URL')
    if base:
        return base.rstrip('/') + url_for(endpoint, **values)
    return url_for(endpoint, _external=True, **values)


def documents_folder():
    """Documents live in their own sub-folder, apart from the public profile photos."""
    folder = os.path.join(current_app.config['UPLOAD_FOLDER'], 'documents')
    os.makedirs(folder, exist_ok=True)
    return folder


def document_path(name):
    """Where a stored document file is: the documents folder, or the shared upload folder for
    files uploaded before documents had their own folder."""
    name = os.path.basename(name or '')
    new = os.path.join(documents_folder(), name)
    legacy = os.path.join(current_app.config['UPLOAD_FOLDER'], name)
    return legacy if not os.path.exists(new) and os.path.exists(legacy) else new


def workspace_user_ids_for(user):
    """IDs of everyone whose lines the user sees on the dashboard, lists, search, freezer map and exports:
    the user, the lab admin and every member of their lab (see lab_user_ids)."""
    return list(lab_user_ids(user.id))


def my_lab(user):
    """The lab (team workspace) a user works in: the one they were added to, else the one they run. None if
    they have no team yet. Suspended or deleted labs don't count."""
    joined = Workspace.query.join(WorkspaceMember, WorkspaceMember.workspace_id == Workspace.id).filter(
        WorkspaceMember.user_id == user.id, Workspace.owner_id != user.id, Workspace.is_active.is_(True)
    ).order_by(WorkspaceMember.joined_at.desc(), Workspace.id.desc()).first()
    if joined:
        return joined
    return Workspace.query.filter(Workspace.owner_id == user.id, Workspace.is_active.is_(True)) \
        .order_by(Workspace.id).first()


def can_view_cell_line(cell_line):
    """The line's owner, or anyone in the same lab."""
    if cell_line.user_id == current_user.id:
        return True
    # Everyone in a lab sees every line of that lab: the admin's and every member's
    return cell_line.user_id in lab_user_ids(current_user.id)


def has_workspace_permission_on(cell_line, permission_name, roles=None):
    """True if the current user is a member of a workspace owned by the cell line's owner and has this
    permission enabled there. Per-member permissions are set by the workspace admin, so they decide;
    `roles` optionally narrows the check to members holding one of those roles."""
    q = db.session.query(UserPermission.id).join(Permission).join(
        WorkspaceMember, (WorkspaceMember.workspace_id == UserPermission.workspace_id) &
                         (WorkspaceMember.user_id == UserPermission.user_id)
    ).join(Workspace, Workspace.id == UserPermission.workspace_id).filter(
        UserPermission.user_id == current_user.id,
        UserPermission.is_enabled.is_(True),
        Permission.name == permission_name,
        Workspace.owner_id == cell_line.user_id,
        Workspace.is_active.is_(True),               # a suspended lab grants nothing
    )
    if roles:
        q = q.join(Role, Role.id == WorkspaceMember.role_id).filter(Role.name.in_(roles))
    return q.first() is not None


def can_delete_cell_line(cell_line):
    """Deleting a whole line: its owner, or a workspace member the admin allowed to delete lines."""
    return cell_line is not None and (cell_line.user_id == current_user.id or
                                      has_workspace_permission_on(cell_line, 'delete_cell_line'))


def can_act(cell_line, permission_name):
    """Owner of the line, or a workspace admin/member granted this permission in the owner's workspace."""
    if cell_line is None:
        return False
    return cell_line.user_id == current_user.id or has_workspace_permission_on(cell_line, permission_name)


def cell_line_permissions(cell_line):
    """Everything the detail page needs to decide which buttons to show."""
    names = ['edit_cell_line', 'delete_cell_line', 'create_storage', 'edit_storage', 'delete_storage',
             'create_batch', 'edit_batch', 'delete_batch', 'create_usage_log', 'edit_usage_log',
             'delete_usage_log', 'upload_document', 'delete_document']
    if cell_line.user_id == current_user.id:
        return {n: True for n in names}
    return {n: has_workspace_permission_on(cell_line, n) for n in names}


def vial_totals(cell_line_ids):
    """{cell_line_id: total vials} in one query."""
    if not cell_line_ids:
        return {}
    rows = db.session.query(Batch.cell_line_id, db.func.coalesce(db.func.sum(Batch.vial_count), 0)) \
        .filter(Batch.cell_line_id.in_(cell_line_ids)).group_by(Batch.cell_line_id).all()
    return {cid: int(total) for cid, total in rows}


def usage_totals(cell_line_ids):
    """{cell_line_id: total vials used} in one query."""
    if not cell_line_ids:
        return {}
    rows = db.session.query(UsageLog.cell_line_id, db.func.coalesce(db.func.sum(UsageLog.vials_used), 0)) \
        .filter(UsageLog.cell_line_id.in_(cell_line_ids)).group_by(UsageLog.cell_line_id).all()
    return {cid: int(total) for cid, total in rows}


def deduct_vials(cell_line_id, count):
    """Deduct vials from batches, oldest cryopreservation first."""
    batches = Batch.query.filter_by(cell_line_id=cell_line_id) \
        .order_by(Batch.cryopreservation_date.asc().nullslast(), Batch.date_added, Batch.id).all()
    for batch in batches:
        if count <= 0:
            break
        taken = min(batch.vial_count, count)
        batch.vial_count -= taken
        count -= taken


def parse_rack_box(rack_shelf_box):
    """'Rack 1, Box 2' -> ('1', '2'); missing parts become ''."""
    parts = (rack_shelf_box or '').split(',')
    rack = parts[0].strip().replace('Rack ', '') if parts and 'Rack' in parts[0] else ''
    box = parts[1].strip().replace('Box ', '') if len(parts) > 1 and 'Box' in parts[1] else ''
    return rack, box


def csv_safe(value):
    """Stop spreadsheet apps from running text that starts like a formula (CSV injection)."""
    if isinstance(value, str) and value[:1] in ('=', '+', '-', '@', '\t', '\r'):
        return "'" + value
    return value


def csv_response(rows, filename):
    buf = io.StringIO()
    csv.writer(buf).writerows([[csv_safe(v) for v in row] for row in rows])
    response = make_response(buf.getvalue())
    response.headers['Content-Disposition'] = f'attachment; filename={filename}'
    response.headers['Content-Type'] = 'text/csv; charset=utf-8'
    return response


def normalize_position(pos, rows=None, cols=None):
    """' a3 ' -> 'A3'; 'b-12' -> 'B12'. Returns None if it is not a grid position, or (when a box size
    is given) if it falls outside a box of rows × cols."""
    m = re.fullmatch(r'\s*([A-Za-z])\s*-?\s*(\d{1,2})\s*', str(pos or ''))
    if not m:
        return None
    row, col = m.group(1).upper(), int(m.group(2))
    if col < 1 or (rows and ord(row) - 64 > rows) or (cols and col > cols):
        return None
    return f"{row}{col}"


# ── box sizes ──────────────────────────────────────────────────────────────
DEFAULT_BOX = (9, 9)
MAX_BOX_ROWS, MAX_BOX_COLS = 26, 24
BOX_PRESETS = (                       # (rows, cols, what labs call it)
    (9, 9, 'Standard 2″ box'),
    (10, 10, '2″ box, 1.5 mL tubes'),
    (8, 12, 'Rack format (96)'),
    (7, 7, '2″ box, large vials'),
    (5, 5, '3″ tall box'),
    (4, 4, 'Large tubes'),
)


def box_key(room, freezer, rsb):
    return '|'.join((x or '').strip().lower() for x in (room, freezer, rsb))


def row_labels(rows):
    return ''.join(chr(65 + i) for i in range(rows))


def box_size_label(rows, cols):
    return f'{rows} × {cols}'


def clean_box_size(rows, cols):
    """Parse a requested size. Returns ((rows, cols), None) or (None, error message)."""
    try:
        rows, cols = int(rows), int(cols)
    except (TypeError, ValueError):
        return None, 'Enter the number of rows and columns.'
    if not (1 <= rows <= MAX_BOX_ROWS and 1 <= cols <= MAX_BOX_COLS):
        return None, f'A box can have 1–{MAX_BOX_ROWS} rows and 1–{MAX_BOX_COLS} columns.'
    return (rows, cols), None


def box_sizes(owner_id):
    """{box_key: (rows, cols)} for every box this owner has given a size."""
    return {box_key(b.room_number, b.freezer_name, b.rack_shelf_box): (b.rows, b.cols)
            for b in StorageBox.query.filter_by(user_id=owner_id).all()}


def find_box(owner_id, room, freezer, rsb):
    return StorageBox.query.filter(
        StorageBox.user_id == owner_id,
        db.func.lower(StorageBox.room_number) == (room or '').strip().lower(),
        db.func.lower(StorageBox.freezer_name) == (freezer or '').strip().lower(),
        db.func.lower(StorageBox.rack_shelf_box) == (rsb or '').strip().lower()).first()


# ── saved storage places (rooms, freezers, racks) ─────────────────────────
PLACE_KINDS = ('room', 'freezer', 'rack')
PLACE_LIMITS = dict(room=50, freezer=100, rack=30, box=30)


def split_rsb(rsb):
    """'Rack C, Box 3' -> ('C', '3'); anything else -> ('', '')."""
    m = re.fullmatch(r'\s*Rack\s+(.+?)\s*,\s*Box\s+(.+?)\s*', rsb or '')
    return (m.group(1), m.group(2)) if m else ('', '')


def _low(*parts):
    return tuple((p or '').strip().lower() for p in parts)


def storage_tree(owner_id):
    """Everything the storage dropdowns offer: saved places, plus every room / freezer / rack / box already in use.

    {'rooms': [name], 'freezers': [{room, name}], 'racks': [{room, freezer, name}],
     'boxes': [{room, freezer, rack, box, rsb, rows, cols, used}], 'saved': {kind: [(...key...)]}}
    """
    rooms, freezers, racks, boxes, saved = {}, {}, {}, {}, set()

    def add(room, freezer=None, rack=None):
        room = (room or '').strip()
        if not room:
            return
        rooms.setdefault(_low(room), room)
        if freezer and freezer.strip():
            freezers.setdefault(_low(room, freezer), dict(room=room, name=freezer.strip()))
            if rack and rack.strip():
                racks.setdefault(_low(room, freezer, rack), dict(room=room, freezer=freezer.strip(), name=rack.strip()))

    for p in StoragePlace.query.filter_by(user_id=owner_id).order_by(StoragePlace.name).all():
        if p.kind == 'room':
            add(p.name); saved.add(('room',) + _low(p.name))
        elif p.kind == 'freezer':
            add(p.room, p.name); saved.add(('freezer',) + _low(p.room, p.name))
        elif p.kind == 'rack':
            add(p.room, p.freezer, p.name); saved.add(('rack',) + _low(p.room, p.freezer, p.name))

    used = {}
    for loc in StorageLocation.query.filter_by(user_id=owner_id).with_entities(
            StorageLocation.room_number, StorageLocation.freezer_name, StorageLocation.rack_shelf_box).all():
        k = box_key(*loc)
        used[k] = used.get(k, 0) + 1
        rack, _ = split_rsb(loc[2])
        add(loc[0], loc[1], rack)
        if k not in boxes:
            boxes[k] = (loc[0], loc[1], loc[2], DEFAULT_BOX)
    for b in StorageBox.query.filter_by(user_id=owner_id).all():
        rack, _ = split_rsb(b.rack_shelf_box)
        add(b.room_number, b.freezer_name, rack)
        boxes[box_key(b.room_number, b.freezer_name, b.rack_shelf_box)] = (b.room_number, b.freezer_name, b.rack_shelf_box, (b.rows, b.cols))

    box_list = []
    for k, (room, freezer, rsb, (rows, cols)) in boxes.items():
        rack, box = split_rsb(rsb)
        if rack and box:
            box_list.append(dict(room=room, freezer=freezer, rack=rack, box=box, rsb=rsb, rows=rows, cols=cols, used=used.get(k, 0)))
    nat = lambda s: [int(t) if t.isdigit() else t.lower() for t in re.split(r'(\d+)', s or '')]
    return dict(
        rooms=sorted(rooms.values(), key=nat),
        freezers=sorted(freezers.values(), key=lambda f: (f['room'].lower(), nat(f['name']))),
        racks=sorted(racks.values(), key=lambda r: (r['room'].lower(), r['freezer'].lower(), nat(r['name']))),
        boxes=sorted(box_list, key=lambda b: (b['room'].lower(), b['freezer'].lower(), nat(b['rack']), nat(b['box']))),
        saved=sorted('|'.join(s) for s in saved),
    )


def _place_key(p):
    if p.kind == 'room':
        return ('room',) + _low(p.name)
    if p.kind == 'freezer':
        return ('freezer',) + _low(p.room, p.name)
    return ('rack',) + _low(p.room, p.freezer, p.name)


def remember_places(owner_id, room, freezer=None, rsb=None):
    """Save the room, freezer and rack of a box so they are offered next time (adds to the session, no commit)."""
    room, freezer = (room or '').strip()[:50], (freezer or '').strip()[:100]
    rack = split_rsb(rsb)[0][:30] if rsb else ''
    if not room:
        return
    have = {_place_key(p) for p in StoragePlace.query.filter_by(user_id=owner_id).all()}
    have |= {_place_key(o) for o in db.session.new if isinstance(o, StoragePlace) and o.user_id == owner_id}
    if ('room',) + _low(room) not in have:
        db.session.add(StoragePlace(user_id=owner_id, kind='room', name=room))
    if freezer and ('freezer',) + _low(room, freezer) not in have:
        db.session.add(StoragePlace(user_id=owner_id, kind='freezer', name=freezer, room=room))
    if freezer and rack and ('rack',) + _low(room, freezer, rack) not in have:
        db.session.add(StoragePlace(user_id=owner_id, kind='rack', name=rack, room=room, freezer=freezer))


def place_in_use(owner_id, kind, room, freezer=None, rack=None):
    """Is any box or vial stored in this room / freezer / rack?"""
    for model, r_col, f_col, rsb_col in ((StorageLocation, StorageLocation.room_number, StorageLocation.freezer_name, StorageLocation.rack_shelf_box),
                                         (StorageBox, StorageBox.room_number, StorageBox.freezer_name, StorageBox.rack_shelf_box)):
        q = model.query.filter(model.user_id == owner_id, db.func.lower(r_col) == (room or '').strip().lower())
        if kind in ('freezer', 'rack'):
            q = q.filter(db.func.lower(f_col) == (freezer or '').strip().lower())
        if kind == 'rack':
            q = q.filter(db.func.lower(rsb_col).like(f"rack {(rack or '').strip().lower()},%"))
        if q.first():
            return True
    return False


def box_size_of(owner_id, room, freezer, rsb):
    b = find_box(owner_id, room, freezer, rsb)
    return (b.rows, b.cols) if b else DEFAULT_BOX


def lab_user_ids(user_id):
    """Everyone whose vials share freezers with this user's: the user, plus the owner and members of every
    active workspace the user owns or belongs to."""
    owned = db.session.query(Workspace.id).filter(Workspace.owner_id == user_id, Workspace.is_active.is_(True))
    joined = db.session.query(WorkspaceMember.workspace_id).join(Workspace, Workspace.id == WorkspaceMember.workspace_id) \
        .filter(WorkspaceMember.user_id == user_id, Workspace.is_active.is_(True))
    ws_ids = {w for (w,) in owned} | {w for (w,) in joined}
    ids = {user_id}
    if ws_ids:
        ids |= {o for (o,) in db.session.query(Workspace.owner_id).filter(Workspace.id.in_(ws_ids))}
        ids |= {u for (u,) in db.session.query(WorkspaceMember.user_id).filter(WorkspaceMember.workspace_id.in_(ws_ids))}
    return ids


def position_taken(user_id, room, freezer, rack_shelf_box, vial_position, exclude_id=None):
    """Is this exact box slot already holding a vial? A lab shares its freezers, so the vials of everyone in
    the user's lab count, not only the user's own."""
    q = StorageLocation.query.filter(
        StorageLocation.user_id.in_(lab_user_ids(user_id)),
        db.func.lower(StorageLocation.room_number) == (room or '').strip().lower(),
        db.func.lower(StorageLocation.freezer_name) == (freezer or '').strip().lower(),
        db.func.lower(StorageLocation.rack_shelf_box) == (rack_shelf_box or '').strip().lower(),
        db.func.upper(StorageLocation.vial_position) == (vial_position or '').strip().upper(),
    )
    if exclude_id:
        q = q.filter(StorageLocation.id != exclude_id)
    return q.first()


def last_myco_tests(cell_line_ids):
    """{cell_line_id: datetime of latest mycoplasma document}."""
    if not cell_line_ids:
        return {}
    rows = db.session.query(Document.cell_line_id, db.func.max(Document.upload_date)) \
        .filter(Document.cell_line_id.in_(cell_line_ids), Document.document_type == 'mycoplasma') \
        .group_by(Document.cell_line_id).all()
    return dict(rows)


def attention_items(cell_lines, stock):
    """Things a lab manager should act on, most urgent first."""
    now = datetime.utcnow()
    myco = last_myco_tests([cl.id for cl in cell_lines])
    items = []
    for cl in cell_lines:
        if cl.contamination_status == 'positive':
            items.append(dict(level='bad', cell_line=cl, text='Mycoplasma positive — quarantine and discard or treat'))
        vials = stock.get(cl.id, 0)
        if vials == 0:
            items.append(dict(level='bad', cell_line=cl, text='Out of stock — no vials left in any batch'))
        elif vials < LOW_STOCK_THRESHOLD:
            items.append(dict(level='warn', cell_line=cl, text=f'Only {vials} vial{"s" if vials != 1 else ""} left — bank more'))
        last = myco.get(cl.id)
        if cl.contamination_status != 'positive' and (last is None or now - last > timedelta(days=MYCO_RETEST_DAYS)):
            when = f'last test {last:%d %b %Y}' if last else 'no test on file'
            items.append(dict(level='warn', cell_line=cl, text=f'Mycoplasma test due ({when})'))
        if cl.passage_number and cl.passage_number > HIGH_PASSAGE:
            items.append(dict(level='idle', cell_line=cl, text=f'High passage (P{cl.passage_number}) — consider thawing an earlier stock'))
    order = {'bad': 0, 'warn': 1, 'idle': 2}
    return sorted(items, key=lambda i: order[i['level']])


# ---------------------------------------------------------------------------
# Cell line "health check": plain-language status for the detail page
# ---------------------------------------------------------------------------

def _ago(days):
    if days <= 0:
        return 'today'
    if days == 1:
        return 'yesterday'
    if days < 60:
        return f'{days} days ago'
    return f'{days // 30} months ago'


def _span(days):
    if days < 14:
        return f'{days} days'
    if days < 70:
        return f'{round(days / 7)} weeks'
    return f'{round(days / 30)} months'


def cell_line_health(cell_line, batches, usage_logs, documents, stock, now=None):
    """Turn the raw record into checks a user can act on.

    Returns {'verdict': (status, headline, advice), 'checks': [...], 'last_used': datetime|None,
             'used_90d': int, 'runway_days': int|None}
    Each check is {'key', 'label', 'status' (ok|warn|bad|idle), 'value', 'hint'}.
    """
    now = now or datetime.utcnow()
    checks = []

    # 1. Stock, with a runway estimate from the last 90 days of use
    since = now - timedelta(days=90)
    used_90d = sum(l.vials_used or 0 for l in usage_logs if l.date and l.date >= since)
    runway = round(stock / (used_90d / 90)) if used_90d and stock else None
    n_batches = len([b for b in batches if (b.vial_count or 0) > 0])
    if stock <= 0:
        checks.append(dict(key='stock', label='Stock', status='bad', value='Out of stock',
                           hint='No vials left in any batch. Thaw from a backup or order a new vial.'))
    elif stock < LOW_STOCK_THRESHOLD:
        checks.append(dict(key='stock', label='Stock', status='warn', value=f'{stock} vial{"s" if stock != 1 else ""} left',
                           hint='Running low. Freeze down a new batch before the last vial is used.'))
    else:
        hint = f'Across {n_batches} batch{"es" if n_batches != 1 else ""}.'
        if runway is not None:
            hint += f' At your recent pace this lasts about {_span(runway)}.'
        checks.append(dict(key='stock', label='Stock', status='warn' if runway is not None and runway < 30 else 'ok',
                           value=f'{stock} vials', hint=hint))

    # 2. Mycoplasma: recorded status plus age of the latest report
    myco_docs = [d for d in documents if d.document_type == 'mycoplasma' and d.upload_date]
    last_myco = max((d.upload_date for d in myco_docs), default=None)
    status = cell_line.contamination_status
    if status == 'positive':
        checks.append(dict(key='myco', label='Mycoplasma', status='bad', value='Positive',
                           hint='Quarantine this line. Do not use it for experiments until treated and retested.'))
    elif last_myco is None:
        checks.append(dict(key='myco', label='Mycoplasma', status='warn',
                           value='Negative, no report' if status == 'negative' else 'Not tested',
                           hint='Upload a test report so the result can be verified.'))
    else:
        age = (now - last_myco).days
        due_in = MYCO_RETEST_DAYS - age
        if due_in < 0:
            checks.append(dict(key='myco', label='Mycoplasma', status='warn', value=f'Tested {_ago(age)}',
                               hint=f'Retest overdue by {-due_in} days (lab routine is every {MYCO_RETEST_DAYS} days).'))
        else:
            label = 'Negative' if status == 'negative' else 'Report on file'
            checks.append(dict(key='myco', label='Mycoplasma', status='ok' if status == 'negative' else 'warn',
                               value=label, hint=f'Tested {_ago(age)}. Next test due in {due_in} days.'))

    # 3. Identity: STR authentication report
    str_docs = [d.upload_date for d in documents if d.document_type == 'str_auth' and d.upload_date]
    if str_docs:
        checks.append(dict(key='str', label='Authentication', status='ok', value='STR verified',
                           hint=f'Report uploaded {_ago((now - max(str_docs)).days)}.'))
    else:
        checks.append(dict(key='str', label='Authentication', status='idle', value='Not verified',
                           hint='No STR profile on file. Most journals ask for one.'))

    # 4. Passage number
    p = cell_line.passage_number or 0
    if p > HIGH_PASSAGE:
        checks.append(dict(key='passage', label='Passage', status='warn', value=f'P{p}',
                           hint=f'Above P{HIGH_PASSAGE}: cells may have drifted. Prefer a lower-passage stock.'))
    else:
        checks.append(dict(key='passage', label='Passage', status='ok', value=f'P{p}',
                           hint=f'Within the usual working range (up to P{HIGH_PASSAGE}).'))

    states = {c['status'] for c in checks}
    if 'bad' in states:
        bad = [c for c in checks if c['status'] == 'bad']
        verdict = ('bad', 'Not ready to use', bad[0]['hint'])
    elif 'warn' in states:
        n = sum(1 for c in checks if c['status'] == 'warn')
        verdict = ('warn', 'Usable, with caveats', f'{n} item{"s" if n != 1 else ""} below need{"" if n != 1 else "s"} a look.')
    else:
        verdict = ('ok', 'Ready to use', 'Stock, testing and passage are all in order.')

    last_used = max((l.date for l in usage_logs if l.date), default=None)
    return dict(verdict=verdict, checks=checks, last_used=last_used, used_90d=used_90d, runway_days=runway)


def boxes_for(locations, owner_id):
    """Group a line's positions by box and include every other occupied slot in those boxes.

    Returns a list of {'room','freezer','box','rows','cols','mine': set(pos), 'others': set(pos), 'loose': [pos]}.
    """
    groups = {}
    sizes = box_sizes(owner_id) if locations else {}
    for loc in locations:
        key = (loc.room_number, loc.freezer_name, loc.rack_shelf_box)
        if key not in groups:
            rows, cols = sizes.get(box_key(*key), DEFAULT_BOX)
            groups[key] = dict(room=key[0], freezer=key[1], box=key[2], rows=rows, cols=cols, row_labels=row_labels(rows),
                               mine=set(), others=set(), loose=[], loose_ids=[], ids={})
        g = groups[key]
        pos = normalize_position(loc.vial_position, g['rows'], g['cols'])
        if pos:
            g['mine'].add(pos)
            g['ids'][pos] = loc.id
        else:
            g['loose'].append(loc.vial_position)
            g['loose_ids'].append(loc.id)
    if groups:
        freezers = {k[1] for k in groups}
        mine_ids = {loc.id for loc in locations}
        for loc in StorageLocation.query.filter(StorageLocation.user_id == owner_id,
                                                StorageLocation.freezer_name.in_(freezers)).all():
            key = (loc.room_number, loc.freezer_name, loc.rack_shelf_box)
            if key in groups and loc.id not in mine_ids:
                pos = normalize_position(loc.vial_position, groups[key]['rows'], groups[key]['cols'])
                if pos:
                    groups[key]['others'].add(pos)
    return sorted(groups.values(), key=lambda g: (g['room'] or '', g['freezer'] or '', g['box'] or ''))


def transfer_lines(from_user_id, to_user_id):
    """Hand every cell line of one person to another (a member leaving the lab hands theirs to the lab admin):
    the lines with their batches, freezer positions and cultures. Who logged usage, uploaded documents or
    made observations stays as it was. The boxes and places those vials sit in are copied over so the new
    owner's freezer map shows them at the right size. Adds to the session, no commit. Returns the lines."""
    from models import Culture
    lines = CellLine.query.filter_by(user_id=from_user_id).all()
    ids = [cl.id for cl in lines]
    if not ids:
        return []
    for cl in lines:
        cl.user_id = to_user_id
    Batch.query.filter(Batch.cell_line_id.in_(ids)).update({Batch.user_id: to_user_id}, synchronize_session=False)
    Culture.query.filter(Culture.cell_line_id.in_(ids)).update({Culture.user_id: to_user_id}, synchronize_session=False)
    locs = StorageLocation.query.filter(StorageLocation.cell_line_id.in_(ids)).all()
    for loc in locs:
        loc.user_id = to_user_id
    for room, freezer, rsb in {(l.room_number, l.freezer_name, l.rack_shelf_box) for l in locs}:
        remember_places(to_user_id, room, freezer, rsb)
        theirs = find_box(from_user_id, room, freezer, rsb)
        if theirs and not find_box(to_user_id, room, freezer, rsb):
            db.session.add(StorageBox(room_number=theirs.room_number, freezer_name=theirs.freezer_name,
                                      rack_shelf_box=theirs.rack_shelf_box, rows=theirs.rows, cols=theirs.cols,
                                      user_id=to_user_id))
    return lines
