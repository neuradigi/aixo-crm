# Step 7: Form tag rules, backend

**Goal:** each Meta / Google form and each website widget can give fixed tags, map choice answers
to tags, and map text answers to tags by keywords (with a fallback). The tags are applied before
the lead is created, so "Lead tagged" starts the right nurture.

Track: [README](README.md) · Layer: backend · Migration: yes (`tbl_integration_subscriptions`) · Needs steps 3, 5

## Rule shape

In `leads/schemas.py`, with `extra="forbid"` on every model:

```
TagRules
  fixed:   list[TagName]            ≤ 10
  answers: list[AnswerRule]         ≤ 20
AnswerRule
  question_key: str (1-128)
  mode: "choice" | "keywords"
  choices:  list[{answer: str ≤ 200, tags: list[TagName] ≤ 5}]          ≤ 50   (choice)
  keywords: list[{words: list[str 1-40] ≤ 20, tags: list[TagName] ≤ 5}] ≤ 20   (keywords)
  fallback_tags: list[TagName] ≤ 5
```

## Changes

1. **Pure resolver** `leads/tag_rules.py`: `resolve_intake_tags(rules, answers: dict[str, list[str]]) -> list[str]`.
   No DB access.
   - Fixed tags are always added.
   - **Choice:** each picked answer matches a row case-insensitively and adds that row's tags.
     A picked answer with no row is used as the tag itself, if it passes `TagName`.
   - **Keywords:** any `words` entry matched case-insensitively at word boundaries
     (`\b…\b`, escaped) adds that row's tags. No row matched adds `fallback_tags`.
   - A missing or empty answer adds nothing; the fallback applies only to a non-empty unmatched text.
   - Dedupe while preserving order. Drop invalid tags with a warning.
2. **Snap to existing spelling (as built).** No new data-access function:
   `leads.tag_rules.intake_tags` reads the org's tag list once (`contacts.service.list_contact_tags`,
   the same list the tag pickers use, capped at 500) and maps each tag by `normalise()`
   (lower-case words only). So "website development" and Meta's option key
   "website_development" both snap to "Website Development". Choice rows match the same way,
   because Meta's docs don't say whether an answer arrives as the option's text or its key.
   Answers are lists (a checkbox question can carry several); field mapping still reads the
   first value.
3. **Storage**
   - Migration `0261_subscription_tag_rules` (or the next free number):
     `tbl_integration_subscriptions.tag_rules JSONB NOT NULL DEFAULT '{}'`. The downgrade drops it.
   - Widget: `tbl_widget_configs.config['tag_rules']`, validated by the embed config schema
     (`embed/schemas.py`). No migration.
4. **API**
   - `PUT /api/v1/integrations/subscriptions/{id}/tag-rules`, with the same permission and org
     scoping as the mapping endpoint ([`integrations/router.py:242-278`](../../API/src/app/core/integrations/router.py#L242)).
   - Subscription reads return `tag_rules`.
   - The widget config save accepts `tag_rules`.
5. **Meta question details.** In [`meta/subscriptions.py:126`](../../API/src/app/core/integrations/meta/subscriptions.py#L126),
   request `questions{key,label,type,options}`. Keep `questions` (keys) as is and add
   `question_details: [{key, label, type, options[]}]` to the form list response, so the editor
   knows choice vs text.
6. **Apply**
   - **Meta / Google workers:** build `answers` from `field_data` (Meta) / column data (Google),
     resolve, then snap, then set `LeadCreate.contact_tags`.
   - **Widget:** [`embed/submissions.py`](../../API/src/app/core/embed/submissions.py#L97) does the
     same from the submitted fields. Any `tags` key in the public payload is **ignored**.
   - These ingest channels call with `strict_tags=False` (step 3): a person who would go over the
     cap keeps their tags, a warning is logged, and the lead is still created.
   - Create path: the tags come with the lead, so `lead.tagged` fires for each.
   - Merge path: the new tags are added to the person, and the step 5 fan-out tags the open lead.

## Tests

- **Resolver**
  - Fixed + choice + keywords combine.
  - "whatsapp" doesn't match keyword "app".
  - An unmapped choice answer becomes the tag.
  - Unmatched text gives the fallback; an empty answer gives nothing.
  - An invalid tag is dropped.
- Snap maps "website development" to the stored "Website Development".
- The Meta worker passes rule tags through `ingest`, and the created lead fires `lead.tagged` for each.
- A merge with a new tag fires `lead.tagged` for the open lead.
- A widget payload `tags` key is ignored.
- `PUT …/tag-rules` rejects an unknown key (422) and returns 404 for another org's subscription.
- Migration up and down.
