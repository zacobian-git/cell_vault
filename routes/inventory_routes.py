"""Inventory features: cell line list, CSV import, document library, printable vial labels."""
import csv
import io
import os
from datetime import datetime

import qrcode
import qrcode.image.svg
from flask import Blueprint, render_template, request, redirect, url_for, flash, current_app, abort, Response
from flask_login import login_required, current_user
from markupsafe import Markup

from core.db import db
from core.helpers import external_url
from core.helpers import (is_safe_redirect, workspace_user_ids_for, can_view_cell_line, vial_totals, usage_totals, last_myco_tests,
                          normalize_position, position_taken, box_size_of, remember_places, csv_response, can_act, can_delete_cell_line, LOW_STOCK_THRESHOLD, HIGH_PASSAGE,
                          document_path)
from models import CellLine, StorageLocation, Batch, Document, User
from core.plans import requires_feature, cell_lines_left, cell_line_limit, has_feature, redirect_to_upgrade

inventory_bp = Blueprint('inventory', __name__)

SPECIES = {'human', 'mouse', 'rat', 'hamster', 'monkey', 'other'}
SPECIES_ALIASES = {'homo sapiens': 'human', 'mus musculus': 'mouse', 'rattus norvegicus': 'rat',
                   'cricetulus griseus': 'hamster', 'chinese hamster': 'hamster', 'chlorocebus': 'monkey',
                   'african green monkey': 'monkey'}
CONTAMINATION_ALIASES = {'negative': 'negative', 'neg': 'negative', '-': 'negative', 'clean': 'negative',
                         'positive': 'positive', 'pos': 'positive', '+': 'positive',
                         'not_tested': 'not_tested', 'not tested': 'not_tested', 'untested': 'not_tested', '': 'not_tested'}
DOC_TYPES = {'str_auth': 'STR authentication', 'mycoplasma': 'Mycoplasma test', 'certificate': 'Certificate', 'other': 'Other'}
IMPORT_COLUMNS = ['name', 'source', 'species', 'cell_type', 'passage_number', 'contamination_status', 'growth_medium',
                  'culture_conditions', 'doubling_time', 'genetic_modification', 'description',
                  'room', 'freezer', 'rack', 'box', 'position', 'batch_number', 'vials', 'cryopreservation_date']
MAX_IMPORT_ROWS = 5000
MAX_IMPORT_BYTES = 2 * 1024 * 1024


# ── Cell line list ─────────────────────────────────────────────────────────

SORTS = {
    'name': lambda r: r['cl'].name.lower(),
    'stock': lambda r: r['stock'],
    'passage': lambda r: r['cl'].passage_number or 0,
    'added': lambda r: r['cl'].date_created or datetime.min,
    'species': lambda r: r['cl'].species,
}


@inventory_bp.route('/cell-lines')
@login_required
def cell_lines():
    user_ids = workspace_user_ids_for(current_user)
    q = request.args.get('q', '').strip()
    species = request.args.get('species', '')
    status = request.args.get('status', '')
    stock_filter = request.args.get('stock', '')
    sort = request.args.get('sort', 'name') if request.args.get('sort') in SORTS else 'name'
    desc = request.args.get('dir') == 'desc'

    query = CellLine.query.filter(CellLine.user_id.in_(user_ids))
    if q:
        like = f"%{q}%"
        query = query.filter(CellLine.name.ilike(like) | CellLine.cell_type.ilike(like) | CellLine.source.ilike(like))
    if species:
        query = query.filter(CellLine.species == species)
    if status:
        query = query.filter(CellLine.contamination_status == status)
    lines = query.all()

    ids = [cl.id for cl in lines]
    stock, used, myco = vial_totals(ids), usage_totals(ids), last_myco_tests(ids)
    positions = dict(db.session.query(StorageLocation.cell_line_id, db.func.count(StorageLocation.id))
                     .filter(StorageLocation.cell_line_id.in_(ids)).group_by(StorageLocation.cell_line_id).all()) if ids else {}
    by_owner = {}

    def deletable(cl):  # the rule depends only on the owner, so ask once per owner
        if cl.user_id not in by_owner:
            by_owner[cl.user_id] = can_delete_cell_line(cl)
        return by_owner[cl.user_id]

    owners = dict(db.session.query(User.id, User.username).filter(User.id.in_(user_ids)).all())

    rows = [dict(cl=cl, stock=stock.get(cl.id, 0), used=used.get(cl.id, 0), positions=positions.get(cl.id, 0),
                 myco=myco.get(cl.id), owner=owners.get(cl.user_id, '—'), mine=cl.user_id == current_user.id,
                 can_delete=deletable(cl))
            for cl in lines]
    if stock_filter == 'out':
        rows = [r for r in rows if r['stock'] == 0]
    elif stock_filter == 'low':
        rows = [r for r in rows if 0 < r['stock'] < LOW_STOCK_THRESHOLD]
    elif stock_filter == 'ok':
        rows = [r for r in rows if r['stock'] >= LOW_STOCK_THRESHOLD]
    rows.sort(key=SORTS[sort], reverse=desc)

    if request.args.get('format') == 'csv':
        if not has_feature(current_user, 'export'):
            return redirect_to_upgrade('export')
        out = [['Name', 'Owner', 'Species', 'Cell type', 'Source', 'Passage', 'Vials in stock', 'Vials used',
                'Positions', 'Mycoplasma status', 'Last mycoplasma test']]
        out += [[r['cl'].name, r['owner'], r['cl'].species, r['cl'].cell_type, r['cl'].source, r['cl'].passage_number,
                 r['stock'], r['used'], r['positions'], r['cl'].contamination_status,
                 r['myco'].strftime('%Y-%m-%d') if r['myco'] else ''] for r in rows]
        return csv_response(out, f'cell_lines_{datetime.now():%Y%m%d}.csv')

    all_species = sorted({s for (s,) in db.session.query(CellLine.species).filter(CellLine.user_id.in_(user_ids)).distinct()})
    summary = dict(total=len(rows), vials=sum(r['stock'] for r in rows),
                   low=sum(1 for r in rows if r['stock'] < LOW_STOCK_THRESHOLD),
                   positive=sum(1 for r in rows if r['cl'].contamination_status == 'positive'))
    return render_template('cell_lines/index.html', title='Cell lines', rows=rows, summary=summary,
                           all_species=all_species, sort=sort, desc=desc, q=q, species=species, status=status,
                           stock_filter=stock_filter, low_threshold=LOW_STOCK_THRESHOLD, high_passage=HIGH_PASSAGE)


# ── CSV import ─────────────────────────────────────────────────────────────

def _clean(value):
    return (value or '').strip()


def _parse_date(value):
    value = _clean(value)
    for fmt in ('%Y-%m-%d', '%d/%m/%Y', '%d.%m.%Y', '%m/%d/%Y', '%Y/%m/%d'):
        try:
            return datetime.strptime(value, fmt).date()
        except ValueError:
            continue
    return None


def _import_rows(reader):
    """Import rows; returns (stats, errors). Rows with the same name become one line with several vials."""
    stats = dict(lines=0, positions=0, batches=0, rows=0)
    errors = []
    existing = {cl.name.lower(): cl for cl in CellLine.query.filter_by(user_id=current_user.id)}
    lines_left = cell_lines_left(current_user)      # None = no plan limit
    batches_seen = {}

    for n, raw in enumerate(reader, start=2):  # row 1 is the header
        if n - 1 > MAX_IMPORT_ROWS:
            errors.append((n, f'Stopped: more than {MAX_IMPORT_ROWS} rows.'))
            break
        row = {(k or '').strip().lower().replace(' ', '_'): _clean(v) for k, v in raw.items()}
        if not any(row.values()):
            continue
        stats['rows'] += 1
        name = row.get('name', '')
        if not name:
            errors.append((n, 'Missing name.'))
            continue

        cl = existing.get(name.lower())
        if cl is None and lines_left is not None and lines_left <= 0:
            errors.append((n, f'{name}: not imported. Your account includes up to '
                              f'{cell_line_limit(current_user)} cell lines; upgrade your plan or contact us for more.'))
            continue
        if cl is None:
            if lines_left is not None:
                lines_left -= 1
            missing = [c for c in ('source', 'cell_type') if not row.get(c)]
            if missing:
                errors.append((n, f'{name}: missing {", ".join(missing)}.'))
                continue
            species = row.get('species', '').lower()
            species = SPECIES_ALIASES.get(species, species if species in SPECIES else 'other')
            status = CONTAMINATION_ALIASES.get(row.get('contamination_status', '').lower())
            if status is None:
                errors.append((n, f'{name}: contamination status must be negative, positive or not tested.'))
                continue
            try:
                passage = int(float(row.get('passage_number') or 0))
            except ValueError:
                errors.append((n, f'{name}: passage number "{row.get("passage_number")}" is not a number.'))
                continue
            cl = CellLine(name=name, source=row['source'], species=species, cell_type=row['cell_type'],
                          passage_number=max(passage, 0), contamination_status=status,
                          growth_medium=row.get('growth_medium') or None, culture_conditions=row.get('culture_conditions') or None,
                          doubling_time=row.get('doubling_time') or None, genetic_modification=row.get('genetic_modification') or None,
                          description=row.get('description') or None, user_id=current_user.id)
            db.session.add(cl)
            db.session.flush()
            existing[name.lower()] = cl
            stats['lines'] += 1

        if row.get('position'):
            pos = normalize_position(row['position'])
            if not pos or not row.get('freezer'):
                errors.append((n, f'{name}: storage needs a freezer and a position like C4 (got "{row["position"]}").'))
            else:
                rsb = f"Rack {row.get('rack') or '-'}, Box {row.get('box') or '-'}"
                room = row.get('room') or '—'
                rows_, cols_ = box_size_of(current_user.id, room, row['freezer'], rsb)
                clash = position_taken(current_user.id, room, row['freezer'], rsb, pos)
                if not normalize_position(pos, rows_, cols_):
                    errors.append((n, f'{name}: {pos} is outside {rsb} in {row["freezer"]} ({rows_} × {cols_} box).'))
                elif clash:
                    errors.append((n, f'{name}: {pos} in {row["freezer"]} {rsb} is already taken by {clash.cell_line.name if can_view_cell_line(clash.cell_line) else "a vial of another lab member"}.'))
                else:
                    remember_places(current_user.id, room, row['freezer'], rsb)
                    db.session.add(StorageLocation(room_number=room, freezer_name=row['freezer'], rack_shelf_box=rsb,
                                                   vial_position=pos, cell_line_id=cl.id, user_id=current_user.id))
                    db.session.flush()
                    stats['positions'] += 1

        if row.get('vials'):
            try:
                vials = int(float(row['vials']))
                if vials < 0:
                    raise ValueError
            except ValueError:
                errors.append((n, f'{name}: vials "{row["vials"]}" is not a whole number.'))
                continue
            batch_no = row.get('batch_number') or 'Imported'
            key = (cl.id, batch_no.lower())
            if key in batches_seen:                   # same batch on another row (any letter case): add to it
                batches_seen[key].vial_count += vials
            else:
                batch = Batch(batch_number=batch_no, vial_count=vials, cell_line_id=cl.id, user_id=current_user.id,
                              cryopreservation_date=_parse_date(row.get('cryopreservation_date')))
                db.session.add(batch)
                batches_seen[key] = batch
                stats['batches'] += 1
            db.session.flush()
    return stats, errors


@inventory_bp.route('/cell-lines/import', methods=['GET', 'POST'])
@login_required
@requires_feature('import')
def import_cell_lines():
    result = None
    if request.method == 'POST':
        f = request.files.get('file')
        if not f or not f.filename:
            flash('Choose a CSV file to import.', 'warning')
            return redirect(url_for('inventory.import_cell_lines'))
        data = f.read(MAX_IMPORT_BYTES + 1)
        if len(data) > MAX_IMPORT_BYTES:
            flash('That file is larger than 2 MB. Split it into smaller files.', 'danger')
            return redirect(url_for('inventory.import_cell_lines'))
        try:
            text = data.decode('utf-8-sig')
        except UnicodeDecodeError:
            text = data.decode('latin-1')
        try:
            dialect = csv.Sniffer().sniff(text[:4096], delimiters=',;\t')
        except csv.Error:
            dialect = csv.excel
        reader = csv.DictReader(io.StringIO(text), dialect=dialect)
        headers = {(h or '').strip().lower().replace(' ', '_') for h in (reader.fieldnames or [])}
        if 'name' not in headers:
            flash('The file needs a header row with at least a "name" column. Download the template below.', 'danger')
            return redirect(url_for('inventory.import_cell_lines'))

        dry_run = bool(request.form.get('dry_run'))
        try:
            stats, errors = _import_rows(reader)
            if dry_run:
                db.session.rollback()
            else:
                db.session.commit()
        except Exception:
            db.session.rollback()
            current_app.logger.exception('CSV import failed')
            flash('Import failed and nothing was saved. Check the file against the template and try again.', 'danger')
            return redirect(url_for('inventory.import_cell_lines'))
        result = dict(stats=stats, errors=errors, dry_run=dry_run, filename=f.filename)
        if not dry_run and (stats['lines'] or stats['positions'] or stats['batches']):
            flash(f"Imported {stats['lines']} cell line(s), {stats['positions']} position(s) and {stats['batches']} batch(es).", 'success')
    return render_template('cell_lines/import.html', title='Import cell lines', result=result, columns=IMPORT_COLUMNS)


@inventory_bp.route('/cell-lines/import/template.csv')
@login_required
def import_template():
    rows = [IMPORT_COLUMNS,
            ['HEK293T', 'ATCC CRL-3216', 'human', 'Embryonic kidney', '14', 'negative', 'DMEM + 10% FBS', '37 °C, 5% CO2',
             '~24 h', 'SV40 large T antigen', '', 'B2.14', 'LN2 tank 2', 'C', '7', 'B2', 'HK-2026-03', '6', '2026-03-14'],
            ['HEK293T', '', '', '', '', '', '', '', '', '', '', 'B2.14', 'LN2 tank 2', 'C', '7', 'B3', 'HK-2026-03', '', ''],
            ['CHO-K1', 'ECACC 85051005', 'hamster', 'Ovary', '9', 'not tested', 'F-12K + 10% FBS', '', '', '', '',
             'B2.14', '-80 freezer A', '2', '3', 'A1', 'CHO-01', '12', '2026-01-20']]
    return csv_response(rows, 'cell_vault_import_template.csv')


# ── Documents ──────────────────────────────────────────────────────────────

@inventory_bp.route('/documents')
@login_required
@requires_feature('documents')
def documents():
    user_ids = workspace_user_ids_for(current_user)
    doc_type = request.args.get('type', '')
    q = request.args.get('q', '').strip()
    query = Document.query.join(CellLine).filter(CellLine.user_id.in_(user_ids))
    if doc_type in DOC_TYPES:
        query = query.filter(Document.document_type == doc_type)
    if q:
        query = query.filter(Document.title.ilike(f'%{q}%') | CellLine.name.ilike(f'%{q}%'))
    docs = query.order_by(Document.upload_date.desc()).all()
    counts = dict(db.session.query(Document.document_type, db.func.count(Document.id)).join(CellLine)
                  .filter(CellLine.user_id.in_(user_ids)).group_by(Document.document_type).all())
    return render_template('documents/index.html', title='Documents', docs=docs, doc_types=DOC_TYPES,
                           doc_type=doc_type, q=q, counts=counts)


@inventory_bp.route('/document/<int:document_id>/delete', methods=['POST'])
@login_required
def delete_document(document_id):
    doc = db.get_or_404(Document, document_id)
    if doc.user_id != current_user.id and not can_act(doc.cell_line, 'delete_document'):
        abort(403)
    path = document_path(doc.file_path) if doc.file_path else None
    cell_line_id = doc.cell_line_id
    db.session.delete(doc)
    db.session.commit()                               # the record goes first; the file only once that is final
    if path and os.path.exists(path):
        os.remove(path)
    flash('Document deleted.', 'success')
    nxt = request.form.get('next')
    return redirect(nxt if is_safe_redirect(nxt) else url_for('cell_line_detail', cell_line_id=cell_line_id))


# ── Vial labels ────────────────────────────────────────────────────────────

def _qr_svg(data):
    img = qrcode.make(data, image_factory=qrcode.image.svg.SvgPathImage, box_size=10, border=1)
    svg = img.to_string(encoding='unicode')
    return Markup(svg[svg.index('<svg'):])  # drop the XML declaration so it can be inlined


@inventory_bp.route('/cell_line/<int:cell_line_id>/labels')
@login_required
def vial_labels(cell_line_id):
    cell_line = db.get_or_404(CellLine, cell_line_id)
    if not can_view_cell_line(cell_line):
        abort(403)
    locations = StorageLocation.query.filter_by(cell_line_id=cell_line_id) \
        .order_by(StorageLocation.freezer_name, StorageLocation.rack_shelf_box, StorageLocation.vial_position).all()
    batch = Batch.query.filter_by(cell_line_id=cell_line_id).order_by(Batch.cryopreservation_date.desc().nullslast()).first()
    # Each stored vial gets its own code, so scanning it opens that exact tube; blank labels open the line
    qr = _qr_svg(external_url('cell_line_detail', cell_line_id=cell_line_id))
    vial_qrs = {loc.id: _qr_svg(external_url('inventory.vial', location_id=loc.id)) for loc in locations}
    blanks = max(0, min(request.args.get('blank', 0, type=int) or 0, 96))
    return render_template('cell_lines/labels.html', title=f'Labels · {cell_line.name}', cell_line=cell_line,
                           locations=locations, batch=batch, qr=qr, vial_qrs=vial_qrs, blanks=blanks,
                           today=datetime.now())


# ── Scanning labels ────────────────────────────────────────────────────────

@inventory_bp.route('/scan')
@login_required
def scan():
    """Camera scanner for vial labels. Also takes a typed vial code for labels that will not scan."""
    code = (request.args.get('code') or '').strip().upper().lstrip('V').lstrip('-# ')
    if code:
        if code.isdigit():
            return redirect(url_for('inventory.vial', location_id=int(code)))
        flash('Vial codes look like V-123: the number printed under the QR code.', 'warning')
    return render_template('scan.html', title='Scan a vial')


@inventory_bp.route('/v/<int:location_id>')
@login_required
def vial(location_id):
    """What a vial label's QR code opens: the tube, where it sits, and a button to take it out."""
    loc = db.session.get(StorageLocation, location_id)
    cell_line = db.session.get(CellLine, loc.cell_line_id) if loc else None
    if loc is None or cell_line is None or not can_view_cell_line(cell_line):
        # Same answer for "taken out" and "not yours", so codes cannot be used to probe other labs
        return render_template('vial.html', title='Vial not found', loc=None, code=location_id), 404
    batch = Batch.query.filter_by(cell_line_id=cell_line.id) \
        .order_by(Batch.cryopreservation_date.desc().nullslast(), Batch.date_added.desc()).first()
    neighbours = StorageLocation.query.filter_by(cell_line_id=cell_line.id, room_number=loc.room_number,
                                                 freezer_name=loc.freezer_name, rack_shelf_box=loc.rack_shelf_box) \
        .count() - 1
    return render_template('vial.html', title=f'{cell_line.name} · {loc.vial_position}', loc=loc, cell_line=cell_line,
                           batch=batch, in_stock=vial_totals([cell_line.id]).get(cell_line.id, 0),
                           neighbours=neighbours, can_take=can_act(cell_line, 'create_usage_log'),
                           code=location_id)
