# 15 — Learning Management (LMS)

## Purpose

In-house Learning Management — course authoring, structured modules &
lessons, quizzes, linear progression, automated PDF certificates with
public verification, and granular per-lesson reports. Drives compliance
training, role onboarding, and ongoing skill development.

## Audience & roles

| Role | Capability |
|---|---|
| **admin** | Full CRUD on courses/quizzes/categories; manage all enrollments; see all reports |
| **manager** | Author courses, assign to direct reports, see team reports |
| **member** | Self-enroll, take courses, view own certificates |

## Key concepts

- **Course** — `title, description, category, difficulty,
  pass_threshold_pct, max_attempts, cooldown_hours, issues_certificate,
  prerequisites[], custom fields`. State `draft | published | archived`.
- **Module** — group inside a course; ordered.
- **Lesson** — content unit inside a module. Type: `text | link |
  document | video | quiz`.
- **Quiz** — separate `LmsQuiz` referenced by a `quiz`-typed lesson.
- **Enrollment** — (course, user) with `status`, `current_lesson_id`,
  `completion_percent`, `due_date`, attempts.
- **Certificate** — issued on completion if course flag set; PDF in S3
  + public verification code `BLMS-XXXXXXXXX`.
- **Linear progression** — lesson N requires 1..N-1 completed.

## Workflows

### W1 — Author a course (Content + Settings)

1. `/admin/lms` → **+ New Course**.
2. Builder at `/admin/lms/courses?id=…` with two tabs:
   - **Content** — drag-and-drop modules + lessons (`@dnd-kit`).
   - **Settings** — title, description, category, difficulty,
     `pass_threshold_pct`, `max_attempts`, `cooldown_hours`,
     `issues_certificate`, prerequisites, custom fields.
3. Add modules → add lessons → pick lesson type.
4. **Publish** flips `draft → published` (no review workflow).
5. **Archive** removes from catalogue but preserves enrollments.

### W2 — Add lessons by type

| Type | Content | Completion trigger |
|---|---|---|
| `text` | Markdown rendered in browser | "Mark complete" button |
| `link` | External URL (new tab) | "Mark complete" button |
| `document` | PDF in S3, inline viewer via presigned URL | "Mark complete" button |
| `video` | MP4 in S3, HTML5 player with progress tracking | Auto on `onEnded` or "Mark complete" |
| `quiz` | Linked `LmsQuiz` | Passing attempt |

S3-backed assets get a short-lived presigned GET via
`/api/lms/lessons/{id}/asset-url`. Server resolves the key — clients
never pass S3 keys themselves (prevents cross-course leaks). Permission
gate: must be enrolled or admin/manager.

### W3 — Author quizzes

1. `/admin/lms/quizzes` → **+ New Quiz**.
2. Settings: `pass_threshold_pct` (overrides course default),
   `time_limit_minutes`, `randomize_questions`, `randomize_answers`,
   `show_feedback` (`immediate|end|never`).
3. Question types:
   - `single_choice` — radio
   - `multi_choice` — checkbox; correct = exact set match
   - `true_false`
   - `short_answer` — text; case-insensitive exact match against
     `correct_answers`
4. Question editor accepts choices line-by-line; prefix correct answers
   with `*`.
5. Link quiz to a lesson by setting lesson type `quiz` and selecting
   the quiz id.

### W4 — Categorize courses

1. `/admin/lms/categories` (admin).
2. Tree (`parent_id` self-FK, unbounded depth).
3. Cycle detection on parent reassignment.

### W5 — Enroll learners

Three paths, all idempotent (re-assigning is a no-op):

1. **Self-enroll** — learner from `/admin/learn` catalogue.
2. **Manager-assign** — `/admin/lms/assign` bulk-pick course + users +
   due date.
3. **Admin-assign** — same UI, no role limit.

On enrollment: `current_lesson_id` is **pre-set** to the first lesson so
the **Start** button works immediately.

### W6 — Take a course

1. `/admin/learn/courses?id=…` → **Start / Continue**.
2. `/admin/learn/play?enrollmentId=…&lessonId=…` is the player.
3. Sidebar lists modules + lessons; locked rows show a lock icon.
4. Backend `can_open_lesson` walks the flat sequence — clicking ahead
   shows a "complete the previous lesson first" toast.
5. Completing a lesson stamps `completed_at` + advances
   `current_lesson_id`.

### W7 — Quiz attempt

1. `POST /api/lms/quiz-attempts/start` returns `{attempt_id, questions}`
   with **correctness fields stripped** (server never leaks correct
   answers).
2. Optional shuffle applied per quiz config.
3. `POST /api/lms/quiz-attempts/{id}/submit` grades server-side and
   returns `per_question` feedback (only if `show_feedback != never`).
4. Grading rules: single/true-false = exact; multi-choice = set
   equality; short-answer = case-insensitive exact match.
5. `attempts_used++`. Cool-down enforced (`course.cooldown_hours`).
6. After `max_attempts` exceeded, enrollment status → `failed`.

### W8 — Course completion + certificate

1. Course completes when every lesson has `completed_at`.
2. If `issues_certificate = true`:
   - `LmsCertificate` row issued with `verification_code`
     (`BLMS-XXXXXXXXX`)
   - PDF rendered via ReportLab — A4 landscape, course title, learner
     name, issue date, QR code linking to public verify page
   - PDF stored at `certificates/<cert_id>.pdf` in S3
   - If render fails (e.g. boto3 transient): cert + code still issued;
     PDF **lazy-regenerated** on first download

### W9 — Public verification

`/cert/verify?code=BLMS-XXXXXXXXX` — no auth. Returns minimal
"valid / invalid" with learner name + course title + issue date. For
LinkedIn / résumé.

### W10 — Reports

`/admin/lms/reports` has three tabs:

1. **By course (granular)** — pick a course; learner-row table with
   status, % complete, score, attempts, time, due date. Click a row →
   **learner drawer**: per-lesson checkmarks, time per lesson, attempt
   counts, best score, grouped by module.
2. **Summary** — funnel + per-course status counts.
3. **Overdue** — enrollments past `due_date`, not completed.

Manager scope: only direct reports' rows. Admin: everyone.

Backend endpoints:
- `GET /api/lms/reports/funnel`
- `GET /api/lms/reports/per-course`
- `GET /api/lms/reports/overdue`
- `GET /api/lms/reports/courses/{id}/detail` — granular drill-in
- `GET /api/lms/reports/learner/{user_id}` — flip view

## Screens

| URL | Audience | Purpose |
|---|---|---|
| `/admin/learn` | All | Catalogue + my learning + my certs |
| `/admin/learn/courses?id=…` | All | Course landing — outline + start |
| `/admin/learn/play?…` | All | Lesson player + quiz runner |
| `/admin/lms` | admin/manager | Course list |
| `/admin/lms/courses?id=…` | admin/manager | Author / builder |
| `/admin/lms/quizzes` | admin/manager | Quiz CRUD + question editor |
| `/admin/lms/categories` | admin | Category tree |
| `/admin/lms/assign` | admin/manager | Bulk-assign |
| `/admin/lms/team` | admin/manager | My reports' progress |
| `/admin/lms/reports` | admin/manager | Funnel / granular / overdue |
| `/cert/verify?code=…` | **public** | Verify a certificate |

## Data model

- `lms_courses`, `lms_modules`, `lms_lessons`
- `lms_quizzes`, `lms_quiz_questions`
- `lms_enrollments`, `lms_lesson_progress`
- `lms_quiz_attempts`, `lms_quiz_attempt_answers`
- `lms_certificates`
- `lms_categories` (self-FK tree)
- `lms_course_audits` — append-only audit
- Custom field sets: `lms_course`, `lms_lesson`, `lms_enrollment`

## APIs

- `GET/POST/PATCH /api/lms/courses`
- `GET/POST/PATCH /api/lms/lessons` (+ reorder)
- `GET/POST/PATCH /api/lms/quizzes`
- `POST /api/lms/enrollments` (single or bulk)
- `POST /api/lms/lessons/{id}/complete`
- `POST /api/lms/quiz-attempts/start`
- `POST /api/lms/quiz-attempts/{id}/submit`
- `GET /api/lms/lessons/{id}/asset-url`
- `GET /api/lms/certificates/{id}/download`
- `GET /api/lms/cert/verify?code=…` (public)
- Reports endpoints (above)

## Validations & edge cases

- Quiz start gated by enrollment + cooldown + max_attempts.
- Server **never** returns correct-answer fields in start response.
- Asset URL endpoint enforces enrollment-or-admin gate per call.
- Reordering lessons via DnD always rewrites `order` indices server-side.
- Archiving a course preserves existing enrollments; new self-enroll
  blocked.

## Notifications & emails fired

- Assigned a course → in-app + SES to learner
- Course completed → in-app to manager + admin
- Certificate issued → in-app + SES with download link
- Overdue (daily cron) → in-app to learner + manager

## Audit trail

`lms_course_audits` rows for: course/module/lesson created, updated,
deleted, reordered; enrollment assigned, started, lesson completed,
attempt started, attempt submitted, completed, failed, certificate
issued.

## Reports

See W10. Plus: completion-rate per course, per-team training compliance,
average time-to-complete, average attempts-to-pass.

## Configuration

- Categories at `/admin/lms/categories`
- Default `pass_threshold_pct`, `cooldown_hours` at
  `/admin/settings/lms`
- Custom field sets via `/admin/settings/custom-fields`
