# Step 4: Tags on the leads list

**Goal:** the leads list and kanban show the person's tags, can filter by them, and show whether a
Meta lead came from Facebook or Instagram.

Track: [README](README.md) · Layer: backend + frontend · Migration: none

## Backend

1. **List rows.** The leads list response row gains `contact_tags: list[str]`, read from the
   already-joined contact. If the list query doesn't join the contact, add the column to the
   existing contact load. No extra round-trip per row (no N+1).
2. **Filter.** Add `tag` (repeatable, any-of) to the leads list filters in
   `leads/data_access.py` and the list endpoint. The predicate is `Contact.tags.overlap(array[...])`,
   which uses the existing GIN index. If the advanced-filter / saved-view DSL builds lead filters,
   add `contact.tags` "has any of" there too, so saved views keep it.
3. Every input value is validated with `TagName`. At most 20 values (422 beyond).

## Frontend

- **`leads.page`:** add a "Tags" column (registered in `column-customization-menu`) showing chips.
- **`lead-card`:** at most 3 tag chips plus "+N".
- **Toolbar filter:** "Tags" multi-pick using `crm-tag-input` suggestions. It sends `tag=` per value and is persisted with the existing filter state.
- **Meta platform badge:** when `attribution.platform` is `ig`, show "Meta Ads · Instagram";
  when it is `fb`, show "Meta Ads · Facebook"; otherwise keep the existing badge. Applies to the
  lead card and lead detail.
- Use the existing design-refresh chip / filter components.

## Tests

- `?tag=a&tag=b` returns leads whose contact has a or b, not others.
- A row includes `contact_tags`.
- 21 tag values give 422.
- Frontend: the kanban card renders 3 chips plus "+2" for 5 tags.
