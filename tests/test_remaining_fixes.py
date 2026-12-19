"""Paid time kept when switching plan, stock vs freezer positions, and lines staying in the lab."""
from datetime import datetime, timedelta

from core.db import db
from core.plans import grant_plan
from models import Batch, CellLine, Culture, StorageBox, StorageLocation, Subscription, User
from tests.test_logic_fixes import line, slot


# --- Switching plan keeps the value of the paid days left --------------------------------------------------------

def _days(td):
    return td.total_seconds() / 86400


def test_upgrade_converts_the_unused_days_at_the_same_value(app, helpers):
    user = helpers.user(plan='lab', days=30)
    now = datetime.utcnow()
    start, end = grant_plan(user, 'core', 30, now=now)
    extra = _days(end - start) - 30
    assert abs(extra - 30 * 1999 / 4999) < 0.01          # ~12 days of Core for 30 days of Lab


def test_downgrade_also_keeps_the_value(app, helpers):
    user = helpers.user(plan='core', days=10)
    now = datetime.utcnow()
    start, end = grant_plan(user, 'lab', 30, now=now)
    assert abs(_days(end - start) - 30 - 10 * 4999 / 1999) < 0.01


def test_renewing_the_same_plan_still_adds_to_its_end(app, helpers):
    user = helpers.user(plan='lab', days=10)
    old_end = user.subscription.expires_at
    start, end = grant_plan(user, 'lab', 30)
    assert start == old_end and end == old_end + timedelta(days=30)


def test_expired_plan_or_bench_carries_nothing(app, helpers):
    user = helpers.user(plan='lab', days=-1)
    now = datetime.utcnow()
    start, end = grant_plan(user, 'core', 30, now=now)
    assert end - start == timedelta(days=30)
    free = helpers.user()
    start, end = grant_plan(free, 'lab', 30, now=now)
    assert end - start == timedelta(days=30)


def test_free_trial_days_are_not_converted(app, helpers):
    from core.plans import start_trial
    user = helpers.user()
    start_trial(user)
    db.session.commit()
    start, end = grant_plan(user, 'core', 30)
    assert end - start == timedelta(days=30)


# --- Stock and freezer positions ---------------------------------------------------------------------------------

def test_line_page_warns_when_positions_and_stock_disagree(client, helpers):
    owner = helpers.user(plan='lab')
    over = line(owner, 'Over', vials=1)
    slot(over, 'A1'); slot(over, 'A2')
    under = line(owner, 'Under', vials=5)
    slot(under, 'B1')
    even = line(owner, 'Even', vials=1)
    slot(even, 'C1')
    helpers.sign_in(client, owner)
    assert 'data-mismatch="over"' in client.get(f'/cell_line/{over.id}').get_data(as_text=True)
    assert 'data-mismatch="under"' in client.get(f'/cell_line/{under.id}').get_data(as_text=True)
    assert 'data-mismatch' not in client.get(f'/cell_line/{even.id}').get_data(as_text=True)


def test_removing_a_position_says_stock_is_unchanged(client, helpers):
    owner = helpers.user(plan='lab')
    cl = line(owner, vials=3)
    slot(cl, 'A1')
    loc = StorageLocation.query.filter_by(cell_line_id=cl.id).first()
    helpers.sign_in(client, owner)
    html = client.post(f'/storage/{loc.id}/delete', follow_redirects=True).get_data(as_text=True)
    assert 'Stock is unchanged (3 vials)' in html


# --- A member who leaves --------------------------------------------------------------------------------------------

def _member_with_lines(helpers):
    owner, member = helpers.user(plan='lab'), helpers.user(role='member')
    ws = helpers.workspace(owner, [member])
    cl = line(member, 'MemberLine', vials=4)
    slot(cl, 'D4')
    db.session.add(StorageBox(room_number='R1', freezer_name='F1', rack_shelf_box='Rack 1, Box 1', rows=10, cols=10,
                              user_id=member.id))
    db.session.add(Culture(cell_line_id=cl.id, seeding_density='1e5', flask_type='T', flask_size='T25',
                           media_composition='DMEM', co2_conditions='5%', temperature='37', user_id=member.id))
    db.session.commit()
    return owner, member, ws, cl


def test_removed_member_lines_stay_in_the_lab_by_default(client, helpers):
    owner, member, ws, cl = _member_with_lines(helpers)
    helpers.sign_in(client, owner)
    html = client.post(f'/team/workspace/{ws.id}/member/{member.id}/remove', follow_redirects=True).get_data(as_text=True)
    assert 'stay in the lab' in html
    db.session.expire_all()
    assert db.session.get(CellLine, cl.id).user_id == owner.id
    assert {b.user_id for b in Batch.query.filter_by(cell_line_id=cl.id)} == {owner.id}
    assert {l.user_id for l in StorageLocation.query.filter_by(cell_line_id=cl.id)} == {owner.id}
    assert {c.user_id for c in Culture.query.filter_by(cell_line_id=cl.id)} == {owner.id}
    box = StorageBox.query.filter_by(user_id=owner.id, rack_shelf_box='Rack 1, Box 1').first()
    assert box and (box.rows, box.cols) == (10, 10)
    helpers.sign_in(client, owner)
    assert 'MemberLine' in client.get('/cell-lines').get_data(as_text=True)


def test_admin_can_let_a_member_take_their_lines(client, helpers):
    owner, member, ws, cl = _member_with_lines(helpers)
    helpers.sign_in(client, owner)
    client.post(f'/team/workspace/{ws.id}/member/{member.id}/remove', data={'lines': 'let_them_take'})
    assert helpers.fresh(CellLine, cl.id).user_id == member.id
    assert 'MemberLine' not in client.get('/cell-lines').get_data(as_text=True)


def test_remove_form_offers_the_choice_only_when_there_are_lines(client, helpers):
    owner, member, ws, _ = _member_with_lines(helpers)
    empty = helpers.user(role='member')
    from models import Role, WorkspaceMember
    db.session.add(WorkspaceMember(workspace_id=ws.id, user_id=empty.id, role_id=Role.query.filter_by(name='member').first().id))
    db.session.commit()
    helpers.sign_in(client, owner)
    assert 'value="keep_in_lab" checked' in client.get(f'/team/workspace/{ws.id}/member/{member.id}').get_data(as_text=True)
    assert 'keep_in_lab' not in client.get(f'/team/workspace/{ws.id}/member/{empty.id}').get_data(as_text=True)
