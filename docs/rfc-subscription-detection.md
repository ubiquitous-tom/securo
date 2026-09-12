# RFC — Subscription detection and price-change tracking

Status: proposed · Issue: not yet filed

## Problem

Recurring transactions in Securo are entirely hand-made. A person types
"Netflix, 12.99, monthly" into the form on the Recurring page and from then on
the app can forecast it and match real charges against it. Nothing looks at the
transaction history a workspace already has and says *this repeats — did you
mean to track it?*

The second half is worse, because it fails silently. Matching a real charge to
a known bill requires **exact** amount equality
(`recurring_match_service.py:118,197`). When Netflix goes from 10.99 to 12.99,
the charge stops matching the bill. It is not flagged as a price change; it is
simply left unlinked, and the forecast quietly keeps using the old price. The
one event a subscription tracker exists to catch is the one event the current
design cannot see.

## Approach

Two separable pieces, both riding on existing machinery.

**Detection** clusters posted transactions by merchant, infers a cadence from
the gaps between them, and writes a *candidate* — a proposal the person accepts
or rejects. Nothing is created behind their back. A rejected candidate is never
offered again.

**Price tracking** relaxes the exact-amount requirement for subscriptions only,
so a changed price still matches its bill; the difference then updates the
stored amount and is written to the history stream as a `price_changed` event.

A confirmed subscription is a `RecurringTransaction`, not a new kind of thing.
That is the load-bearing decision in this RFC: it inherits forecasting, the
Recurring page, occurrence generation and charge matching for free. The cost is
six additive columns; the alternative — a parallel `subscriptions` table — is a
second copy of scheduling logic and a second place to look.

### Why not the reconciliation engine

`reconciliation_engine.evaluate` is shaped as *one movement against a list of
candidate expectations*: a promise waiting to be confirmed. "Is this set of
twelve charges a series?" has no such asymmetry and no candidate list — it is
clustering plus periodicity. Bending `evaluate` into it costs more than writing
the scorer. `evaluate` is left untouched.

Three of its parts are reused directly, though: the JSON condition vocabulary
from `_in_scope` (`accounts.in`, `amount.min/max`, `text.contains`) for scoping
which transactions are candidates at all, the percent-tolerance amount compare
from `_amount_verdict`, and the suggestion *lifecycle* semantics — decline is
permanent, stale rows expire — from `reconciliation_suggestion_service`.

## Detection

New `backend/app/services/subscription_detection_service.py`.

**Scope.** Posted debits only (`status = 'posted'`, `type = 'debit'`), 24-month
lookback, `transfer_pair_id IS NULL` to exclude transfer legs,
`recurring_transaction_id IS NULL` to exclude anything already tracked
(which also excludes generated placeholders, since those carry the FK).

**Grouping.** `payee_id` when set; otherwise a normalized merchant key.
Normalization is the substance of this feature and lands in
`text_similarity.py`, which today holds one deliberately-unforgiving
`token_overlap` and no normalizer at all. It must fold
`NETFLIX.COM 4805*1234` and `Netflix 866-579-7172` onto one key: lowercase,
strip card fragments, phone numbers, order and reference numbers, trailing
dates and store numbers, collapse whitespace. Prefer `original_description`
(the raw bank string) over `description`, which a rule may have rewritten.

**Cadence.** Use `date`, never `effective_date` — the latter is shifted to a
bill's due date for credit-card transactions, which would distort the gaps.
Take the median gap between consecutive dates and bucket it: weekly 7±2,
biweekly 14±3, monthly 30±4, quarterly 91±10, semiannual 182±14, yearly 365±20.
These are exactly the six values `RecurringTransaction.frequency` already
accepts, so a confirmed candidate needs no translation. Require at least
60% of gaps to fall inside the matched bucket's tolerance, which tolerates the
weekend and month-length drift real billing has without accepting noise.

**Gates.** Minimum 3 occurrences. Amount coefficient of variation ≤ 15%, which
rejects the same supermarket visited monthly while still allowing genuine price
drift. A group whose merchant already matches an active `RecurringTransaction`
is skipped rather than offered as a duplicate.

**Evidence, not a percentage.** The candidate stores named signals —
`cadence_consistency`, `occurrence_count`, `amount_stability` — in a `scores`
JSONB, following what the reconciliation queue already does. A person deciding
whether this is really a subscription is served by "12 charges, 30-day gaps,
amounts within 2%" and not by "87%".

## Price changes

`recurring_match_service` gains a tolerance-aware path that engages **only**
when the bill has `is_subscription = True`. Ordinary bills keep exact-amount
matching unchanged, pinned by a regression test — this is the sibling-caller
risk in this RFC and the reason the new behaviour is gated on a column rather
than applied to the shared compare.

The new path keeps every gate `find_bill_for_incoming` already applies —
account, currency, type, date window, description scoring — and changes exactly
one: amount equality becomes amount **within ±25%** of the stored value.
A change larger than that is not treated as a price change; it falls through
unmatched and reaches the person as a fresh detection candidate instead, which
is the honest outcome when a 10.99 subscription is followed by a 400.00 charge
from the same merchant.

On a near-match:

1. Link the charge (`recurring_transaction_id`).
2. If the amount differs, copy the old value to `previous_amount`, then update
   `amount` and `amount_primary` so the forecast is immediately correct.
3. Stamp `last_price_change_at`.
4. Record the event.

The event reuses `ReconciliationEvent`. Its `detail` is free-form JSONB, its
`expectation_kind` carries no CHECK constraint, and a null `user_id` already
means *the system did this on its own*. So
`action='price_changed', expectation_kind='recurring', detail={"from": "10.99",
"to": "12.99"}` needs one widened CHECK on `action` and nothing else;
`price_changed` fits the existing `String(16)`.

This respects that table's stated restraint — it records decisions that changed
something a person can see, not everything the engine considered. A detection
scan that finds nothing writes no rows.

## Data model

New table `subscription_candidates` (migration `090`, chained from `089`):
`id, workspace_id, merchant_key, display_name, currency, account_id, cadence,
median_interval_days, latest_amount, first_seen, last_seen, occurrence_count,
scores, status(pending|confirmed|declined), resolved_at, resolved_by,
created_at`. Unique on `(workspace_id, merchant_key, currency)` so re-running
detection updates a candidate instead of duplicating it.

New join table `subscription_candidate_transactions`
(`candidate_id, transaction_id`), both FKs `ON DELETE CASCADE`, holding the
member charges that justify the proposal.

Six additive columns on `recurring_transactions`, in that same migration
`090` — they are meaningless without the candidate tables, so splitting them
into a second revision would only create an intermediate state nobody wants:

- `is_subscription` — this is a subscription, whether detected or hand-made.
  Gates the tolerance-aware match path.
- `detected` — provenance; it came from a candidate rather than the form.
- `include_in_forecast` (default true) — the bill-vs-watch choice made at
  confirm time. Filters the two places forecasting reads recurring rows:
  `dashboard_service.py:92` and `transaction_calendar_service.py:454`.
- `last_price_change_at`, `price_change_acknowledged_at` — both nullable
  timestamps. The badge is derived (`last_price_change_at >
  price_change_acknowledged_at`) rather than a third boolean that can drift out
  of step with the timestamps.
- `previous_amount` — nullable, what the price was before the last change, so
  the badge can read "was 10.99". The alternative is reading it back out of the
  event stream, which costs one query per row on a page that lists every bill;
  a column written once per price change is cheaper than a join done on every
  render.

`include_in_forecast` exists because neither current column means it.
`auto_generate` controls whether placeholder occurrences are materialized;
`is_active` means paused or archived and forecasting keys off it, so reusing
either would overload a meaning that is already load-bearing.

### No data loss

Purely additive: two new tables, six nullable-or-defaulted columns, one
widened CHECK constraint. Nothing is dropped, renamed or rewritten. Existing
recurring rows default to `is_subscription = false`, `detected = false`,
`include_in_forecast = true`, which reproduces today's behaviour exactly.
`downgrade()` drops the tables and columns and restores the CHECK.

## API

On the existing `api/recurring_transactions.py` router, prefix
`/api/recurring-transactions`.

**No module gate.** That router has none today — not per-route and not at
`include_router` — and authorizes on workspace membership via
`current_workspace` / `current_writable_workspace`. Adding `require_module` here
would start returning 404 to workspaces that reach these routes fine today, so
the new routes follow the router's existing convention instead. Writes use
`current_writable_workspace`, which is what keeps a `viewer` out.

- `POST /api/recurring-transactions/detect` — run detection, upsert candidates,
  return counts.
- `GET /api/recurring-transactions/candidates` — pending candidates with their
  evidence. The member charges are not returned: the counts and the date range
  are what the decision turns on, and a list of twelve identical Netflix rows
  is noise. The charges are reachable on the Transactions page.
- `POST /api/recurring-transactions/candidates/{id}/confirm` — body chooses
  `bill` (joins the forecast) or `watch` (tracked and price-watched, kept out of
  projections), plus optional category and account. Creates the
  `RecurringTransaction` and backfills `recurring_transaction_id` onto the
  member charges inside one savepoint, the way group settlement already works in
  `api/reconciliation.py:414`.
- `POST /api/recurring-transactions/candidates/{id}/decline` — status
  `declined`, permanently.
- `POST /api/recurring-transactions/{id}/acknowledge-price-change` — stamps
  `price_change_acknowledged_at`, clearing the badge.

Detection runs on demand. A weekly `celery-beat` entry is a two-line follow-up
if it proves wanted; it is not in this scope.

## Frontend

`frontend/src/pages/recurring.tsx` gains a "Detected subscriptions" card above
the existing table, shown only when candidates exist. Each row gives merchant,
cadence, amount, "12 charges since Sep 2025", the evidence chips, and three
actions: **Track as bill**, **Watch only**, **Not recurring**. The shape and
the shared settle-mutation pattern follow `reconciliation-queue.tsx`.

Subscription rows in the table show `↑ was 10.99` when a price change is
unacknowledged, with a dismiss that calls the acknowledge endpoint.
Per-subscription history reuses `reconciliation-history.tsx`, which needs one
entry in its action→`{icon, tone}` map and one i18n string.

Every new i18n key must be added to **all 15** locale files, not just
`en.json`. `locales/i18n.test.ts` asserts key parity in both directions — a
key in `en.json` and nowhere else fails 14 tests, and a key in one locale that
`en.json` lacks fails too. English copy is written once and pasted verbatim
into the other 14 files; the untranslated string is what the runtime fallback
would have shown anyway, and a translator can replace it in place later.

## Testing

Detection is scored against synthetic transaction sets, each pinning one
decision: clean monthly, jittery monthly (weekend drift), weekly, yearly,
a supermarket that must **not** be detected, a series already tracked, and a
declined candidate that must never be offered twice.

Normalization gets its own tests on real bank-string shapes, since it is where
this feature will actually fail.

Price changes get three: a near-match updates the amount and writes the event, a
jump beyond ±25% is not silently absorbed as a price change, and — the
regression guard — an ordinary non-subscription bill still requires exact
equality and behaves as it does today.

Then API tests per the existing `backend/tests` patterns, and frontend tests
for candidate render, confirm, decline and badge dismissal.

## Out of scope

No machine learning and no external merchant database. No cancel-this-
subscription flow. No email or push notification. No annual-spend view. Each is
a separate change if it turns out to be wanted.
