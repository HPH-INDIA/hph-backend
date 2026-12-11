# Project appraisals

Appraisals let a project's managers build a form, send it to the project's
employees and leads, and review what comes back. The code is the
`app/appraisals/` package, one sub-package per area (routes, services, schemas
and models). The scheduled work is described in
[appraisal-scheduled-jobs.md](appraisal-scheduled-jobs.md).

## Workflow

- A manager (or an admin with Create on the project) drafts a form: sections,
  questions, a period, a time window and whether leads review first. A draft
  can start blank, from a template or as a copy of an earlier form.
- The form is sent now or scheduled, to chosen roles and people. Each
  recipient gets an assignment with a deadline: 23:59 India time on the send
  date plus the window's days, or the window's fixed end.
- The employee answers (saved as they go) and submits before the deadline.
  With lead review on, a first submission goes to the lead they report to;
  otherwise, and for every resubmission, it goes to the managers.
- The lead rates and comments and sends their review to the manager, or the
  manager skips the lead's step with a reason.
- The manager reviews, may request changes (up to the form's limit of rounds),
  may share sections with an offshore reviewer through an emailed link, and
  finalises. The employee then sees the result and acknowledges it.
- Closing a form locks every appraisal on it that is not finalised. An
  appraisal whose employee later moves project, leaves or is deactivated stays
  with its form's project, stays reviewable and is flagged to reviewers.
- Every action is recorded in an append-only events table (actor, time, IP
  address); an appraisal's history is a filtered reading of it.

## Access rules

All decisions live in `app/appraisals/access.py`; hidden buttons in the
browser are never the control.

| Who | Can |
| --- | --- |
| Manager (manager role in the form's project) | Everything on the project's appraisals, including request changes and finalise |
| Lead (recorded on the assignment, or the one the employee reports to) | Their team's statuses; rate and comment on submitted forms waiting for them; never the manager's review, admin comments or offshore reviews |
| Employee | Their own assignments; the manager's review only once finalised |
| Admin | Per project grant: Read views, Write also adds admin comments, Create also builds, sends and shares offshore. Never requests changes or finalises |
| Super Admin | Read on every project; manages grants; shares templates (never deletes one) |
| Offshore reviewer | One assignment's shared sections, through a verified link; one review |

The history an appraisal's reader receives is filtered twice in
`events/history.py`: by action (a lead never sees admin or offshore entries)
and by detail key (a per-action, per-viewer allow-list, so a lead never
receives the manager's overall rating or suggested score).

## API

Every endpoint is under `/api/appraisals`, uses the existing encrypted
transport and `{status, message, data}` envelope, camel-case fields and the
items/total/page/pageSize page shape.

| Endpoint | Purpose |
| --- | --- |
| `GET /context` | The caller's projects, levels, lead role and badge counts |
| `GET`, `PATCH /grants` | List and set admin grants (Super Admin) |
| `GET`, `POST /projects/{id}/forms` | List a project's forms; create one (blank, template or copy) |
| `GET`, `PUT`, `DELETE /forms/{id}` | Read, save or delete a draft |
| `GET /forms/{id}/recipients` | The Assign step: roles, people, flags, blockers |
| `POST /forms/{id}/send` | Send now |
| `POST`, `DELETE /forms/{id}/schedule` | Schedule a send; cancel it |
| `POST /forms/{id}/close` | Close a sent form |
| `GET`, `POST /forms/{id}/deadline-extensions` | Who can be given more time; extend |
| `POST /forms/{id}/reminders` | Remind one or everyone pending |
| `GET /forms/{id}/assignments` | The responses list (a lead gets their team) |
| `GET /forms/{id}/sheet` | The project sheet rows |
| `POST /forms/{id}/template` | Save a form as a template |
| `GET /projects/{id}/templates` | A project's templates and the shared ones |
| `PATCH`, `DELETE /templates/{id}` | Share or stop sharing (Super Admin); delete |
| `GET /my/assignments` | The caller's own appraisals |
| `GET /assignments/{id}` | One appraisal, shaped for the caller |
| `PATCH /assignments/{id}/answers` | Save answers (partial, silent) |
| `POST /assignments/{id}/files`, `GET`, `DELETE /files/{id}` | File answers |
| `POST /assignments/{id}/submit` | Submit or resubmit |
| `PATCH /assignments/{id}/review` | Save the lead's or the manager's draft review |
| `POST /assignments/{id}/lead-review/send`, `.../skip` | Send or skip the lead's review |
| `POST /assignments/{id}/changes` | Request changes |
| `POST /assignments/{id}/finalise` | Finalise |
| `POST /assignments/{id}/acknowledge` | The employee acknowledges |
| `POST /assignments/{id}/admin-comments` | Add an admin comment |
| `GET /assignments/{id}/history` | The history, filtered for the caller |
| `GET`, `POST /assignments/{id}/offshore-shares` | List and create offshore shares |
| `POST /offshore-shares/{id}/resend`, `.../revoke` | Resend or revoke a link |
| `POST /offshore-review/open`, `verify`, `view`, `submit` | The public offshore page (token and secret in the body) |
| `POST /exports` | Log a PDF or Excel export made in the browser |
| `GET /notifications`, `POST /notifications/{id}/read`, `POST /notifications/read-all` | In-portal notices |

## Migrations

Applied in this order (each revises the one before):

1. `a7c3e91f5d20` seed the `appraisals` feature
2. `d5e8b2f4c613` admin grants and the events table
3. `d5f2a8c63e17` forms, sections and questions
4. `b8d41f6a2c90` assignments
5. `e4b7a1c95d38` templates and the seeded shared template
6. `e2c7a4f19b36` answers
7. `c6f1d83a4b27` file answers
8. `c3f81a6d27e4` reviews and feedback points
9. `7afd58cc7a64` offshore shares and answers
10. `f3a9c5e2b71d` change requests
11. `f7a2d9c4e815` admin comments
12. `9c4e1b7a3d52` notifications
13. `b5d8e2a9c461` reminder notices
14. `c3e7a1d94f26` acknowledgement notices

Every new table carries the row-level-security block of the recent migrations.

## Rollout

Deploy the backend before the frontend: apply the migrations, start the
updated API, then deploy the matching frontend. No existing data needs a
backfill. The offshore page is public at `/review/<token>`; the frontend's
nginx and session recording already skip it. Choose how the scheduled jobs run
in production (Celery beat or the command-line commands) as described in the
scheduled jobs note.
