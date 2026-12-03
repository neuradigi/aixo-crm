# Lead tag nurture: tags on new leads, a "Lead tagged" trigger, WhatsApp step upgrades, form tag rules

Client request (2026-12-02): put tags on the Add Lead form, give each service its own nurture
workflow chosen by tag, send WhatsApp alongside email in those workflows, stop nurturing when
the lead is Won or Lost, and tag Meta / Google / website leads automatically on the way in.

Owner decisions (in conversation, 2026-12-02 / 03):
- **Tags stay on the contact** (`tbl_contacts.tags`). No new tags / lead-tags tables.
- **Tags only**, no "Interested In" field. It can be added later if a per-lead service report is needed.
- **New trigger "Lead tagged".** It fires for the tags given *to this lead*, so tags left over
  from an old enquiry don't count. Removing the tag stops the nurture it started.
- **"Stop when Won / Lost" is ticked by default** on new lead-triggered workflows, and can be
  unticked. There is no "Closed" status: lead status is `active · won · lost`.
- **Form tag rules:** fixed tags per form. A choice answer maps to tags, with optional
  renaming. A text answer goes through keyword rules, with a fallback tag.
- **Repeat enquiry** while the person has an open lead: tags are added and the matching nurture
  starts on that open lead. No duplicate lead.
- Fix the five bugs found during the investigation.
- **Order:** steps 1–2 now, then finish `tasks/workflow-builder-contract`, then steps 3–8.
- **No Part C reviewer gate** (owner, 2026-12-03: "don't waste time on big reviewing"). A
  short self-review was done instead. Benchmarks are unsourced; Meta facts cite the URLs below.

## What exists today

| Concept | Shape | Cite |
|---|---|---|
| Contact tags | `tbl_contacts.tags varchar(64)[]` with a GIN index, max 32 tags per contact, `TagName` validation | [`contacts/models.py:131`](../../API/src/app/core/contacts/models.py#L131), [`contacts/schemas.py:30`](../../API/src/app/core/contacts/schemas.py#L30) |
| One tag write path | `stage_tag_delta` (row lock, flush, `strict` flag) then, after commit, `publish_tag_delta` (audit plus `contact.tag_added/removed`) | [`contacts/service.py:1484,1560`](../../API/src/app/core/contacts/service.py#L1484) |
| Tag picker | `crm-tag-input` and `injectContactTagSuggestions()`. Used on the lead page, Update Status, contacts and the inbox. **Not** on the New lead form | [`shared/forms/tag-input.component.ts`](../../APP/src/app/features/user/core/shared/forms/tag-input.component.ts) |
| Lead create | `create_lead` commits at :264, then publishes `lead.created` (payload has no tags). Reached through `ingest()` (dedup: an open lead means merge, with no event) | [`leads/service.py:200-298`](../../API/src/app/core/leads/service.py#L200), [`leads/ingest.py:84`](../../API/src/app/core/leads/ingest.py#L84) |
| Workflow enrolment | `_on_event` checks conditions, then `_maybe_start_run`, then `find_existing_run` (read then insert, **no lock**) | [`workflows/trigger_handlers.py:69-291`](../../API/src/app/core/workflows/trigger_handlers.py#L69), [`data_access.py:908`](../../API/src/app/core/workflows/data_access.py#L908) |
| Stop rules | `lead_won` / `lead_lost` / … checked on the event and before every step. Only for runs that have a lead entity (`stop_rules.entity_ref`) | [`workflows/stop_rules.py`](../../API/src/app/core/workflows/stop_rules.py), [`engine.py:614`](../../API/src/app/core/workflows/engine.py#L614) |
| WhatsApp step | Approved templates only, through the adapter directly. **No phone check, no message row, no delivery status**. Variables come from the contact and the org | [`workflows/actions/send.py:513-604`](../../API/src/app/core/workflows/actions/send.py#L513) |
| Inbox message status | `tbl_messages.delivered_at/read_at`. `failed` is not recorded | [`conversations/models.py:337`](../../API/src/app/core/conversations/models.py#L337), [`conversations/service.py:1637`](../../API/src/app/core/conversations/service.py#L1637) |
| Meta ingest | Webhook (HMAC verified), then the Celery worker. Graph fetch reads only `field_data`. Attribution stores `adgroup_id` **under `campaign_id`** | [`integrations/meta/webhook.py:220`](../../API/src/app/core/integrations/meta/webhook.py#L220), [`meta/tasks.py:136-508`](../../API/src/app/core/integrations/meta/tasks.py#L136) |
| Form mapping | `tbl_integration_subscriptions.field_mapping`. Worker reads only name / phone / email / `custom_data.*`. `custom_data` is written to **both** the contact and the lead, which 422s and **loses the lead** | [`integrations/models.py:136`](../../API/src/app/core/integrations/models.py#L136), [`meta/tasks.py:258,282,306`](../../API/src/app/core/integrations/meta/tasks.py#L258) |
| Meta form questions | Only `questions{key}` is fetched (no type, no options) | [`meta/subscriptions.py:126`](../../API/src/app/core/integrations/meta/subscriptions.py#L126) |
| Widget forms | `tbl_widget_configs.config` JSONB, with no tag defaults | [`embed/models.py:181`](../../API/src/app/core/embed/models.py#L181) |
| AI-assistant source | `LeadSource.ai_assistant` is in the PG enum, but **missing from the Python enum**, so it raises `AttributeError` | [`leads/models.py:58`](../../API/src/app/core/leads/models.py#L58), [`ai_assistants/lead_capture.py:161`](../../API/src/app/core/ai_assistants/lead_capture.py#L161) |

## What this track does

1. **Ingest fixes** (step 1)
   - Meta: real campaign / ad set / ad ids and names, plus organic, when Meta returns them.
   - Each mapped custom field is written only to the entity that owns it. A worker failure goes to the DLQ, never lost.
   - Budget / close date / stage / contact source / notes mappings are applied.
   - `ai_assistant` is added to the Python enum.
2. **Enrolment race guard** (step 2): a transaction-scoped advisory lock per (workflow, lead-or-contact) around the dedupe check and insert.
3. **Tags on the New lead form** (step 3)
   - `LeadCreate.contact_tags`, staged inside `create_lead` before its commit, on both the create and the merge path.
   - `lead.created` carries `lead_tags` and `contact.tags`.
4. **Tags on the leads list** (step 4): tags column, kanban chips, tag filter (any of).
5. **"Lead tagged" trigger** (step 5)
   - `lead.tagged` / `lead.untagged` events, with a lead entity.
   - A tag condition, required before the workflow can go live.
   - Removing a tag stops runs whose tag condition no longer matches.
   - Won / Lost is pre-ticked in the trigger editor.
   - `lead.created` gains a condition field "Tags given with this lead".
6. **WhatsApp step** (step 6)
   - Phone check (skip reason `invalid_phone`).
   - Each send recorded as an inbox message, so delivered / read / failed show in the inbox and the run history.
   - `tbl_messages.failed_at/failure_reason`.
   - Lead variables are available.
7. **Form tag rules, backend** (step 7)
   - `tag_rules` on subscriptions and widget configs, applied before the lead is created.
   - Meta questions are fetched with type and options.
8. **Form tag rules, frontend** (step 8): one `tag-rules-editor`, used by the Meta card, the Google card and the widget editor.

## What this track does NOT do

- No lead-level tags, no tags table, no tag manager (rename / merge / delete).
- No "Interested In" field.
- No "Closed" lead status.
- No campaign-based tag rules. Campaign names are *stored* (step 1), so this is cheap to add later.
- No generic webhook / Zapier lead endpoint.
- No free-form WhatsApp in workflows (templates only, so the 24h window is always respected).
- No per-service seeded workflows. Users clone *New Lead Nurture*, rename it, and set the trigger to "Lead tagged".
- No change to existing seeds or installed workflows.
- No AI classification of text answers.

## Decisions

1. **Tags stay on the contact** (owner). Campaigns, groups, chatbots, inbox and workflows already
   read them. The consequence (case below): a tag added to a person reaches every **open** lead
   of theirs.
2. **"Lead tagged" fires on tags given to a lead**, not on the person's whole tag list.
   - At create time: one `lead.tagged` per tag in `contact_tags`, even if the person already had
     it. That is how Ravi's second enquiry gets the right nurture.
   - Later: one per tag *newly* added to the person, for each of their `active` leads.
   - Events carry a lead entity, so stop rules and "once per lead" work.
3. **A tag removed ends a "Lead tagged" run only when none of the person's current tags still
   satisfies that workflow's trigger condition.**
   - The run ends `canceled`, with `end_reason='tag_removed'`. There is no `stop:` prefix, so it
     does not count as enrolled: re-adding the tag starts the nurture again from the top.
   - Runs started by other triggers are never touched.
4. **Won / Lost default is client-side.** The trigger editor pre-ticks `lead_won` + `lead_lost`
   when a lead trigger is chosen and the stop list is empty. It drops the option that equals
   the trigger (a `lead.lost` trigger pre-ticks only Won). Server validation is unchanged. No
   rewrite of existing workflows. The step 5 report gives SQL listing active lead workflows
   without them.
5. **Generic and per-service nurtures can overlap.** A lead with a service tag would get both
   *New Lead Nurture* (`lead.created`) and the service one. We don't auto-edit the seed (an org
   that tags "High Priority" would lose its only nurture). Instead `lead.created` gets the
   condition field "Tags given with this lead" (`is empty` / `has any of`). The activation dialog
   for a `lead.tagged` workflow tells the user to add "Tags given with this lead is empty" to
   the generic nurture.
6. **Tag rules never fail a lead.**
   - Rule output is validated with `TagName`; invalid tags are dropped with a warning.
   - Tags are staged with `strict=False`: a person already at the 32-tag cap (or anonymised) keeps
     their tags, the enquiry's new tags are skipped with a warning, and the lead is still created.
   - Choice answers with no mapping use the answer itself as the tag. Text answers with no
     keyword match use the fallback tags.
   - Each tag is snapped case-insensitively to an existing org tag (server-side, one query).
7. **Keyword match is case-insensitive with word boundaries**, so "app" matches "app" and
   "mobile app" but not "whatsapp".
8. **Public submissions can never set tags directly.** Only the org's configured `tag_rules`
   produce tags. `tag_rules` is editable only by whoever can edit that form's mapping.
9. **Delivery status reuses the inbox.** A workflow WhatsApp send records a `tbl_messages` row
   through the same conversations function the lead auto-send path uses (extracted, not copied).
   The step run stores `payload.message_id`. No new status table.
10. **Meta Graph fetch asks for the ad fields, and on a permission error retries once with the
    base fields.** Missing ad permissions never lose a lead. Meta's docs say ad-specific fields
    need `ads_management` plus Page permissions
    ([Retrieving leads](https://developers.facebook.com/docs/marketing-api/guides/lead-ads/retrieving/)),
    and our Meta app does not request `ads_management`, so names may be absent until it does. The
    Lead fields `ad_name, adset_id, adset_name, campaign_id, campaign_name, form_id, is_organic`
    are listed in [RestFB's Lead type](https://restfb.com/javadoc/src-html/com/restfb/types/ads/Lead.html).
    **Facebook vs Instagram is dropped (2026-12-03):** `platform` is not in Meta's Lead docs or
    RestFB, only in third-party connector docs, and asking Graph for an unknown field fails the
    whole request.
11. **Benchmarks: unsourced.** Zoho tags any record. Pipedrive puts labels on leads. HubSpot
    unenrolls on criteria. Deliberate difference: tags live on the person, and "Lead tagged"
    scopes them to the enquiry.

## Cases

- **Ravi won a video lead, then enquires about a website** (new lead tagged Website Development):
  `lead.tagged` fires only for Website Development on the new lead. The old Video Editing tag on
  the person starts nothing.
- **Ravi has an open video lead and submits the website Meta form:** the lead is merged, the
  Website Development tag is added, `lead.tagged` fires for the open lead, and the website
  nurture starts on it.
- **The same Meta lead is delivered twice:** the `external_lead_id` unique index blocks the
  second create. On the merge path the tag diff is empty, so no events fire.
- **A and B add the same tag to one person at once:** the row lock gives one diff, so one `lead.tagged` per open lead.
- **Two events enrol the same lead into a "once" workflow at once:** the advisory lock serialises them, so one run.
- **A person with two open leads is tagged from the contact page:** both leads get `lead.tagged`
  and each can enter the nurture (Decision 1 consequence, recorded).
- **The lead is Won, then a tag is added:** it is not `active`, so no `lead.tagged`, so no nurture.
- **The lead is Won mid-nurture:** the existing stop rule ends the run, and the before-step check
  blocks any queued send.
- **A tag is removed:** the run ends `tag_removed`. Re-adding it starts the nurture from the top
  (Decision 3). The same-template-same-day guard still prevents a same-day duplicate.
- **The workflow is "Lead tagged: Website OR App" and the lead has both; App is removed:** Website still matches, so the run continues.
- **A "Lead tagged" workflow has no tag condition:** draft save is OK, but activation is rejected with "Pick at least one tag".
- **Generic *New Lead Nurture* active plus a service nurture active:** the lead gets both unless
  the generic one has "Tags given with this lead is empty". The activation hint says so.
- **A Meta answer "Website Dev" is mapped to *Website Development*:** the tag is *Website Development*.
  An unmapped answer "SEO" becomes the tag *SEO*, or *SEO Services*'s spelling if it differs only in case.
- **Text answer "I need a whatsapp bot" with the rule app → Mobile App:** word boundary means no
  match, so the fallback tag applies.
- **Rules add tags to a person who would end up over 32:** their tags stay as they are, a warning is logged, and the lead is created.
- **A Meta token lacks ad permissions:** the base-field retry runs, the lead is created, and the names are missing.
- **The Meta form maps a contact-only custom field:** it is written to the contact only, and the lead is created.
- **The worker hits an unexpected error:** a DLQ row is written. Nothing is lost silently.
- **WhatsApp step for a contact with phone "12" or no phone:** skipped `invalid_phone`
  (or `no_recipient`), and the run continues to the next step.
- **WhatsApp send accepted by Meta, then a `failed` status webhook arrives:** the message gets
  `failed_at` + reason, and the run history shows "Failed: <reason>". The run is not retried.
- **Contacts merged:** runs are already repointed. Tags union (existing). The lead entity is unchanged.
- **Widget public payload includes `tags`:** ignored. Only `tag_rules` set tags.

## Tests (named before code)

- **Step 1:** Meta attribution stores `adset_id` from `adgroup_id` and `campaign_id`/names
  from Graph · a Graph permission error retries with base fields and still creates the lead · a
  `custom_data.x` defined only on contacts lands only on the contact · an unknown custom key does
  not raise and is logged · budget / close date / stage / contact.source mappings are applied · a
  worker exception writes a DLQ row · Google gets the same mapping behaviour ·
  `LeadSource.ai_assistant` round-trips.
- **Step 2:** two concurrent `_maybe_start_run` calls for the same lead on a `once` workflow create one run.
- **Step 3:** `POST /leads` with `contact_tags` adds them to the contact in the same commit · the
  `lead.created` payload has `lead_tags` · the merge path applies the tags · 33 tags give 422 and
  nothing is written · non-empty `contact_tags` without `contacts.write` gives 403 · the New lead
  form sends `contact_tags` only when tags were picked.
- **Step 4:** list `?tag=a&tag=b` returns leads whose contact has a or b · the list row includes
  `contact_tags` · the kanban card shows at most 3 chips plus "+N".
- **Step 5:**
  - create with 2 tags gives 2 `lead.tagged` · a person tag-add gives `lead.tagged` per active lead, none for won leads
  - "Lead tagged" run has entity lead, and `lead_won` ends it
  - removing the only matching tag ends the run `tag_removed`; removing one of two matching tags does not
  - re-adding a tag after `tag_removed` starts a new run
  - activating a "Lead tagged" workflow without a tag condition gives 422
  - the `lead.created` condition "lead_tags is empty" matches an untagged lead
  - the trigger editor pre-ticks Won + Lost for lead triggers
- **Step 6:**
  - invalid phone gives skip `invalid_phone`
  - a successful send creates a `tbl_messages` row and stores `payload.message_id`
  - a failed status webhook sets `failed_at` + reason
  - lead variables render in WhatsApp params
  - run history shows delivered / read / failed
- **Step 7:**
  - fixed + choice + keyword rules resolve to the expected tags
  - word-boundary keyword match; unmapped choice uses the answer; text with no match uses the fallback
  - snap to the existing case
  - Meta worker passes the rule tags into `ingest` before create
  - a widget payload `tags` key is ignored
  - `PUT /integrations/subscriptions/{id}/tag-rules` validates (`extra="forbid"`, limits) and is org-scoped (other org gives 404)
- **Step 8:** the editor saves fixed tags, choice rows and keyword rows · choice mode is offered
  when the question has options · read-only without permission.

## Steps

| # | Step | Layer | Status |
|---|---|---|---|
| 1 | [Ingest fixes + Meta ad details](step-1-ingest-fixes.md) | backend | built 2026-12-03 |
| 2 | [Enrolment race guard](step-2-enrolment-race-guard.md) | backend | built 2026-12-03 |
| — | Finish `tasks/workflow-builder-contract` (steps 6b–16) | — | still paused (owner went straight to step 3) |
| 3 | [Tags on the New lead form](step-3-tags-on-new-lead-form.md) | backend + frontend | built 2026-12-03 |
| 4 | [Tags on the leads list](step-4-tags-on-leads-list.md) | backend + frontend | built 2026-12-03 (also fixed the Remarks filter) |
| 5 | ["Lead tagged" trigger + tag-removed stop + Won/Lost default](step-5-lead-tagged-trigger.md) | backend + frontend | built 2026-12-03 |
| 6 | [WhatsApp step: phone check, message rows, delivery status](step-6-whatsapp-step.md) | backend + frontend | built 2026-12-03; lead variables skipped (owner, 2026-12-03) |
| 7 | [Form tag rules, backend](step-7-form-tag-rules-backend.md) | backend | built 2026-12-03 |
| 8 | [Form tag rules, frontend](step-8-form-tag-rules-frontend.md) | frontend | built 2026-12-03 |
