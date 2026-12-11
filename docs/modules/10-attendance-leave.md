# 10 — Attendance & Leave

## Purpose

Replace spreadsheet-based leave tracking with a fully-policied system:
admin-defined leave types, per-user balances with accrual, two-step
approvals, comp-off, WFH, BGV-style validations, holidays, and team
overlap warnings.

## Audience & roles

| Role | Capability |
|---|---|
| **admin** | Define leave types, policies, holidays, edit balances, approve anything, act-on-behalf |
| **manager** | Approve direct reports' requests; view team queue |
| **member** | Apply, withdraw, view own balances, see team-leave warnings |

## Key concepts

- **Leave type** — admin-defined catalogue entry (PL, SL, CL, WFH, comp-off, maternity, …) with quotas, accrual, restrictions.
- **Leave policy** — per leave type: L1 + optional L2 approver, auto-approve, SLA.
- **Leave balance** — per user × type × year; tracks entitled, used, pending, carried_forward.
- **Leave request** — the application; states: `pending → approved | rejected | withdrawn | cancelled`.
- **Comp-off credit** — discrete row granted by admin for a worked off-day; consumed when redeemed.
- **Holiday calendar** — admin-managed list; non-optional holidays excluded from working-day count.

## Workflows

### W1 — Admin: define leave catalogue

1. `/admin/settings/attendance` → **Leave Types** tab → **+ New Type**.
2. Set: code, name, color, kind (`leave|wfh|comp_off`),
   default_annual_quota, accrual (`upfront|monthly|quarterly|yearly`),
   carry_forward_cap, encashable, paid, allow_half_day, allow_negative,
   allow_backdate, requires_attachment_after_days, min_days, max_days,
   notice_days, gender_restriction, role_restriction.
3. Save → policy creator opens — set L1 / L2 / auto_approve / SLA.

### W2 — Admin: seed balances (CSV)

1. **Import balances** action. CSV columns: `user_email, leave_type_code,
   year, entitled, carried_forward`.
2. Capped at 5,000 rows. Preview validates emails + codes.
3. Confirm → idempotent upsert into `leave_balances`.

### W3 — Admin: define holidays

1. **Holidays** tab → date + name + optional flag + location.
2. Working-day count for any leave excludes non-optional holidays.

### W4 — Member: apply for leave

1. `/admin/attendance` → **Apply**.
2. Form: type dropdown, half-day toggle (slot 1/2 if enabled), date range,
   reason, attachments, custom fields (apply-step set).
3. Live balance preview as user picks dates.
4. On submit, server validates **all** of:
   - `end_date >= start_date`; half-day = single date with slot
   - past-date allowed only if type allows backdate (or admin acts on behalf)
   - working-day count > 0 (rejects "all weekend" requests)
   - min/max days per request
   - notice-period (waived for admin-on-behalf)
   - gender / role restriction
   - probation gate (paid leave blocked until `hire_date + probation_days`)
   - attachment required-after-days
   - comp-off credit checks (belongs to user, unconsumed, unexpired,
     covers all days requested)
   - attachment count ≤ 5
   - **overlap** — fails if dates overlap any pending/approved request
     for the same user (cancelled/rejected/withdrawn rows ignored)
5. On success: request `pending`, balance pending++; routed to L1
   approver (per policy).

### W5 — Manager: bulk decide

1. `/admin/attendance/team` shows pending queue.
2. Checkbox-select N requests → **Approve** or **Reject** with shared
   note.
3. Drawer per request shows full timeline + custom-field values +
   attachments.
4. Self-approval blocked. Bulk payload deduplicates repeated IDs.
5. On approve:
   - If policy has L2 (and threshold met) → moves to L2 queue
   - Else → final approve; balance used++ / pending--; SES email
     to applicant
6. On reject: balance pending--; SES email to applicant.

### W6 — L2 approval (when configured)

1. L2 approver gets queue entry under their `/admin/attendance/team`.
2. Same approve/reject UI; final state on their decision.
3. If L1 + L2 resolve to the same user (no-approver fallback collapse),
   the L2 step is auto-skipped.

### W7 — Edit pending request

1. Applicant opens own pending request → **Edit**.
2. Allowed fields: dates, note, attachments, custom fields.
3. `PATCH /api/leave-requests/{id}`:
   - re-runs all date validations + overlap
   - recomputes pending balance
   - writes `edited` audit step with field-level diff
   - re-notifies the **current** approver (resets staleness)

### W8 — Withdraw / cancel

| Current state | Action | Allowed by |
|---|---|---|
| `pending` | withdraw | applicant |
| `approved`, before `start_date` | cancel | applicant |
| `approved`, on/after `start_date` | cancel | admin only |

Cancellation refunds balance: pending--/used-- depending on prior state.

### W9 — Comp-off

1. Admin grants `CompOffCredit` for a worked weekend/holiday at
   `/admin/settings/attendance` → **Comp-off** tab. Sets expiry.
2. Employee redeems via standard apply form: pick `comp_off`-kind type,
   select credit, dates.
3. On approval, credit marked `consumed`. Cannot be reused.

### W10 — WFH

Same plumbing as leave but `kind=wfh`, no balance / quota by default.

### W11 — Team overlap soft-warning

When applying:

1. UI calls `GET /api/leave-requests/team-overlap?dates=…&user_id=me`.
2. Returns teammates already on leave in that window.
3. Soft warning shown, not a block.

## Screens

| URL | Audience | Purpose |
|---|---|---|
| `/admin/attendance` | All | My balance cards + history + apply |
| `/admin/attendance/team` | admin/manager | Pending queue + bulk drawer |
| `/admin/settings/attendance` | admin | Types, policies, holidays, comp-off, CSV |

## Data model

- `leave_types`, `leave_policies`, `leave_balances`, `leave_requests`,
  `leave_request_steps` (audit), `holidays`, `comp_off_credits`,
  `leave_attachments` (S3 keys).
- Custom field defs: `leave_request_apply`, `leave_request_l1`,
  `leave_request_l2`.

## APIs

- `GET/POST /api/leave-requests` — list (scoped) + apply
- `PATCH /api/leave-requests/{id}` — edit pending
- `POST /api/leave-requests/{id}/withdraw|cancel`
- `POST /api/leave-requests/decide` — bulk decide
- `GET /api/leave-requests/team-overlap`
- `GET /api/leave-balances?user_id=…&year=…`
- `POST /api/leave-balances/import` (admin, multipart CSV)
- `GET/POST/PATCH /api/leave-types`, `/api/leave-policies`,
  `/api/holidays`, `/api/comp-off-credits` (admin)

## Validations & edge cases

- **No-approver fallback**: if policy resolves to a non-existent user,
  routes to oldest active admin. If both L1 + L2 collapse to the same
  admin, the L2 step is skipped. Only fails hard when **no admin
  exists**.
- Probation: paid leave blocked until `hire_date + probation_days`.
  Unpaid leave still allowed.
- Attachments capped at 5 per request.
- SLA hours are informational — no auto-escalation cron yet.

## Notifications & emails fired

- Apply → in-app + SES to L1 approver
- Edit → in-app + SES to current approver (re-notification)
- L1 approve (L2 needed) → in-app + SES to L2 approver
- Final approve / reject / return → SES + in-app to applicant
- Withdraw → in-app to current approver

## Audit trail

`leave_request_steps` for: created, edited, l1_approved, l1_rejected,
l2_approved, l2_rejected, withdrawn, cancelled. Each carries actor +
diff JSON.

## Reports

- Team leave today / this week / this month
- Per-user balance summary
- Pending count + aging
- Type-wise consumption
- BGV-style policy-violation log (rejected for which validation)

## Configuration

All admin pages under `/admin/settings/attendance`.
