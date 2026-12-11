# 09 — Authentication & User Model

## Purpose

Identify who is using the system, enforce role-based access, model the
manager hierarchy that drives every approval workflow, and shepherd
candidates through their first login.

## Audience & roles

| Role | What they see |
|---|---|
| **admin** | Everything; all settings; override on every workflow |
| **manager** | Their direct reports' work; can author courses; HR for owned onboardings |
| **member** | Their own work — leave, timesheet, courses, balances |
| **candidate** | Temporary role; sees only `/onboarding`. Auto-promoted to `member` on completion. Auto-deactivated on rejection / withdrawal |

## Key concepts

- **Manager hierarchy** — self-FK on `users.manager_id`. "My reports"
  = users where I am their manager. Two-level chains used by leave
  policies (`l2_approver_kind = manager_of_manager`).
- **Profile fields** that drive workflow:
  - `gender` — gender-restricted leave (e.g. maternity)
  - `hire_date` — probation rules + user list
  - `exit_date` — set at offboarding
  - `probation_days` — paid leave blocked during probation
- **JWT** — access token ~60 min, refresh 7 days,
  concurrency-guarded refresh.

## Workflows

### W1 — Standard email/password login

1. User hits `/login` and submits email + password.
2. `POST /api/auth/login` → returns access + refresh tokens (httpOnly
   refresh cookie).
3. Client redirects: candidates → `/onboarding`; everyone else →
   `/admin`.

### W2 — Token refresh (concurrency-guarded)

1. Access token expires; an API call returns 401.
2. Client interceptor calls `/api/auth/refresh` with the cookie.
3. Multiple parallel 401s share **one** refresh attempt — the first kicks
   off, the rest wait for its result. Prevents refresh-storm during
   simultaneous tab activity.
4. New access token returned; original calls retry.

### W3 — Candidate magic-link invite

1. HR clicks **Invite candidate** in `/admin/onboarding`.
2. System creates:
   - `users` row, `role=candidate`, random throwaway password
   - `onboardings` row in `invited` state
   - `candidate_invite_tokens` row, single-use, 14-day TTL
3. SES email sent: subject + magic link
   `https://app/onboarding/accept?token=…`.
4. Candidate clicks link → `/onboarding/accept` → set password form.
5. On submit: token consumed, user logged in, redirected to `/onboarding`.

### W4 — Candidate auto-promotion

When HR clicks **Mark complete** on a candidate's onboarding (see
[13, W7](13-onboarding.md#w7)):

1. Onboarding state → `completed`.
2. User `role` flips `candidate → member`.
3. `hire_date` stamped (if not already set).
4. User now has full member access; sidebar populates.

### W5 — Candidate auto-deactivation

If onboarding goes to `rejected` or `withdrawn`:

1. User flagged `active = false`.
2. Login disabled; existing sessions invalidated on next request.
3. Admin can `reopen` to reactivate (see [13, W9](13-onboarding.md#w9)).

### W6 — Admin user CRUD

1. `/admin/settings/users` (admin only).
2. Inline-editable grid: name, email, role, manager, gender, hire_date,
   exit_date, probation_days, active flag.
3. Date columns expose date pickers for fast HR edits.
4. **+ New User** modal for direct creation (skipping candidate flow).

### W7 — Reset password

1. User clicks "Forgot password" on `/login`.
2. Email submitted → if matched, SES sends reset link with a single-use
   token (1-hour TTL).
3. Click link → set new password → tokens rotated.

### W8 — Manager reassignment

1. Admin changes a user's `manager_id` in `/admin/settings/users`.
2. Pending leave / timesheet approvals targeted at the old manager are
   **not auto-rerouted** (existing approval state preserved). New
   submissions route to the new manager.

### W9 — No-approver fallback

When a workflow approver lookup fails (e.g. admin applying with no
manager set):

1. Resolve to the oldest active admin.
2. If two roles resolve to the same person, the L2 step is collapsed.
3. Only when **no admin exists** does the request hard-fail. (Used in
   leave; see [10](10-attendance-leave.md).)

## Screens

| URL | Audience | Purpose |
|---|---|---|
| `/login` | public | Login |
| `/onboarding/accept?token=…` | public | Candidate set password |
| `/admin/profile` | All | Self-profile (limited fields) |
| `/admin/settings/users` | admin | User CRUD |

## Data model

- `users` — `id, email, password_hash, role, manager_id, gender,
  hire_date, exit_date, probation_days, active, created_at`.
- `candidate_invite_tokens` — `token, user_id, expires_at, used_at`.
- `password_reset_tokens` — same shape.
- `refresh_tokens` — opaque; rotation on use.

## APIs

- `POST /api/auth/login`
- `POST /api/auth/refresh`
- `POST /api/auth/logout`
- `POST /api/auth/forgot-password`
- `POST /api/auth/reset-password`
- `POST /api/onboarding/accept` — consume invite token, set password
- `GET/PATCH /api/me`
- `GET/POST/PATCH /api/users` (admin)

## Validations & edge cases

- Password policy: ≥ 8 chars, mixed case, digit (configurable).
- Email RFC-validated, lowercased on save.
- Manager cannot be self; admin cannot demote themselves to member if
  they are the only admin.
- Deactivating a user with pending approvals **does not** auto-reroute —
  admin must reassign manually.

## Notifications & emails fired

- Invite email (SES) — magic link
- Password reset email (SES)
- Welcome email on first login (SES, optional)
- Role change → in-app to user

## Audit trail

`activity` rows for: user created, role changed, manager changed,
deactivated, reactivated, password reset, profile edited.

## Reports

- Active headcount, by role / department / manager
- Probation expiring (next 30 days)
- Stale invites (sent > 7 days, not accepted)

## Configuration

- Password policy at `/admin/settings/security`
- Session TTLs at `/admin/settings/security`
- Default roles at `/admin/settings/users`
