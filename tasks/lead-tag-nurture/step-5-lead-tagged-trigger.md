# Step 5: "Lead tagged" trigger, tag-removed stop, Won/Lost default

**Goal:** a workflow can start when a lead is tagged (at creation or later), is scoped to that
lead (so stop rules and once-per-lead work), stops when the tag is removed, and new
lead-triggered workflows have Won / Lost pre-ticked.

Track: [README](README.md) · Layer: backend + frontend · Migration: none · Needs step 3

## Backend

1. **Events.** In [`events/event_catalog.py`](../../API/src/app/core/events/event_catalog.py), add
   `LEAD_TAGGED = "lead.tagged"` and `LEAD_UNTAGGED = "lead.untagged"`.
   - Payload: `{lead_id, contact_id, tag, lead{…same snapshot as lead.created}, contact{id, full_name, email, phone, tags}}`.
   - `event_id`: `lead_tagged:{lead_id}:{tag}:{batch_id}` / `lead_untagged:…`. `batch_id` is a
     uuid per publish call (or the lead id at create).
2. **Publish**
   - **At create:** `create_lead` publishes one `lead.tagged` per `lead_tags` entry after
     `lead.created`.
   - **Later:** `contacts.service.publish_tag_delta` fans out.
     - For added / removed tags, load the `active` leads of the changed contacts in **one** query
       (`contact_id IN …`, through the leads DAL).
     - Publish `lead.tagged` / `lead.untagged` per (lead, tag).
     - New keyword `skip_lead_ids` so the create path doesn't double-publish for the new lead.
   - The merge path (step 3) reaches the open lead through this fan-out.
3. **Entity.** `stop_rules.entity_ref` treats `lead.tagged` / `lead.untagged` as lead events, so
   runs get `entity_type='lead'`. Lead stop rules become valid for the `lead.tagged` trigger.
4. **Trigger condition**
   - Add an `automation/event_catalog.py` entry for `lead.tagged` with condition field `tag`
     (label "Tag", ops `is any of`, value picker = org tag list) plus the same lead fields as `lead.created`.
   - **Live-tier validation** ([`graph_service.py`](../../API/src/app/core/workflows/graph_service.py)):
     a `lead.tagged` trigger must have a `tag` condition, else "Pick at least one tag".
5. **Tag-removed stop.** In `trigger_handlers._on_event`, on `lead.untagged`:
   - Load (one query, through the DAL) the lead's active runs (`pending · running · paused`)
     whose workflow trigger event is `lead.tagged`, with each workflow's trigger conditions.
   - Load the contact's current tags.
   - For each run, if **no** current tag satisfies the trigger condition (evaluate the condition
     with payload `{tag: t, …}` per tag), end it.
   - Ending reuses the existing cancel DAL: status `canceled`, outcome `canceled`,
     `end_reason='tag_removed'`, as a compare-and-set.
   - `tag_removed` has no `stop:` prefix, so `find_existing_run` does not count it, and re-adding
     the tag restarts the nurture.
6. **Run history label:** `tag_removed` shows "Stopped: tag removed".

## Frontend

- **Trigger picker:** "Lead tagged" appears through the catalog API. The trigger editor shows a
  "Tags (any of)" picker (`crm-tag-input` with org suggestions), stored as
  `{"path":"tag","op":"in","value":[…]}` in whatever shape the condition builder already uses for
  `in`.
- **`lead.created` condition builder:** "Tags given with this lead" renders `is empty` /
  `has any of` (field added in step 3).
- **Won / Lost default:** [`stop-rules.ts`](../../APP/src/app/features/user/core/workflows/stop-rules.ts)
  and `trigger-editor.component.ts`.
  - When the trigger event is set or changed to a `lead.*` event and the stop list is empty,
    pre-tick `lead_won` + `lead_lost`, minus the option equal to the trigger.
  - Never re-tick after the user unticks while the trigger is unchanged.
- **Activation hint:** when activating a `lead.tagged` workflow and the org has an active
  `lead.created` workflow, show: "Leads tagged here may also enter <name>. To avoid two nurtures,
  add the condition *Tags given with this lead is empty* to it."

## Tests

- Create with 2 tags gives 2 `lead.tagged` events.
- Tagging a person with 1 active and 1 won lead gives `lead.tagged` for the active lead only.
- A run from `lead.tagged` has entity lead; a `lead.converted` with stop rule `lead_won` ends it.
- Removing the only matching tag ends the run `tag_removed`. With condition (Website OR App) and
  both tags, removing App leaves the run running.
- Re-adding the tag after `tag_removed` starts a new run.
- Activation without a tag condition gives 422.
- The `lead.created` condition `lead_tags is empty` matches an untagged lead and not a tagged one.
- Frontend: picking `lead.created` pre-ticks Won + Lost; picking `lead.lost` pre-ticks only Won.

## Report

SQL listing active workflows on `lead.*` triggers whose `stop_rules` lack `lead_won` or
`lead_lost`. This is for the owner; nothing is rewritten.
