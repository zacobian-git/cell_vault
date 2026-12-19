"""Freezer slots shared by the lab, usage entries of removed members, and auto-renewals that replace each other."""
from types import SimpleNamespace

import pytest

from core import razorpay
from core.db import db
from core.helpers import position_taken
from models import (AutoRenewal, Batch, CellLine, Permission, Role, StorageLocation, UsageLog, UserPermission,
                    WorkspaceMember)


def line(owner, name='HeLa', vials=5):
    cl = CellLine(name=name, source='ATCC', species='Human', cell_type='Epithelial', passage_number=3,
                  contamination_status='Clean', user_id=owner.id)
    db.session.add(cl)
    db.session.flush()
    db.session.add(Batch(batch_number='B1', vial_count=vials, cell_line_id=cl.id, user_id=owner.id))
    db.session.commit()
    return cl


def slot(cl, pos='A1'):
    db.session.add(StorageLocation(room_number='R1', freezer_name='F1', rack_shelf_box='Rack 1, Box 1',
                                   vial_position=pos, cell_line_id=cl.id, user_id=cl.user_id))
    db.session.commit()


def grant(member, ws, *names):
    role = Role.query.filter_by(name='member').first()
    for n in names:
        perm = Permission.query.filter_by(name=n).first() or Permission(name=n, role_id=role.id)
        db.session.add(perm)
        db.session.flush()
        db.session.add(UserPermission(user_id=member.id, permission_id=perm.id, workspace_id=ws.id))
    db.session.commit()


def stock(cl_id):
    db.session.expire_all()
    return sum(b.vial_count for b in Batch.query.filter_by(cell_line_id=cl_id))


# --- Freezer slots ---------------------------------------------------------------------------------------------

def test_a_slot_used_by_the_lab_owner_is_taken_for_a_member_and_the_other_way(app, helpers):
    owner, member, stranger = helpers.user(), helpers.user(role='member'), helpers.user()
    helpers.workspace(owner, [member])
    slot(line(owner), 'A1')
    slot(line(member, 'CHO'), 'B2')
    assert position_taken(member.id, 'R1', 'F1', 'Rack 1, Box 1', 'A1')
    assert position_taken(owner.id, 'R1', 'F1', 'Rack 1, Box 1', 'B2')
    assert not position_taken(stranger.id, 'R1', 'F1', 'Rack 1, Box 1', 'A1')   # another lab's freezer


def test_two_members_of_one_lab_share_slots(app, helpers):
    owner, a, b = helpers.user(), helpers.user(role='member'), helpers.user(role='member')
    helpers.workspace(owner, [a, b])
    slot(line(a), 'C3')
    assert position_taken(b.id, 'R1', 'F1', 'Rack 1, Box 1', 'C3')


def test_a_suspended_lab_no_longer_links_freezers(app, helpers):
    owner, member = helpers.user(), helpers.user(role='member')
    ws = helpers.workspace(owner, [member])
    slot(line(owner), 'A1')
    ws.is_active = False
    db.session.commit()
    assert not position_taken(member.id, 'R1', 'F1', 'Rack 1, Box 1', 'A1')


# --- Usage entries of a member who left ------------------------------------------------------------------------

def _member_with_a_log(helpers):
    owner, member = helpers.user(), helpers.user(role='member')
    ws = helpers.workspace(owner, [member])
    grant(member, ws, 'create_usage_log')
    cl = line(owner, vials=4)               # 5 bought, 1 taken by the member
    log = UsageLog(purpose='Expansion', vials_used=1, cell_line_id=cl.id, user_id=member.id)
    db.session.add(log)
    db.session.commit()
    return owner, member, ws, cl, log


def test_member_still_in_the_lab_can_delete_their_own_entry(client, helpers):
    _, member, _, cl, log = _member_with_a_log(helpers)
    helpers.sign_in(client, member)
    client.post(f'/usage/{log.id}/delete')
    assert helpers.fresh(UsageLog, log.id) is None
    assert stock(cl.id) == 5


def test_removed_member_can_no_longer_edit_or_delete_their_entry(client, helpers):
    _, member, ws, cl, log = _member_with_a_log(helpers)
    WorkspaceMember.query.filter_by(workspace_id=ws.id, user_id=member.id).delete()
    db.session.commit()
    helpers.sign_in(client, member)
    client.post(f'/usage/{log.id}/edit', data={'purpose': 'x', 'vials_used': 4})
    client.post(f'/usage/{log.id}/delete')
    assert helpers.fresh(UsageLog, log.id).vials_used == 1
    assert stock(cl.id) == 4


def test_owner_can_still_delete_any_entry_on_their_line(client, helpers):
    owner, _, ws, cl, log = _member_with_a_log(helpers)
    helpers.sign_in(client, owner)
    client.post(f'/usage/{log.id}/delete')
    assert helpers.fresh(UsageLog, log.id) is None


# --- Auto-renewals ---------------------------------------------------------------------------------------------

@pytest.fixture
def cancelled(monkeypatch):
    ids = []
    monkeypatch.setattr(razorpay, 'cancel_subscription', lambda sid: ids.append(sid))
    return ids


def renewal(user, plan, period, sid, status='active'):
    r = AutoRenewal(user_id=user.id, plan=plan, period=period, currency='INR', subtotal=1, tax=0, amount=1,
                    razorpay_subscription_id=sid, status=status)
    db.session.add(r)
    db.session.commit()
    return r


def test_switching_monthly_to_yearly_on_the_same_plan_stops_the_monthly_renewal(app, helpers, cancelled):
    from routes.billing_routes import _stop_other_renewals
    user = helpers.user()
    monthly = renewal(user, 'lab', 'month', 'sub_month')
    yearly = renewal(user, 'lab', 'year', 'sub_year')
    _stop_other_renewals(user, SimpleNamespace(plan='lab', razorpay_subscription_id='sub_year'))
    assert cancelled == ['sub_month']
    assert helpers.fresh(AutoRenewal, monthly.id).status == 'cancelled'
    assert helpers.fresh(AutoRenewal, yearly.id).status == 'active'


def test_a_charge_of_the_old_renewal_never_stops_the_newer_one(app, helpers, cancelled):
    from routes.billing_routes import _stop_other_renewals
    user = helpers.user()
    renewal(user, 'lab', 'month', 'sub_old')
    renewal(user, 'lab', 'year', 'sub_new', status='created')
    _stop_other_renewals(user, SimpleNamespace(plan='lab', razorpay_subscription_id='sub_old'))
    assert cancelled == []


def test_one_off_purchase_keeps_the_same_plans_renewal_and_stops_other_plans(app, helpers, cancelled):
    from routes.billing_routes import _stop_other_renewals
    user = helpers.user()
    renewal(user, 'lab', 'month', 'sub_lab')
    renewal(user, 'core', 'month', 'sub_core')
    _stop_other_renewals(user, SimpleNamespace(plan='lab', razorpay_subscription_id=None))
    assert cancelled == ['sub_core']
