# 14 — Offboarding

## Purpose

Mirror image of onboarding — same plumbing, different defaults — for
when an employee leaves. Tracks resignation, knowledge transfer, asset
return, exit interview, and the HR-issued documents (relieving letter,
F&F, Form 16). Finalization deactivates the user account and stamps
`exit_date`.

## Audience & roles

| Role | Capability |
|---|---|
| **admin** | Initiate / finalize / reopen any offboarding |
| **manager** | Initiate for direct reports; HR-review queue |
| **member** | View own at `/admin/my-offboarding` |

Offboarding is **kind-discriminated** on the same shared tables as
onboarding (`kind='offboarding'`).

## Key concepts

- Reuses `onboardings`, `onboarding_documents`,
  `onboarding_doc_templates`, `onboarding_steps`, all filtered by
  `kind='offboarding'`.
- **Last working day** — `last_working_day` field; defaults today on
  finalize if unset.
- **No invite token** — the employee already has an account; the
  offboarding page lives inside the admin shell at `/admin/my-offboarding`.
- BGV is unused.

## Workflows

### W1 — Admin: initiate offboarding

1. `/admin/offboarding` → **Start Offboarding**.
2. Form: pick employee (active member only), last_working_day,
   reason category (admin-config), notes, owner.
3. State starts at `started` (skipping `invited`).
4. SES email to employee notifying of the kickoff.

### W2 — Employee: complete checklist

1. `/admin/my-offboarding` shows the active checklist.
2. Default template set (after **Seed defaults**):
   - **Employee uploads**: resignation letter, knowledge transfer
     (multi-file), asset return ack (counter-sign), exit interview
     (optional)
   - **HR provides**: relieving letter, experience letter, full & final
     settlement, Form 16 (optional)
3. Versioned uploads + same approval flow as onboarding (W3-W4 of
   [13](13-onboarding.md)).

### W3 — HR: provide outbound docs

1. HR uploads relieving letter / experience letter / F&F.
2. Employee can download from their **My Exit** page.
3. Form 16 typically follows after the financial year close — flagged
   `optional` so it doesn't block completion.

### W4 — HR: mark complete (finalization)

1. From `/admin/offboarding` drawer → **Mark Complete**.
2. System:
   - State → `completed`
   - `users.active = false` (account deactivated; existing sessions
     invalidated next request)
   - `users.exit_date` populated (= `last_working_day` if set, else
     today)
   - Audit step records the deactivation diff
   - SES farewell email (configurable)

### W5 — Admin: reopen

1. For a `completed` offboarding, admin can **Reopen**.
2. State reverts to `hr_review`.
3. User reactivated (`active=true`); `exit_date` cleared.
4. Used in rare "rescinded resignation" scenarios.

### W6 — Template management

1. `/admin/settings/onboarding-templates` (admin) — same UI; toggle
   `kind=offboarding`.
2. Seed defaults installs the offboarding-specific template list.

## Screens

| URL | Audience | Purpose |
|---|---|---|
| `/admin/offboarding` | admin/manager | HR queue + drawer |
| `/admin/my-offboarding` | leaving employee | Their own checklist |
| `/admin/settings/onboarding-templates` | admin | Templates (kind toggle) |

## Data model

Shared with onboarding, scoped via `kind='offboarding'`:

- `onboardings`
- `onboarding_documents`
- `onboarding_doc_templates`
- `onboarding_steps`

User-side: `users.exit_date`, `users.active`, `onboardings.last_working_day`.

## APIs

Same endpoints as onboarding, with `kind=offboarding` parameter or
filter:

- `POST /api/onboardings` (with kind=offboarding)
- `GET /api/onboardings?kind=offboarding&state=…`
- `POST /api/onboardings/{id}/mark-complete` — runs the finalize hook
- `POST /api/onboardings/{id}/reopen` — re-activates user
- Document endpoints identical

## Validations & edge cases

- Cannot start an offboarding on a user already in `started+` offboarding
  state.
- Finalization is irreversible without admin reopen.
- Deactivated user's pending approvals (leave/timesheet) **do not**
  auto-reroute — admin handles cleanup.
- `last_working_day` cannot be in the future at finalize (warning, not
  block — back-dated finalizes are common in practice).

## Notifications & emails fired

- Initiated → SES + in-app to employee, in-app to HR
- Document decisions → in-app + SES to employee
- HR-uploaded outbound doc available → in-app to employee
- Completed → SES farewell + in-app to admin

## Audit trail

`onboarding_steps` rows scoped to the offboarding row. Captures
deactivation diff (active true→false, exit_date null→date).

## Reports

- Active offboardings funnel
- Time-to-finalize from initiation
- Stuck list
- Reason-category breakdown (resignation, termination, …)

## Configuration

- Templates at `/admin/settings/onboarding-templates`
- Reason categories at `/admin/settings/offboarding`
- Custom fields: shared `onboarding` set, kind-discriminated where
  needed
