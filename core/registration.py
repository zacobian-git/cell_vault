"""Cell line inventory form: batches, freezer positions and reports, for registration *and* editing.

The step form posts one request. CellLineForm validates the line itself; this module validates the
inventory part (sent as JSON built by the page) and turns it into a plan of adds / updates / deletes.
`apply_inventory` puts the plan into the session so the caller commits everything at once:
a save either lands completely or not at all.
"""
import json
import os
import uuid
from datetime import datetime, date

from werkzeug.utils import secure_filename

from core.db import db
from core.helpers import (normalize_position, box_key, box_sizes, clean_box_size, row_labels, remember_places,
                          DEFAULT_BOX, MAX_BOX_ROWS, MAX_BOX_COLS, document_path)
from models import StorageLocation, StorageBox, Batch, Document

from core.uploads import DOCUMENT_EXTENSIONS as DOC_EXTENSIONS, document_problem  # noqa: E402
DOC_TYPES = (('mycoplasma', 'Mycoplasma test'), ('str_auth', 'STR authentication'),
             ('certificate', 'Supplier certificate'), ('other', 'Other'))
ALL_INVENTORY_RIGHTS = dict(create_batch=True, edit_batch=True, delete_batch=True, create_storage=True,
                            edit_storage=True, delete_storage=True, upload_document=True, delete_document=True)
MAX_BATCHES, MAX_BOXES = 200, 100


def _date(value):
    value = (value or '').strip()
    if not value:
        return None, None
    try:
        return datetime.strptime(value, '%Y-%m-%d').date(), None
    except ValueError:
        return None, 'invalid date'


def _load_json(form, key):
    try:
        value = json.loads(form.get(key) or '[]')
    except ValueError:
        return []
    return value if isinstance(value, list) else []


# ── data the page needs ───────────────────────────────────────────────────

def occupancy_for(owner_id, exclude_cell_line_id=None):
    """Slots taken by *other* lines, per box, plus suggestions for room / freezer / rack / box fields
    and the size of every box the lab already has ({key: [rows, cols]})."""
    taken, rooms, freezers, racks, boxes = {}, set(), set(), set(), set()
    sizes = {k: list(v) for k, v in box_sizes(owner_id).items()}
    known = {}
    for b in StorageBox.query.filter_by(user_id=owner_id).all():
        rooms.add(b.room_number)
        freezers.add(b.freezer_name)
        known[box_key(b.room_number, b.freezer_name, b.rack_shelf_box)] = dict(
            room=b.room_number, freezer=b.freezer_name, rsb=b.rack_shelf_box, rows=b.rows, cols=b.cols)
    for r in StorageLocation.query.filter_by(user_id=owner_id).all():
        k = box_key(r.room_number, r.freezer_name, r.rack_shelf_box)
        sizes.setdefault(k, list(DEFAULT_BOX))
        known.setdefault(k, dict(room=r.room_number, freezer=r.freezer_name, rsb=r.rack_shelf_box,
                                 rows=DEFAULT_BOX[0], cols=DEFAULT_BOX[1]))
        rooms.add(r.room_number)
        freezers.add(r.freezer_name)
        parts = [p.strip() for p in (r.rack_shelf_box or '').split(',')]
        if len(parts) == 2 and parts[0].startswith('Rack ') and parts[1].startswith('Box '):
            racks.add(parts[0][5:])
            boxes.add(parts[1][4:])
        if r.cell_line_id == exclude_cell_line_id:
            continue
        pos = normalize_position(r.vial_position)
        if pos:
            taken.setdefault(box_key(r.room_number, r.freezer_name, r.rack_shelf_box), {})[pos] = \
                r.cell_line.name if r.cell_line else 'another line'
    return dict(taken=taken, sizes=sizes, rooms=sorted(rooms), freezers=sorted(freezers), racks=sorted(racks), boxes=sorted(boxes),
                known=sorted(known.values(), key=lambda b: (b['freezer'].lower(), b['rsb'].lower())))


def current_inventory(cell_line):
    """The line's batches, boxes and reports in the shape the page edits."""
    if cell_line is None:
        return dict(batches=[dict(id=None, batch_number='', cryopreservation_date='', vial_count='', expansion_details='')],
                    boxes=[], loose=[], documents=[])
    batches = sorted(cell_line.batches, key=lambda b: (b.cryopreservation_date or date.min, b.id), reverse=True)
    boxes, loose = {}, []
    sizes = box_sizes(cell_line.user_id)
    for loc in sorted(cell_line.storage_locations, key=lambda l: (l.freezer_name, l.rack_shelf_box, l.vial_position)):
        key = box_key(loc.room_number, loc.freezer_name, loc.rack_shelf_box)
        rows, cols = sizes.get(key, DEFAULT_BOX)
        pos = normalize_position(loc.vial_position, rows, cols)
        if not pos:
            loose.append(f'{loc.vial_position} ({loc.freezer_name}, {loc.rack_shelf_box})')
            continue
        boxes.setdefault(key, dict(room=loc.room_number, freezer=loc.freezer_name, rsb=loc.rack_shelf_box,
                                   rows=rows, cols=cols, positions=[], existing=True))['positions'].append(pos)
    docs = sorted(cell_line.documents, key=lambda d: d.upload_date or datetime.min, reverse=True)
    return dict(
        batches=[dict(id=b.id, batch_number=b.batch_number, vial_count=b.vial_count, expansion_details=b.expansion_details or '',
                      cryopreservation_date=b.cryopreservation_date.isoformat() if b.cryopreservation_date else '') for b in batches],
        boxes=list(boxes.values()), loose=loose,
        documents=[dict(id=d.id, title=d.title, document_type=d.document_type, user_id=d.user_id,
                        date=d.upload_date.strftime('%d %b %Y') if d.upload_date else '') for d in docs])


# ── validation ────────────────────────────────────────────────────────────

def parse_inventory(form, files, owner_id, user_id, cell_line=None, can=None):
    """Validate the inventory steps. Returns (plan, errors); errors is {'batches'|'positions'|'doc_file'|'doc_type': msg}."""
    can = can or ALL_INVENTORY_RIGHTS
    errors = {}
    plan = dict(batch_add=[], batch_update=[], batch_delete=[], pos_add=[], pos_delete=[], pos_move=[], box_add=[], doc_delete=[], document=None)

    def fail(key, msg):
        errors.setdefault(key, msg)      # keep the first problem per section; it is the one to fix first

    # ── batches ──
    existing = {b.id: b for b in cell_line.batches} if cell_line else {}
    rows = [r for r in _load_json(form, 'batches_json')[:MAX_BATCHES] if isinstance(r, dict)]
    listed, numbers, total_vials = set(), set(), 0
    for i, row in enumerate(rows, 1):
        bid = row.get('id')
        b = existing.get(bid) if isinstance(bid, int) else None
        if bid is not None and b is None:
            fail('batches', f'Batch on row {i} no longer exists. Reload the page.')
            continue
        if b:
            listed.add(b.id)
        number = str(row.get('batch_number') or '').strip()[:50]
        vials_raw = str(row.get('vial_count') if row.get('vial_count') is not None else '').strip()
        if row.get('delete'):
            if b:
                if can.get('delete_batch'):
                    plan['batch_delete'].append(b)
                else:
                    fail('batches', 'You are not allowed to delete batches of this line.')
                    total_vials += b.vial_count or 0
            continue
        if not b and not number and not vials_raw:
            continue                                  # untouched empty row
        label = number or f'row {i}'
        if not number:
            fail('batches', f'Batch on row {i} needs a number or label.')
            continue
        try:
            vials = int(vials_raw)
        except ValueError:
            vials = None
        minimum = 0 if b else 1                       # an existing batch may be used up; a new one has vials
        if vials is None or not minimum <= vials <= 10000:
            fail('batches', f'{label}: enter the number of vials ({minimum} or more).')
            continue
        frozen, bad_date = _date(str(row.get('cryopreservation_date') or ''))
        if bad_date or (frozen and frozen > date.today()):
            fail('batches', f'{label}: the freeze date is invalid or in the future.')
            continue
        if number.lower() in numbers:
            fail('batches', f'Batch number “{number}” is used twice.')
            continue
        numbers.add(number.lower())
        total_vials += vials
        data = dict(batch_number=number, vial_count=vials, cryopreservation_date=frozen,
                    expansion_details=str(row.get('expansion_details') or '').strip() or None)
        if b:
            if any(getattr(b, k) != v for k, v in data.items()):
                if can.get('edit_batch'):
                    plan['batch_update'].append((b, data))
                else:
                    fail('batches', 'You are not allowed to edit batches of this line.')
        elif can.get('create_batch'):
            plan['batch_add'].append(data)
        else:
            fail('batches', 'You are not allowed to add batches to this line.')
    total_vials += sum(b.vial_count or 0 for bid, b in existing.items() if bid not in listed)  # rows not sent stay

    # ── freezer positions: desired set vs stored set ──
    # A box keeps the size it was created with; the page may only choose the size of a brand-new box.
    sizes = box_sizes(owner_id)
    in_use = {box_key(l.room_number, l.freezer_name, l.rack_shelf_box)
              for l in StorageLocation.query.filter_by(user_id=owner_id).all()}
    desired, new_boxes = {}, {}
    for bx in [x for x in _load_json(form, 'positions_json')[:MAX_BOXES] if isinstance(x, dict)]:
        room, freezer, rsb = (str(bx.get(k) or '').strip() for k in ('room', 'freezer', 'rsb'))
        picks = [p for p in (bx.get('positions') or [])[:MAX_BOX_ROWS * MAX_BOX_COLS]]
        if not picks:
            continue
        if not (room and freezer and rsb):
            fail('positions', 'Every box with vials needs a room, freezer, rack and box.')
            continue
        room, freezer, rsb = room[:50], freezer[:100], rsb[:100]
        key = box_key(room, freezer, rsb)
        if key in sizes:
            rows, cols = sizes[key]
        elif key in in_use:
            rows, cols = DEFAULT_BOX                  # older box that never had a size: standard 9 × 9
        else:
            size, bad = clean_box_size(bx.get('rows', DEFAULT_BOX[0]), bx.get('cols', DEFAULT_BOX[1]))
            if bad:
                fail('positions', f'{rsb}: {bad}')
                continue
            rows, cols = size
            new_boxes.setdefault(key, (room, freezer, rsb, rows, cols))
        for p in picks:
            pos = normalize_position(str(p), rows, cols)
            if not pos:
                fail('positions', f'“{p}” is outside {rsb} ({rows} × {cols}: rows A–{row_labels(rows)[-1]}, columns 1–{cols}).')
                continue
            desired[(room.lower(), freezer.lower(), rsb.lower(), pos)] = (room, freezer, rsb, pos)

    stored, loose = {}, 0
    for loc in (cell_line.storage_locations if cell_line else []):
        pos = normalize_position(loc.vial_position, *sizes.get(box_key(loc.room_number, loc.freezer_name, loc.rack_shelf_box), DEFAULT_BOX))
        if pos:
            stored[(loc.room_number.strip().lower(), loc.freezer_name.strip().lower(), loc.rack_shelf_box.strip().lower(), pos)] = loc
        else:
            loose += 1                                # off-grid legacy positions are left as they are
    if 'positions_json' not in form:                  # the request did not touch the freezer at all
        desired = {k: (loc.room_number, loc.freezer_name, loc.rack_shelf_box, k[3]) for k, loc in stored.items()}
    to_add = [v for k, v in desired.items() if k not in stored]
    to_del = [loc for k, loc in stored.items() if k not in desired]
    targets = list(to_add)                            # every slot that will newly hold a vial
    moves = []
    if to_add and to_del and can.get('edit_storage') and not (can.get('create_storage') and can.get('delete_storage')):
        # someone who may move vials but not add/remove them: a removed slot plus a new slot is a move
        n = min(len(to_add), len(to_del))
        moves = list(zip(to_del[:n], to_add[:n]))
        to_add, to_del = to_add[n:], to_del[n:]
    if to_add and not can.get('create_storage'):
        fail('positions', 'You are not allowed to add freezer positions to this line.')
    if to_del and not can.get('delete_storage'):
        fail('positions', 'You are not allowed to remove freezer positions from this line.')
    if targets and 'positions' not in errors:
        clashes = []
        for room, freezer, rsb, pos in targets:
            q = StorageLocation.query.filter(
                StorageLocation.user_id == owner_id,
                db.func.lower(StorageLocation.room_number) == room.lower(),
                db.func.lower(StorageLocation.freezer_name) == freezer.lower(),
                db.func.lower(StorageLocation.rack_shelf_box) == rsb.lower(),
                db.func.upper(StorageLocation.vial_position) == pos)
            if cell_line:
                q = q.filter(StorageLocation.cell_line_id != cell_line.id)
            hit = q.first()
            if hit:
                clashes.append(f'{pos} in {rsb} ({hit.cell_line.name})')
        if clashes:
            fail('positions', 'Already occupied: ' + ', '.join(clashes[:6]) + '.')
        total_positions = len(desired) + loose
        if total_vials == 0:
            fail('positions', 'Add a batch with vials first, then place them in the freezer.')
        elif total_positions > total_vials:
            fail('positions', f'{total_positions} positions but only {total_vials} vials in the batches. '
                              f'Add vials to a batch or pick fewer slots.')
    plan['pos_add'], plan['pos_delete'], plan['pos_move'] = to_add, to_del, moves
    plan['box_add'] = [b for k, b in new_boxes.items() if any(box_key(*a[:3]) == k for a in targets)]

    # ── reports: remove some, upload one ──
    remove_ids = {int(x) for x in _load_json(form, 'doc_delete_json') if str(x).isdigit()}
    for d in (cell_line.documents if cell_line else []):
        if d.id in remove_ids:
            if can.get('delete_document') or d.user_id == user_id:
                plan['doc_delete'].append(d)
            else:
                fail('doc_file', f'You are not allowed to remove “{d.title}”.')
    upload = files.get('doc_file')
    if upload and upload.filename:
        ext = upload.filename.rsplit('.', 1)[-1].lower() if '.' in upload.filename else ''
        doc_type = (form.get('doc_type') or 'other').strip()
        from flask_login import current_user
        from core.plans import has_feature
        if not has_feature(current_user, 'documents'):
            fail('doc_file', 'Storing reports in the document vault is part of the Lab plan. Upgrade to attach files.')
        elif not can.get('upload_document'):
            fail('doc_file', 'You are not allowed to upload reports for this line.')
        elif ext not in DOC_EXTENSIONS:
            fail('doc_file', 'Upload a PDF, image or Word file.')
        elif document_problem(upload):
            fail('doc_file', document_problem(upload))
        elif doc_type not in dict(DOC_TYPES):
            fail('doc_type', 'Pick a report type.')
        else:
            title = (form.get('doc_title') or '').strip() or dict(DOC_TYPES)[doc_type]
            plan['document'] = dict(file=upload, document_type=doc_type, title=title[:100],
                                    description=(form.get('doc_description') or '').strip() or None)
    return plan, errors


def summarize(plan):
    """Short human description of what a plan changes, for the flash message."""
    bits = []
    for key, one, many in (('batch_add', 'batch added', 'batches added'), ('batch_update', 'batch updated', 'batches updated'),
                           ('batch_delete', 'batch removed', 'batches removed'), ('pos_add', 'position added', 'positions added'),
                           ('pos_delete', 'position removed', 'positions removed'), ('pos_move', 'position moved', 'positions moved'), ('box_add', 'box created', 'boxes created'),
                           ('doc_delete', 'report removed', 'reports removed')):
        n = len(plan.get(key) or [])
        if n:
            bits.append(f'{n} {one if n == 1 else many}')
    if plan['document']:
        bits.append('1 report uploaded')
    return ', '.join(bits)


# ── apply ─────────────────────────────────────────────────────────────────

def apply_inventory(cell_line, plan, user_id, upload_folder):
    """Stage the plan in the session. Returns (saved_file, files_to_remove_after_commit)."""
    owner = cell_line.user_id
    for data in plan['batch_add']:
        db.session.add(Batch(cell_line=cell_line, user_id=owner, **data))
    for b, data in plan['batch_update']:
        for k, v in data.items():
            setattr(b, k, v)
    for b in plan['batch_delete']:
        db.session.delete(b)
    for room, freezer, rsb, rows, cols in plan.get('box_add', []):
        db.session.add(StorageBox(user_id=owner, room_number=room, freezer_name=freezer, rack_shelf_box=rsb, rows=rows, cols=cols))
    for room, freezer, rsb, pos in plan['pos_add']:
        db.session.add(StorageLocation(cell_line=cell_line, user_id=owner, room_number=room, freezer_name=freezer,
                                       rack_shelf_box=rsb, vial_position=pos))
    for loc, (room, freezer, rsb, pos) in plan.get('pos_move', []):
        loc.room_number, loc.freezer_name, loc.rack_shelf_box, loc.vial_position = room, freezer, rsb, pos
    for loc in plan['pos_delete']:
        db.session.delete(loc)
    places = {box_key(*x[:3]): x[:3] for x in plan.get('box_add', []) + plan['pos_add'] + [t for _, t in plan.get('pos_move', [])]}
    for room, freezer, rsb in places.values():
        remember_places(owner, room, freezer, rsb)
    remove_later = [document_path(d.file_path) for d in plan['doc_delete'] if d.file_path]
    for d in plan['doc_delete']:
        db.session.delete(d)
    saved = None
    if plan['document']:
        d = plan['document']
        name = f"{uuid.uuid4().hex}_{secure_filename(d['file'].filename) or 'upload'}"
        saved = os.path.join(upload_folder, name)
        d['file'].save(saved)
        db.session.add(Document(cell_line=cell_line, user_id=user_id, title=d['title'], file_path=name,
                                document_type=d['document_type'], description=d['description'], upload_date=datetime.now()))
    return saved, remove_later
