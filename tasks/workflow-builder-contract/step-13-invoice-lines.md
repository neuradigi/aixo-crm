# Step 13 — Create invoice: real lines, saved together

## Goal

Create invoice drafts an invoice with the lines set up in the step. The invoice and its lines are
saved in one transaction, and the step's settings have limits the engine checks.

## Scope

1. Before this step, no invoice line was ever created:
   - The handler used the wrong line field names (`quantity` / `tax_rate`).
   - It called `add_line` with a `user_id` argument that doesn't exist.
   - It swallowed the error, so every invoice came out empty.
   - The audit row got a made-up user id.
   - The canvas saved `template_id` / `amount` / `due_in_days`, which the engine never read.
2. Engine contract (`CreateInvoiceConfig`):
   - `notes` (up to 2000 characters, may hold `{{variables}}`).
   - `lines`: 1 to 20 `InvoiceLineConfig` rows:
     - `description`: 1 to 255 characters, may hold `{{variables}}`;
     - `qty`: 1 to 1,000;
     - `unit_price`: 0 to 10,000,000, in cents;
     - `tax_pct`: 0 to 100, or none to use the company's tax rate.
   - These limits keep a whole invoice inside its 12-digit amount columns.
   - Needs `billing.write` to go live (D5).
3. Run time:
   - The lines are filled in and checked first. If any line doesn't fit, the step is skipped and
     nothing is saved.
   - `billing.service.create_draft` takes an optional `lines` argument. It saves the draft and
     its lines and works out the totals in one commit, and rolls back if that fails.
   - `add_line` and the draft share one line calculation (`_new_line`).
   - The audit row has no user when nobody is behind the run.
   - The step's output adds `invoice_total` and `line_count`.
   - The invoice's contact is still the run's contact, and the currency is still the
     company's.
4. Canvas:
   - The editor has line rows: description, quantity, unit price, tax % (blank uses the
     company's rate), and the amount before tax.
   - Add line, up to 20. Remove line. Notes.
   - A new step starts with one line.
   - Loading a graph moves the engine's old `items` rows onto `lines`. An old `amount` becomes
     one line. `template_id` / `due_in_days` / `currency` are dropped, since an invoice has no
     place for them.

## Tests

Backend tests are written but **not run yet**. The user will run them in the later full
regression.

- `test_invoice_step.py`:
  - an invoice with lines goes live;
  - one without lines saves only as a draft;
  - empty / too many lines, quantity, price (including sub-cent values), tax, an empty
    description, and the old `items` / `template_id` + `amount` shapes are refused.
- `test_record_actions.py`:
  - the invoice gets both lines with the right amounts and total, with a variable filled in;
  - a bad line saves nothing.
- Frontend: `ng build`, eslint and prettier are clean.
- Manual:
  - Create invoice → add two lines, one with tax left blank → turn on.
  - A new contact gets a draft invoice with both lines; the blank-tax line uses the
    company's tax rate.
