from flask import Blueprint, render_template, redirect, url_for, flash, request
from flask_login import login_required, current_user
from models import StorageLocation, CellLine, db

# Initialize blueprint
storage_bp = Blueprint('storage', __name__)

@storage_bp.route('/')
@login_required
def storage_locations():
    locations = StorageLocation.query.join(CellLine).filter(CellLine.user_id == current_user.id).all()
    return render_template('storage/index.html', locations=locations)

@storage_bp.route('/<int:location_id>')
@login_required
def storage_detail(location_id):
    location = StorageLocation.query.get_or_404(location_id)
    if location.cell_line.user_id != current_user.id:
        flash('You do not have permission to view this storage location.', 'danger')
        return redirect(url_for('storage.storage_locations'))
    return render_template('storage/detail.html', location=location)

@storage_bp.route('/create', methods=['GET', 'POST'])
@login_required
def create_storage():
    form = StorageLocationForm()
    form.cell_line_id.choices = [(c.id, c.name) for c in CellLine.query.filter_by(user_id=current_user.id).all()]
    
    if form.validate_on_submit():
        location = StorageLocation(
            room_number=form.room_number.data,
            freezer_name=form.freezer_name.data,
            rack_shelf_box=form.rack_number.data + '/' + form.box_number.data,
            vial_position=form.vial_position.data,
            cell_line_id=form.cell_line_id.data,
            user_id=current_user.id
        )
        db.session.add(location)
        db.session.commit()
        flash('Storage location added successfully!', 'success')
        return redirect(url_for('storage.storage_locations'))
    
    return render_template('storage/create.html', form=form)

@storage_bp.route('/<int:location_id>/edit', methods=['GET', 'POST'])
@login_required
def edit_storage(location_id):
    location = StorageLocation.query.get_or_404(location_id)
    if location.cell_line.user_id != current_user.id:
        flash('You do not have permission to edit this storage location.', 'danger')
        return redirect(url_for('storage.storage_locations'))
    
    form = StorageLocationForm(obj=location)
    form.cell_line_id.choices = [(c.id, c.name) for c in CellLine.query.filter_by(user_id=current_user.id).all()]
    
    if form.validate_on_submit():
        location.room_number = form.room_number.data
        location.freezer_name = form.freezer_name.data
        location.rack_shelf_box = form.rack_number.data + '/' + form.box_number.data
        location.vial_position = form.vial_position.data
        location.cell_line_id = form.cell_line_id.data
        db.session.commit()
        flash('Storage location updated successfully!', 'success')
        return redirect(url_for('storage.storage_detail', location_id=location.id))
    
    return render_template('storage/edit.html', form=form, location=location)

@storage_bp.route('/<int:location_id>/delete', methods=['POST'])
@login_required
def delete_storage(location_id):
    location = StorageLocation.query.get_or_404(location_id)
    if location.cell_line.user_id != current_user.id:
        flash('You do not have permission to delete this storage location.', 'danger')
        return redirect(url_for('storage.storage_locations'))
    
    db.session.delete(location)
    db.session.commit()
    flash('Storage location deleted successfully!', 'success')
    return redirect(url_for('storage.storage_locations'))