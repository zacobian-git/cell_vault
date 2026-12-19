# Community section: plan

Status: **proposal, not built yet.** The open questions at the end must be answered before building starts.

Already in the codebase:
- `templates/community.html` is a "Coming soon" placeholder with 3 cards: Discussions, Protocol library and Cell line notes.
- The `/community` route in `app.py` renders that placeholder and requires login.
- The sidebar link in `templates/base.html` is `nav_item('community','fa-comments','Community',badge='Soon')`.
- The `Protocol` model (`models/models.py`) has id, title, protocol_type, content and user_id. No route uses it yet.
- `core/ratelimit.py` provides `too_many()`, which can limit how often people post.

---

## 1. Core idea: a community built around cell lines

Generic lab forums already exist. Cell Vault's advantage is that it **knows which cell lines each lab works with**. So Community is organised around cell lines, not around a general forum.

**Every common line gets a public page**, for example HEK293, HeLa or CHO-K1. Each page collects:
- **Tips** from labs that grow the line, such as "passage at 80%, never above P30".
- **Questions and answers**, such as "Our HEK293 detach unevenly, any ideas?"
- **Protocols** published for that line, such as thawing, freezing or transfection.

**Hook (personalisation):**
- Community opens on the pages for the lines the user actually has, for example "3 new tips on HeLa."
- The user's own cell line detail page shows a small **"Community tips"** box.

This gives people a reason to come back, which a general forum doesn't.

---

## 2. Features, built in stages

| # | Feature | What it does |
|---|---|---|
| 1 | **Line pages** | One public page per line, with tips, questions and protocols. Each line has a standard name plus aliases, so "HEK-293", "hek293" and "HEK 293" land on the same page. Variants such as HEK293T are separate lines. |
| 2 | **Questions and answers** | Ask a question and tag it with a line and a topic: contamination, media, passaging, freezing, transfection or other. Others answer, and the person who asked can mark the best answer. |
| 3 | **Protocol library** | Publish a step-by-step protocol, building on the existing `Protocol` model. Others can save a copy into their own lab and adapt it. Each protocol shows how many labs saved it. |
| 4 | **Reputation** | Upvotes, "Helpful" counts on profiles, and a "Verified lab" badge for accounts with a confirmed institutional email. |

**MVP:** stages 1 and 2 first, then stage 3, then stage 4.

---

## 3. Privacy rules (must hold)

- **Opt-in only.** Posts are written on purpose. Nothing is generated from a lab's inventory.
- **No private data in posts.** Vials, stock, freezers, locations and documents never appear in Community, even when a post is tagged with a line.
- **Public identity is the user's choice:** real name and institution, or an anonymous handle such as "Researcher at a university lab."
- **Hide small counts.** A line page shows "Used by N labs" only above a threshold (5 or more), so no lab can be identified.
- Personalisation, such as "lines you have", is computed only for the signed-in user and never shown to others.

---

## 4. Moderation and safety (needed from day one)

- A **report** button on every post, and an admin queue to hide a post or ban a user.
- **Rate limits** on new posts, answers and votes, using `core/ratelimit.py`.
- Posts are written in **Markdown and shown as cleaned HTML**: an allow-list of tags, so nobody can inject scripts.
- **Rule:** no patient or identifiable human-donor data in posts.
- Soft-delete posts (a `hidden` flag) so moderation can be undone.

---

## 5. Plan gating

| Plan | Access |
|---|---|
| **Bench (free)** | Read everything, ask questions, answer, vote. This brings free users in. |
| **Lab / Core** | Everything above, plus publishing protocols, saving others' protocols into their workspace, and the "Community tips" box on their own lines. |

This uses the existing helpers `has_feature`, `requires_feature` and `workspace_has`. A new feature key, such as `community_pro`, can be added to the plan feature map.

---

## 6. Technical shape

### New tables (draft)

```
CommunityLine
  id, slug (unique), name, aliases (text / JSON), species, tissue,
  cellosaurus_id (nullable), created_at

PublicProfile
  user_id (PK/FK), display_name, institution (nullable),
  anonymous (bool), verified (bool), helpful_count, created_at

Post
  id, kind ('question' | 'tip' | 'answer'),
  line_id (FK CommunityLine, nullable), parent_id (FK Post, for answers),
  author_id (FK user), title (nullable for answers), body_md,
  topic, score, accepted_answer_id (nullable), hidden (bool),
  created_at, updated_at

Vote
  user_id, post_id, value (+1 / -1), created_at     -- unique(user_id, post_id)

Report
  id, post_id, reporter_id, reason, status ('open' | 'resolved'),
  created_at, resolved_by, resolved_at

Protocol (existing, extended in stage 3)
  + is_public (bool), line_id (nullable), forked_from_id (nullable),
    save_count
```

**Matching a user's line to a community page:** normalise `CellLine.name` (lowercase, remove spaces, hyphens and dots), then match it against `CommunityLine` aliases. An optional `community_line_id` field on `CellLine` can let users fix a wrong match by hand.

**Schema changes:** there is no migration tool. New tables are created by `db.create_all()`. New columns on existing tables go into `_add_missing_columns()` in `app.py`.

### Code

- `routes/community_routes.py`, a new blueprint in the same style as the other route files. Routes:
  - `/community`: feed of the user's lines and new activity
  - `/community/lines/<slug>`: line page
  - `/community/q/new` and `/community/q/<id>`
  - `/community/post/<id>/vote`, `/report`, `/accept`
  - `/community/moderation`: admin only
  - `/community/profile`: set up the user's public identity
- `templates/community/`: feed, line page, question page, form and moderation queue.
- **Search:** Postgres full-text search on posts, with a `LIKE` fallback on SQLite, so no extra service is needed.
- **Markdown:** use `markdown` and `bleach` (or `nh3`) to produce cleaned HTML.

### Estimated size

The MVP (stages 1 and 2) is roughly the same amount of work as the cultures feature.

---

## 7. Open questions (decide before building)

1. **Who can join?** Anyone who signs up, or only verified labs (institutional email)? Open grows faster; verified gives higher quality.
2. **Names or anonymity?** Do posts show real names, or allow anonymous handles?
3. **Line list:** seed line pages from Cellosaurus (about 150k lines, open data), seed only the top ~200 common lines, or create pages only when users have the line?
4. **MVP scope:** line pages plus questions and answers first, or protocols first?
5. **Moderation:** who moderates? The answer decides how much admin tooling the first version needs.

---

## 8. Decisions log

_Record answers to the questions above here, with dates, as they are made._

| Date | Decision |
|---|---|
| | |
