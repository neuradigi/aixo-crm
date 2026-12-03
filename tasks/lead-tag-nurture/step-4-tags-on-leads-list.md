# Step 4: Tags on the leads list

**Goal:** the leads list and kanban show the person's tags and can filter by them.

Track: [README](README.md) · Layer: backend + frontend · Migration: none

## Backend

1. **List rows: no change.** The leads page already batch-loads each lead's contact through
   `POST /contacts/hydrate` (one call per page), and that response carries `tags`. The cards
   and the Tags column read them from there.
2. **Filter.** `GET /leads` and `GET /leads/export.csv` take a repeatable `tag` (any of). The
   predicate is `Contact.tags.overlap(...)`, which uses the existing GIN index.
3. Each value is validated with `TagName`. At most 20 values (422 beyond).
4. **Not in saved views.** Saved views store only the advanced-filter rules. The toolbar
   filters (Source, Remarks, Tags) aren't saved, so Tags behaves like its neighbours.
5. **Found and fixed:** `list_leads` accepted `remarks_contains` but never passed it to the
   query, so the toolbar Remarks filter had no effect.

## Frontend

- **`leads.page`:** add a "Tags" column (registered in `column-customization-menu`) showing chips.
- **`lead-card`:** at most 3 tag chips plus "+N".
- **Toolbar filter:** "Tags" multi-pick using `crm-tag-input` suggestions. It sends `tag=` per value and is persisted with the existing filter state.
- Use the existing design-refresh chip / filter components.

## Tests

- `?tag=a&tag=b` returns leads whose contact has a or b, not others.
- A row includes `contact_tags`.
- 21 tag values give 422.
- Frontend: the kanban card renders 3 chips plus "+2" for 5 tags.
