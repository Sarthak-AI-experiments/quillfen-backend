# 17 — Reports & Analytics

## Purpose

Centralised analytics surface plus per-module embedded reports. Every
report respects role-scope: members see their own, managers see their
team, admins see everyone.

## Audience & roles

| Role | Visibility |
|---|---|
| **admin** | All rows in every report |
| **manager** | Direct reports + their own |
| **member** | Own data only |

## Report catalogue

| Module | Reports |
|---|---|
| **Leads** | By status / source / owner; loss-reason; aging; conversion funnel |
| **Companies** | Vendor performance (subs/hires/TTH); client engagement volume |
| **Candidates** | Funnel by stage; time-in-stage; vendor performance; hire/reject ratio |
| **Engagements / Interviews** | Open→filled funnel; time-to-fill; sub→intv ratio; interviewer pass-rate; lost reasons |
| **Tasks** | Open / overdue per user; completion velocity; tasks by linked entity |
| **Email / Cadences** | Cadence open/reply/book rate; step-level conversion; sender productivity |
| **Meetings** | Volume per user; by entity type; no-show rate (from interviews) |
| **Conversions** | Funnel per type; per-owner attribution; time-to-convert; reversal rate |
| **Leave** | Team today/week/month; balance summary; pending count + aging; consumption |
| **Projects** | Member roster |
| **Timesheets** | Project-totals (hours / billable hours) by date range; pending aging; submission rate |
| **Onboarding** | Funnel; per-HR workload; stuck list; BGV pipeline |
| **Offboarding** | Active funnel; time-to-finalize; stuck list; reason breakdown |
| **LMS** | Funnel; per-course breakdown; overdue; granular drill-in (per-learner per-lesson); learner-detail (per-learner all courses) |

## Workflows

### W1 — Open a report

1. `/admin/reports` is the global hub with tabs per module.
2. Each module page also exposes its own Reports tab in-context (e.g.
   `/admin/lms/reports`, `/admin/timesheets/team`).
3. Pick filter chips (date range, owner, status). URL state is
   shareable.

### W2 — Drill-in

1. Click a row in any aggregate report.
2. Opens the module-native drawer or sub-report (e.g. clicking a
   learner row in **By course (granular)** opens the per-lesson learner
   drawer).

### W3 — Export

1. Most grids expose **Export CSV** in the toolbar.
2. CSV respects the active filter set + role-scope.
3. Generated server-side (streaming) for large date ranges.

### W4 — Subscribe (roadmap)

Scheduled email digests of saved-views are a roadmap item, not
currently implemented.

## Screens

| URL | Audience | Purpose |
|---|---|---|
| `/admin/reports` | scoped | Global hub |
| `/admin/lms/reports` | manager+ | LMS-specific |
| `/admin/timesheets/team` | manager+ | Timesheet aggregates |
| `/admin/attendance/team` | manager+ | Leave aggregates |
| `/admin/onboarding` | manager+ | Onboarding funnel widgets |

## Data model

Reports are read-only views; no dedicated tables. Each query joins the
relevant module tables, applies role-scope, and aggregates.

## APIs

Per-module report endpoints — examples:

- `GET /api/timesheets/reports/project-totals?period_start=…&period_end=…`
- `GET /api/lms/reports/funnel`
- `GET /api/lms/reports/per-course`
- `GET /api/lms/reports/overdue`
- `GET /api/lms/reports/courses/{id}/detail`
- `GET /api/lms/reports/learner/{user_id}`
- `GET /api/leads/reports/funnel`
- `GET /api/leave-requests/reports/team-overview`
- `GET /api/onboardings/reports/funnel`
- `GET /api/onboardings/reports/stuck?idle_days=…`

## Validations & edge cases

- Role-scope enforced server-side; client filters are advisory.
- Empty filter sets return module defaults (e.g. current week / last 30
  days), never the entire history.
- Large date ranges (> 1 year) return a paginated payload to avoid OOM.

## Notifications & emails fired

None. Reports are read-only.

## Audit trail

None. (Underlying entities have their own audit logs.)

## Configuration

Per-module config; no global report settings yet.
