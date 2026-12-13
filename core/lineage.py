"""Cell line family trees: which line each line was derived from, and everything derived from it."""
from flask_login import current_user

from core.db import db
from core.helpers import can_view_cell_line, workspace_user_ids_for
from models import CellLine, CellLineParent, Workspace, WorkspaceMember

RELATIONS = {
    'derived': 'Derived from',
    'subclone': 'Subclone of',
    'knockout': 'Knockout / knock-in of',
    'transduced': 'Transduced / transfected from',
    'reprogrammed': 'Reprogrammed / differentiated from',
}
RELATION_SHORT = {'derived': 'Derived', 'subclone': 'Subclone', 'knockout': 'KO / KI',
                  'transduced': 'Transduced', 'reprogrammed': 'Reprogrammed'}
MAX_DEPTH = 50   # far more generations than a real lab has; stops a bad row from looping forever


def _visible_lines():
    """Lines the current user can see: theirs, their workspace's, and those of workspaces they belong to."""
    owner_ids = set(workspace_user_ids_for(current_user))
    member_of = db.session.query(Workspace.owner_id).join(WorkspaceMember, WorkspaceMember.workspace_id == Workspace.id) \
        .filter(WorkspaceMember.user_id == current_user.id)
    owner_ids.update(uid for (uid,) in member_of)
    lines = CellLine.query.filter(CellLine.user_id.in_(owner_ids)).order_by(db.func.lower(CellLine.name)).all()
    return {cl.id: cl for cl in lines if can_view_cell_line(cl)}


def _links(line_ids):
    if not line_ids:
        return {}
    rows = CellLineParent.query.filter(CellLineParent.cell_line_id.in_(line_ids)).all()
    return {r.cell_line_id: r for r in rows}


def _children_map(links):
    children = {}
    for child_id, link in links.items():
        children.setdefault(link.parent_id, []).append(child_id)
    return children


def _descendants(line_id, children):
    seen, stack = set(), [line_id]
    while stack:
        for c in children.get(stack.pop(), []):
            if c not in seen:
                seen.add(c)
                stack.append(c)
    return seen


def parent_choices(cell_line=None):
    """Lines this line may be derived from: visible, not itself, and not one of its own descendants."""
    lines = _visible_lines()
    blocked = set()
    if cell_line is not None and cell_line.id:
        blocked = {cell_line.id} | _descendants(cell_line.id, _children_map(_links(list(lines))))
    return [(cl.id, cl.name) for cl in lines.values() if cl.id not in blocked]


def current_parent(cell_line):
    return CellLineParent.query.filter_by(cell_line_id=cell_line.id).first() if cell_line and cell_line.id else None


def read_parent_form(form, cell_line=None):
    """(parent_id or None, relation, note, error) from the register/edit form."""
    raw = (form.get('parent_id') or '').strip()
    relation = form.get('parent_relation') or 'derived'
    note = (form.get('parent_note') or '').strip()[:200] or None
    if relation not in RELATIONS:
        relation = 'derived'
    if not raw:
        return None, relation, note, None
    if not raw.isdigit() or int(raw) not in {i for i, _ in parent_choices(cell_line)}:
        return None, relation, note, 'Pick a parent line from the list. A line cannot descend from itself or its own offspring.'
    return int(raw), relation, note, None


def apply_parent(cell_line, parent_id, relation, note):
    """Stage the change in the session; the caller commits."""
    link = current_parent(cell_line)
    if parent_id is None:
        if link:
            db.session.delete(link)
        return
    if link is None:
        link = CellLineParent(child=cell_line)
        db.session.add(link)
    link.parent_id, link.relation, link.note, link.user_id = parent_id, relation, note, current_user.id


def remove_links_for(cell_line):
    """Before a line is deleted: drop its own link and orphan its children (they keep their data)."""
    CellLineParent.query.filter((CellLineParent.cell_line_id == cell_line.id) |
                                (CellLineParent.parent_id == cell_line.id)).delete(synchronize_session=False)


def family(cell_line):
    """The whole visible tree this line belongs to, rooted at its oldest visible ancestor."""
    lines = _visible_lines()
    lines.setdefault(cell_line.id, cell_line)
    links = _links(list(lines))
    children = _children_map(links)

    ancestors, node, seen = [], cell_line.id, {cell_line.id}
    while node in links and links[node].parent_id in lines and len(ancestors) < MAX_DEPTH:
        node = links[node].parent_id
        if node in seen:
            break
        seen.add(node)
        ancestors.append(lines[node])
    root = node

    def build(line_id, depth, path):
        link = links.get(line_id) if line_id != root else None
        kids = [c for c in children.get(line_id, []) if c in lines and c not in path] if depth < MAX_DEPTH else []
        kids.sort(key=lambda c: lines[c].name.lower())
        return dict(line=lines[line_id], relation=link.relation if link else None, note=link.note if link else None,
                    current=line_id == cell_line.id, children=[build(c, depth + 1, path | {c}) for c in kids])

    tree = build(root, 0, {root})
    size = 1 + len(_descendants(root, {k: [c for c in v if c in lines] for k, v in children.items()}))
    own = links.get(cell_line.id)
    return dict(tree=tree, ancestors=list(reversed(ancestors)), size=size,
                parent=lines.get(own.parent_id) if own else None, link=own,
                children=sorted((lines[c] for c in children.get(cell_line.id, []) if c in lines), key=lambda c: c.name.lower()))
