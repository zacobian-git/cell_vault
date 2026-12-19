# Future features

Ideas that are agreed but not built yet. Move an item out of this file when work on it starts.

## Private cell lines inside a lab

**Today:** everyone in a lab (the lab admin and every member) sees every cell line of the lab on the
dashboard, cell line list, search, freezer map, analytics and exports. Nobody can keep a line to themselves.

**Wanted:** the owner of a line can mark it *private*, so only they (and the lab admin) see it.

Points to decide or build:

- A `is_private` flag on `CellLine`, set on the register and edit forms. Default: shared with the lab.
- Can the lab admin always see private lines, or only the owner? (Suggested: admin sees them, so a lab
  never loses track of what is in its freezers.)
- Filter private lines out wherever lab lines are listed. These all go through
  `workspace_user_ids_for()` and `can_view_cell_line()` in `core/helpers.py`, plus `core/lineage.py`.
- Freezer slots stay lab-wide even for private lines (two vials must never share a slot), but the clash
  message should not name a private line to others. `slot_conflict` in `app.py` and the CSV import in
  `routes/inventory_routes.py` already hide the name of a line the user can't see.
- Show a small "Private" badge on the line card and the detail page.
- Optional: a lab-wide setting so the admin can turn private lines off for the whole lab.
- Tests: a member doesn't see another member's private line anywhere (lists, search, export, API, freezer
  map, lineage, direct link), and the owner and admin still do.
