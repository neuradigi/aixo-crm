# Step 8: Form tag rules, frontend

**Goal:** owners set fixed tags, choice-to-tag rows and keyword rules per form, from the Meta
card, the Google card and the website widget editor.

Track: [README](README.md) · Layer: frontend · Migration: none · Needs step 7

## Changes

1. **New `tag-rules-editor` component**, under `settings/integrations/`, reusable. Inputs:
   `rules`, `questions: {key, label, type?, options?}[]`, `readOnly`. Output: `rulesChange`.
   - **"Always add these tags":** `crm-tag-input` with org tag suggestions.
   - **"Tags from answers":** a list of rules. Each rule has:
     - **Question:** a select from `questions`.
     - **Mode:** auto-set to **Choice** when the question has options (Meta choice types, widget
       select fields), else **Keywords**. The user can switch it.
     - **Choice mode:** one row per option (pre-filled from `options`). The answer is shown, with
       a tag picker beside it. Empty means "use the answer as the tag", which the placeholder says.
     - **Keywords mode:** rows of "If answer contains" (chip input of words) → "Add tags" (tag
       picker), plus "If nothing matches, add" (fallback tags).
   - Limits come from the step 7 schema. Errors show inline.
2. **Meta card + Google card**
   - Add a "Tags" tab/section next to the existing field mapping in
     [`field-mapping-editor.component`](../../APP/src/app/features/user/core/settings/integrations/field-mapping-editor.component.ts).
   - Meta passes `question_details`. Google passes its known columns (no options, so Keywords by
     default and Choice available manually).
   - Save calls `PUT /integrations/subscriptions/{id}/tag-rules`.
3. **Widget editor**
   - In the widget config editor ([`embed-integrations-tab`](../../APP/src/app/features/user/core/settings/tabs/embed-integrations-tab.component.ts)
     or its form-config child), add the same component.
   - Questions are the widget's fields; select fields provide their options. Saved inside the config.
4. **Plumbing:** add `tag_rules` / `question_details` types to `integrations-api.service.ts` and `embed-api.service.ts`.
5. Use the design-refresh components (dropdowns, chips, section cards) only.

## Tests

- The editor emits fixed tags, choice rows and keyword rows in the step 7 shape.
- Choice mode is selected for a question with options; Keywords mode for one without.
- An empty choice tag field emits `tags: []` (the server uses the answer).
- Read-only mode disables inputs.
- The Meta card saves through the tag-rules endpoint.
