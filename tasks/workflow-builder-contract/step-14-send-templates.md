# Step 14 — Send steps: pick a template that can go out

## Goal

Email, WhatsApp and SMS steps pick their template from a list of templates the step can send.
They save only the keys the engine reads. The template is checked when the workflow goes live,
and again on every send.

## Scope

1. Engine contracts:
   - `SendEmailConfig`: `template_id`; `recipient` is the contact's email, the lead owner, the
     workflow owner, or custom.
   - `SendPhoneConfig` (WhatsApp and SMS): `template_id`; `recipient` is the contact's phone or
     custom.
   - Both have `recipient_custom` (needed for custom) and `category` (only "marketing"
     changes anything — the template decides).
   - The email editor's open / click tracking flags are gone. The engine never read them.
2. One template rule, `send_blocker` (D13, as built):
   - The template must be of the step's channel, published and turned on. WhatsApp templates
     must also be Meta-approved and need every value fillable (the step fills contact and
     company values only).
   - It is the Update Status availability rule (`template_unavailable_reason`, which now takes
     the channels to accept), so SMS templates qualify.
   - The email fill rule is **not** applied to email / SMS. Those steps fill event values
     (`{{task.title}}`, `{{invoice.number}}`, `{{appointment.location}}`), which that rule
     doesn't know, so it would skip the seeded workflows' emails. This is recorded under D13.
   - It is checked at live save with one query for every send step. The templates list takes
     `ids`, and returns the WhatsApp extension rows in the same query.
   - It is checked again on every send:
     - WhatsApp: the old checks were folded in, so the skip codes are now
       `template_wrong_channel` / `template_unavailable` / `template_not_approved`;
     - email and SMS: new; before this step, any template of any channel or status went out.
3. Custom recipient: a number like `+919876543210` is now used as is. Before, the editor
   offered it, but the number was treated as a path and never resolved.
4. User Welcome preset: the recipient is saved as `custom` + `recipient_custom: "user.email"`,
   which works the same. Loading a graph converts the old `{kind, path}` shape and the old
   recipient names.
5. Canvas:
   - The new `app-send-template-picker` lists the channel's published, turned-on templates
     (WhatsApp: approved). A WhatsApp template that needs typed-in values is shown but can't be
     picked.
   - A saved template that can't go out any more is named and blocks going live.
   - The WhatsApp and SMS editors were the same apart from the channel, so they became one
     `send-phone-editor`. SMS now has a real picker instead of a typed template UUID.
   - Facebook, Instagram, Push and Slack stay unavailable (D8) and keep their editors.

## Tests

Backend tests are written but **not run yet**. The user will run them in the later full
regression.

- `test_send_step.py`:
  - settings the engine doesn't read are refused (wrong recipient, custom without a value,
    old dict recipient, tracking flag, a variable as template);
  - a send step needs a recipient to go live;
  - going live checks the template: SMS works; refused for an email template on an SMS step,
    a draft, one that's turned off, or a WhatsApp template pending approval;
  - every send re-checks (archived, wrong channel);
  - a custom recipient can be a phone number.
- `test_preset_workflow_seeds.py`: the User Welcome recipient shape.
- `test_router.py`: the activate test publishes its template first.
- Frontend: `ng build`, eslint and prettier are clean.
- Manual:
  - Send SMS → the picker lists published SMS templates → turn on.
  - Archive that template → the next run skips the step with `template_unavailable`, and the
    editor names the template.
