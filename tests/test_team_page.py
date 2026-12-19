"""One lab per person: everyone in the lab sees all of its lines, and the team page is a card per person."""
from core.db import db
from models import Role, WorkspaceMember
from tests.test_logic_fixes import line


def _lab(helpers):
    owner = helpers.user(plan='lab')
    a, b, stranger = helpers.user(role='member'), helpers.user(role='member'), helpers.user()
    ws = helpers.workspace(owner, [a, b])
    lines = {'owner': line(owner, 'OwnerLine'), 'a': line(a, 'AlphaLine'), 'b': line(b, 'BetaLine'),
             'stranger': line(stranger, 'StrangerLine')}
    return owner, a, b, stranger, ws, lines


def test_everyone_in_the_lab_sees_every_lab_line(client, helpers):
    owner, a, b, stranger, _, lines = _lab(helpers)
    for who in (owner, a, b):
        helpers.sign_in(client, who)
        for page in ('/dashboard', '/cell-lines'):
            html = client.get(page).get_data(as_text=True)
            if page == '/cell-lines':
                for n in ('OwnerLine', 'AlphaLine', 'BetaLine'):
                    assert n in html, (who.email, page, n)
            assert 'StrangerLine' not in html
        for key in ('owner', 'a', 'b'):
            assert client.get(f'/cell_line/{lines[key].id}').status_code == 200
        assert client.get(f'/cell_line/{lines["stranger"].id}').status_code == 302


def test_outsider_sees_nothing_of_the_lab(client, helpers):
    _, _, _, stranger, ws, lines = _lab(helpers)
    helpers.sign_in(client, stranger)
    assert 'OwnerLine' not in client.get('/cell-lines').get_data(as_text=True)
    assert client.get(f'/cell_line/{lines["a"].id}').status_code == 302
    assert client.get(f'/team/workspace/{ws.id}').status_code == 403
    assert client.get(f'/team/workspace/{ws.id}/member/{lines["a"].user_id}').status_code == 403


def test_team_page_shows_a_card_per_person_linking_to_their_details(client, helpers):
    owner, a, b, _, ws, _ = _lab(helpers)
    helpers.sign_in(client, a)
    html = client.get('/team/workspaces').get_data(as_text=True)
    for person in (owner, a, b):
        assert f'/team/workspace/{ws.id}/member/{person.id}' in html
    assert 'Lab admin' in html
    detail = client.get(f'/team/workspace/{ws.id}/member/{b.id}').get_data(as_text=True)
    assert b.email in detail and 'BetaLine' in detail
    assert 'Remove from team' not in detail                 # a plain member can't manage others


def test_lab_admin_can_manage_a_member_from_their_card(client, helpers):
    owner, a, _, _, ws, _ = _lab(helpers)
    helpers.sign_in(client, owner)
    detail = client.get(f'/team/workspace/{ws.id}/member/{a.id}').get_data(as_text=True)
    assert 'Remove from team' in detail and 'Change role' in detail
    own = client.get(f'/team/workspace/{ws.id}/member/{owner.id}').get_data(as_text=True)
    assert 'Remove from team' not in own


def test_no_workspace_editing_or_deleting(client, helpers):
    owner, _, _, _, ws, _ = _lab(helpers)
    helpers.sign_in(client, owner)
    assert client.get(f'/team/workspace/{ws.id}/edit').status_code == 404
    assert client.post(f'/team/workspace/{ws.id}/delete').status_code == 404
    assert 'Workspaces' not in client.get('/team/workspaces').get_data(as_text=True)


def test_without_a_team_the_page_offers_to_add_the_first_member(client, helpers):
    loner = helpers.user(plan='lab')
    helpers.sign_in(client, loner)
    html = client.get('/team/workspaces').get_data(as_text=True)
    assert "You haven't added anyone yet" in html


def test_add_member_goes_to_the_lab_you_are_in(client, helpers):
    owner, a, _, _, ws, _ = _lab(helpers)
    helpers.sign_in(client, a)
    r = client.get('/team/members/new')
    assert r.status_code == 302 and r.headers['Location'].endswith('/team/workspaces')   # not their own new lab
    helpers.sign_in(client, owner)
    r = client.get('/team/members/new')
    assert r.headers['Location'].endswith(f'/team/workspace/{ws.id}/members/add')


def test_removed_member_stops_seeing_the_lab(client, helpers):
    _, a, _, _, ws, lines = _lab(helpers)
    WorkspaceMember.query.filter_by(workspace_id=ws.id, user_id=a.id).delete()
    db.session.commit()
    helpers.sign_in(client, a)
    assert 'OwnerLine' not in client.get('/cell-lines').get_data(as_text=True)
    assert client.get(f'/cell_line/{lines["owner"].id}').status_code == 302
