# Step 3: Tags on the New lead form

**Goal:** staff pick tags while creating a lead. The tags are saved on the person in the same
commit as the lead, before `lead.created` fires, and the event says which tags came with this lead.

Track: [README](README.md) · Layer: backend + frontend · Migration: none

## Backend

1. **Schema.** In [`leads/schemas.py:55`](../../API/src/app/core/leads/schemas.py#L55), add
   `LeadCreate.contact_tags: list[TagName] | None = Field(default=None, max_length=32)`.
   Reuse `TagName` from `contacts/schemas.py`.
2. **`create_lead`** ([`leads/service.py:200-298`](../../API/src/app/core/leads/service.py#L200))
   - Before the commit at :264, when `contact_tags` is non-empty, call
     `contacts.service.stage_tag_delta(session, org_id=…, contact_ids=[payload.contact_id], add=contact_tags, remove=[], strict=strict_tags)`.
   - New keyword `strict_tags: bool = True` on `create_lead` **and** on
     [`ingest()`](../../API/src/app/core/leads/ingest.py#L84), which passes it to `create_lead`
     and the merge path.
   - Manual `POST /leads` reaches `create_lead` through `ingest()` and keeps the default
     (strict), so a 422 rejects the whole create. Meta / Google / widget pass `False` (step 7).
   - After the commit: `publish_tag_delta(...)`, then `_publish_lead_created(...)`.
   - The `lead.created` payload gains `lead_tags` (the given tags in their stored spelling,
     taken from the staged diff and the contact's resulting list) and `contact.tags` (the full list).
3. **Merge path.** In [`leads/ingest.py:105-156`](../../API/src/app/core/leads/ingest.py#L105),
   when an open lead exists and `contact_tags` is non-empty, stage the same delta in the merge
   transaction and publish after its commit. Tags typed on the form are never dropped.
4. **Router.** In [`leads/router.py:217-250`](../../API/src/app/core/leads/router.py#L217),
   non-empty `contact_tags` requires `contacts.write` (403 otherwise). This is the same rule as
   log-update.
5. **Condition catalog.** In [`automation/event_catalog.py:211-300`](../../API/src/app/core/automation/event_catalog.py#L211)
   (`lead.created`), add `lead_tags` with the label "Tags given with this lead". The ops are
   `is empty` / `is not empty` / `has any of`, and the value picker is the org tag list. Step 5
   relies on it.
6. **Condition ops for lists.** [`events/conditions.py:60`](../../API/src/app/core/events/conditions.py#L60)
   has no list-overlap or empty-list op: `in` checks a scalar against a list, and `is_null` is
   not "empty".
   - Add `overlaps` (the payload list shares at least one value with the condition list) and
     `is_empty` (missing, null or `[]`).
   - Evaluate them in the same evaluator.
   - Expose them in the condition builder's op list for list fields only.

## Frontend

- [`lead-form-modal.component.html`](../../APP/src/app/features/user/core/leads/lead-form-modal.component.html)
  CONTACT section (create mode only):
  - Add a "Tags" row using `crm-tag-input` with `injectContactTagSuggestions()`, in the same
    pattern as `contact-form-modal.component.html:206-225`.
  - Hint: "Saved on the contact · shared across this person's leads".
  - Hidden when the user lacks `contacts.write`.
- `lead-form-modal.component.ts`: a `contact_tags` control (`string[]`). Emit it on `LeadCreate`
  **only when non-empty**. It is not sent on the contact stub.
- `leads-api.service.ts`: add `contact_tags?: string[]` to the `LeadCreate` type.
- Use the existing design-refresh components only.

## Tests

- `POST /leads` with `contact_tags` writes the tags to the contact and the lead in one commit.
- The `lead.created` payload has `lead_tags`.
- The merge path applies the tags.
- 33 tags give 422 and nothing is written.
- Without `contacts.write`, non-empty tags give 403.
- `overlaps` matches `["a","b"]` against `["b"]` and not against `["c"]`.
- `is_empty` matches missing, null and `[]`, and does not match `["a"]`.
- Frontend: the form omits `contact_tags` when none are picked and sends them when picked.
