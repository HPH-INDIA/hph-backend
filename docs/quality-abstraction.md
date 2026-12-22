# Quality measures abstraction

Abstractors fill in quality measures for their assigned patients in the app.
The patients come from one SharePoint workbook (the master sheet). When a
patient is finished, their row is written back to that workbook.

Code: `app/abstraction/` (API), migration `d5a8c3e1f704`, tests
`tests/test_abstraction.py`. Frontend: `hph/src/pages/abstraction/` and
`hph/src/api/abstractionApi.ts`.

## How it works

1. **An admin links the sheet.** On Quality abstraction, the admin pastes the
   SharePoint link to the workbook. The server opens it, checks it is in the
   template layout, and copies its rows into PostgreSQL.
2. **Each abstractor sees their own patients.** The sheet's
   `Assigned Abstractor` column decides who gets which patient. Each name in
   that column is linked to one login (matched automatically when a user's
   full name or first name matches exactly one person; otherwise the admin
   picks the login). The server applies this scope on every request.
3. **Abstractors enter data per measure group** and mark each group done.
   Entries save as they type. A done group is locked until it is reopened.
4. **Sync writes finished patients only.** Pressing Sync reads the workbook
   again, writes the rows of patients whose needed groups are all done, and
   saves the file. Unfinished patients are never written. An abstractor's
   sync writes their own patients; an admin's writes everyone's.

### Rules

| Topic | Rule |
|---|---|
| One sheet | Only one workbook is linked at a time. It holds every practice and abstractor. |
| Filter 0 | A measure group whose `*_FILTER` cell is `0` is not needed. It is shown, disabled, and does not count: a patient with two filters at 0 is finished at 3 of 3. A patient with every filter at 0 is finished from the start. |
| Who exists | The sheet decides which patients exist and who they are assigned to. A row removed from the sheet is removed from the app on the next read. |
| Entries in progress | The app holds them. If someone edits the same cells in Excel before the patient is synced, the app's entries win at sync. |
| Already-filled rows | When a row is first loaded, a group that already has a Measure Status in the sheet counts as done, so relinking a sheet does not reopen finished work. |
| Finding rows | Rows are matched by patient (MBI and name), not row number, so sorting or inserting rows in Excel is safe. Columns are matched by header text. |
| What is written | Only the entry columns of the finished rows, plus `Date Completed`: the day (India time) the last needed measure group was marked done. The app sets it; nobody types it, and reopening a patient clears it until they are finished again. Patient identity, practice, abstractor and filter columns are never written. Other rows and tabs are untouched. |

### No data left behind

- Before a sheet is linked, every screen is empty and says so.
- Linking a different sheet asks for confirmation, then sets the old sheet
  aside and loads the new one. Nothing from the old sheet is shown to
  anyone: patients, practices, counts and abstractor names all come from
  the linked sheet only. The new workbook is read and checked first, so a
  bad link changes nothing.
- A set-aside sheet keeps its patients and entries so it can be resumed.
  Linking it again (the same SharePoint file, or a re-uploaded copy with
  the same file name and exactly the same patients) picks up where it
  stopped, including entries never written to it. The app shows one master
  sheet only: the admin pastes its link, and pastes another to replace it.
  Set-aside sheets are not listed anywhere; they are a safety net.
- A set-aside sheet is deleted with its patients when an admin removes it,
  or automatically `ABSTRACTION_KEEP_EARLIER_SHEETS_DAYS` (default 30) days
  after it was set aside.
- Disconnecting deletes every patient of the linked sheet. If any have entries that were never
  written, the admin is told how many and must confirm discarding them.
- Patients are deleted through `ON DELETE CASCADE` from `abstraction_sheets`.
  Names from the sheet that have no login are deleted with them; names an
  admin linked to a login are kept as settings.
- The web app keeps all abstraction data under one cache tag, cleared on any
  sheet change and on sign-out.

## Roles

| Who | Sees | Can do |
|---|---|---|
| Abstractor (`Quality Abstractor` role, or any employee/lead role given the feature) | Only patients assigned to their login, their totals and per-practice counts | Enter data and mark done. Their work is saved in the database; they never touch the sheet |
| Manager | Every abstractor and patient | Same as abstractor for any patient |
| Admin, Super Admin | Everything | The only ones who read the sheet into the app and write finished patients to it (Sync); also link, change, resume and disconnect sheets, and link sheet names to logins |

Access is the `quality_abstraction` feature (read / write) in Roles &
Features. The migration grants it to manager, admin and super admin roles
and creates a `Quality Abstractor` role that has only this feature.

### Adding abstractors and mapping them

Three things have to line up for a person to see their patients. Nothing
here is matched by email.

| Link | How it is made | Who does it |
|---|---|---|
| Sheet name to app user | The name in the sheet's Assigned Abstractor column is matched to a user automatically when exactly one active user with this feature has that full name or first name. Otherwise the admin picks the user in the Abstractors table on the Quality abstraction tab. The choice is remembered for later sheets. | Automatic, or admin |
| App user to Microsoft account | Admin → Users → edit the user → Microsoft Entra sign-in: paste the person's **object ID** from the company tenant and choose member or guest. The object ID comes from IT's directory export (Entra admin centre → Users → the person → Object ID). | Admin, with the ID from IT |
| Microsoft account allowed to sign in | The person is assigned to the HPH enterprise application in Entra. | IT |

To add an abstractor: Admin → Users → New user, role `Quality Abstractor`,
login method "Microsoft only", save, then link the Microsoft identity as
above. The user's email on the account is for contact and display; sign-in
is decided by the linked object ID, so a changed or mistyped email does
not let anyone in or lock anyone out. User creation and sign-in are the
app's existing screens, unchanged by this feature. Admin password logins
are unchanged too.

### What is fixed in code and what comes from the sheet

Patients, practices, abstractor names, assignments and filters all come
from the linked sheet; none are written in the code. The only fixed part
is the template itself (`app/abstraction/template.py`): the 46 column
headings, which measure group each belongs to, its type, and the status
options. A sheet whose headings differ is refused with a message naming
the missing columns.

### Two people at once

- Only an admin syncs or re-reads, and two of those never run together: each takes a
  lock on the linked-sheet row first.
- While a sync or re-read runs, the patient rows are locked. A save made
  in that moment waits and then applies, so it is not lost and is written
  by the next sync.
- Two saves to the same patient run one after the other. The second is
  refused with "changed by someone else" if it was based on the older
  version.
- Each sync writes only its finished patients' own rows, found by MBI and
  name, onto a fresh copy of the workbook. If the workbook changed in
  SharePoint between download and upload, the upload is refused and the
  sync reads it again and retries once.
- If someone saves an older copy of the workbook over one the app has
  written, the next read notices the written entries are missing, keeps
  the app's copy and writes those rows again. Once the app has written a
  patient, the app's entries for that patient win over the sheet's cells.

Syncs already queue: the second waits on the sheet lock and starts from
the workbook the first one produced, so a separate job queue would add
nothing.

What this does not cover: the app replaces the whole file on each sync,
because Microsoft's cell-level Excel API does not accept the app-only
sign-in used here. If the workbook is open in Excel while a sync runs,
SharePoint either refuses the upload (the app reports it and keeps the
entries queued) or that Excel session may later save over it (caught and
repaired by the rule above on the next sync). Writing single cells in
place would need a Microsoft sign-in on behalf of a person or service
account; see "Not included".

## Screens

One menu entry, "Quality abstraction", open to everyone with the feature.
Each view fits one screen; tables scroll inside it.

| Who | What they get |
|---|---|
| Abstractor | One screen, no tabs: their patients, and what they finished each day beside them |
| Manager | Overview (abstractors, practices, finished per day) and Patients |
| Admin | The same, plus Master sheet (paste the link, read again, change link) and the Sync button |

Daily progress counts a patient on the day its last needed measure group
was marked done, in India time. Reopening a patient takes it off that day.
Patients that need nothing are never counted. The login each sheet name
belongs to is shown as text; an admin is offered a picker only for a name
the app could not match by itself.

## Data

| Table | Holds |
|---|---|
| `abstraction_sheets` | The one linked workbook: link, drive and item ids, last read / written times |
| `abstraction_abstractors` | A name from the sheet and the login it belongs to |
| `abstraction_patients` | One row per sheet row: entries, done flags, counts, sync state |
| `abstraction_sync_logs` | Every link, read, sync and disconnect, with who and how many rows |

MBI, name, sex and birth date are stored AES-GCM encrypted with
`ENCRYPTION_MASTER_KEY` (`identity_enc`). Rows are identified by a keyed hash
(`row_key`), as Kairon does for MBI. Practice, abstractor and the measure
entries are stored as plain JSON. All four tables follow the backend-only
access model (row level security on, no browser role grants).

## API

All under `/api/abstraction`, session cookie and CSRF as elsewhere.

| Method and path | Purpose |
|---|---|
| `GET /template` | Columns, groups and status options |
| `GET /sheet` | Whether a sheet is linked, and its details |
| `PUT /sheet` `{link, replace}` | Link or replace the sheet (admin). `409 replace_required` until `replace` is true |
| `DELETE /sheet` `{discard}` | Disconnect (admin). `409 pending_entries` until `discard` is true |
| `POST /sheet/refresh` | Read the sheet again (manager, admin) |
| `GET /dashboard?abstractorId=` | Totals, per practice, and per abstractor for oversight |
| `GET /progress?from=&to=&abstractorId=` | Patients finished per day (default the last 7 days, at most 92). An abstractor gets their own days; managers and admins get each abstractor's |
| `GET /patients?abstractorId=&practice=&status=&search=&page=` | Patients in scope |
| `GET /patients/{id}`, `PATCH /patients/{id}` `{values, done, version}` | One patient; save entries and done flags |
| `POST /sync` `{abstractorId}` | Read the sheet, write finished patients in scope |
| `GET /abstractors`, `PATCH /abstractors/{id}` `{userId}` | Sheet names and their logins |

## SharePoint access (needs IT once)

The server signs in to Microsoft Graph as the application; no person's
Microsoft account or connector is involved.

1. In the Entra app registration the backend uses (or a separate one), add
   the Microsoft Graph **application** permission `Files.ReadWrite.All` (or
   `Sites.ReadWrite.All`) and grant admin consent.
2. Set the settings below. Left empty, the `ABSTRACTION_GRAPH_*` values fall
   back to the matching `ENTRA_*` values.
3. Allow outbound HTTPS from the backend to `graph.microsoft.com` and
   `login.microsoftonline.com`.

```
ABSTRACTION_SHEET_PROVIDER=graph
ABSTRACTION_GRAPH_TENANT_ID=
ABSTRACTION_GRAPH_CLIENT_ID=
ABSTRACTION_GRAPH_CLIENT_SECRET=        # or the two certificate settings
ABSTRACTION_GRAPH_PRIVATE_KEY_FILE=
ABSTRACTION_GRAPH_CERT_THUMBPRINT=
ABSTRACTION_IDENTITY_KEY=               # random secret; keep it stable
```

Notes for IT:

- `Files.ReadWrite.All` lets the app read and write any file in the tenant.
  Narrower options (`Sites.Selected` for one site) exist but have not been
  tried with this code.
- The link the admin pastes should come from Share > Copy link on the
  workbook. Address-bar links of the form `Doc.aspx?sourcedoc=…` are not
  accepted by Graph.
- The Graph Excel cell API does not support application sign-in, so the
  server downloads the workbook, changes the finished rows, and uploads it
  with the file's version tag. If someone saved in between, it reads again
  and retries once. If the workbook is locked in Excel, sync stops with a
  message and nothing is lost: the patients stay waiting.
- Rewriting through openpyxl keeps cell values, formats, other tabs, data
  validation and conditional formatting. It does not keep charts, images or
  pivot tables, so keep those out of the master workbook.
- Replacing the content of a file protected by a sensitivity label is not
  supported by Graph with application sign-in.

### Without a tenant-wide permission: signed in as one person

`ABSTRACTION_SHEET_PROVIDER=graph_user` makes the same Graph calls as one
signed-in Microsoft person (delegated `Files.ReadWrite`) instead of as the
application. The app can then open exactly the workbooks that person owns,
and no admin consent for a tenant-wide permission is involved.

- Settings: `ABSTRACTION_GRAPH_USER_CLIENT_ID` (a public-client app
  registration with delegated `Files.ReadWrite`),
  `ABSTRACTION_GRAPH_USER_TOKEN_FILE` (where the refresh token is kept,
  encrypted with `ENCRYPTION_MASTER_KEY`) and optionally
  `ABSTRACTION_GRAPH_USER_TENANT`.
- Someone signs in once on the server:
  `flask --app run:app abstraction-microsoft-sign-in`. It prints a code to
  enter at the Microsoft device sign-in page. Run it again to switch
  account or after the sign-in expires.
- Not yet exercised against Microsoft: the device sign-in request is
  accepted, but no sign-in has been completed, so the calls made with the
  resulting token are untested.

## Rollout

How the two repositories reach production today:

- **Frontend (`hph`)**: a push to `main` runs "Deploy production" on the
  self-hosted runner, which builds the nginx image with Docker Compose.
  nginx serves the built app and proxies `/api` and `/auth` to the backend.
- **Backend (`hph-backend`)**: runs on the Google Cloud VM under systemd
  from `/opt/hph` (its own virtualenv, Gunicorn, one worker with four
  threads). Settings come from `/opt/hph/settings.json` plus Secret
  Manager, loaded by `deploy/gce/run-with-secrets.py`. The backend's
  GitHub workflow does not deploy it: it calls a reusable workflow that
  the frontend repository does not provide and has failed on every push,
  so the VM is updated by hand.
- **Migrations** are not run automatically. On the VM they are run with
  `deploy/gce/migrate-with-secrets.py`.

Steps for this feature, in this order:

1. Merge the backend branch, update the code in `/opt/hph` on the VM and
   install requirements (`requests` is the one new package).
2. Run the migration:
   `sudo -u hph /opt/hph/venv/bin/python /opt/hph/migrate-with-secrets.py`.
   It adds four tables, the `quality_abstraction` feature and the
   `Quality Abstractor` role, and changes no existing table.
3. Restart the backend service.
4. Merge the frontend branch. It deploys itself. Do this after step 3: the
   new Quality abstraction page calls endpoints the old backend does not have.
5. IT grants the Graph application permission described above to the
   existing Entra app registration (the sign-in registration requests no
   Graph permissions today, so this is a change to it; IT may prefer a
   separate registration, set through the `ABSTRACTION_GRAPH_*` names). No new settings are needed on the VM:
   the feature signs in with the tenant, client id and private key the
   Microsoft sign-in already uses. Until then the page says SharePoint
   access isn't set up, and nothing else is affected.
6. An admin creates the abstractor users (role `Quality Abstractor`; as an
   employee role it needs a project with a manager and a lead) and links
   each one's Microsoft identity by object ID, then links the sheet and checks each sheet
   name shows the right login.

To undo: redeploy the previous frontend, then run
`flask db downgrade b4e7c2a91d05` on the backend, which drops the four
tables, the feature and the role. Abstraction data is lost; the sheets are
not touched.

Things to keep stable in production: `KAIRON_IDENTITY_KEY` (or
`ABSTRACTION_IDENTITY_KEY` if set) matches sheet rows to patients, and
`ENCRYPTION_MASTER_KEY` decrypts patient identity. Changing either makes
stored abstraction data unreadable or unmatchable.

## Local demo

Uses a workbook on disk instead of SharePoint. Refused on an HTTPS origin.

```sh
# .env
ABSTRACTION_SHEET_PROVIDER=local
ABSTRACTION_LOCAL_SHEET_DIR=/absolute/path/to/hph-backend/local_abstraction

venv/bin/python scripts/seed_abstraction_demo.py
```

The script writes a mock workbook (41 made-up patients, 4 abstractors, 6
practices) and creates one admin, a manager, a lead and four abstractor
logins. Sign in as the admin and link the sheet by entering the workbook's
file name.

## Not included

- Cell-level writes through the Excel API (no whole-file upload, safe
  while the workbook is open in Excel, charts and pivots untouched). Needs
  a delegated Microsoft sign-in (a service account or the linking admin)
  with `Files.ReadWrite`, and storing its refresh token.

- Required-field checks and suggested statuses.
- An inter-rater review (IRR) workflow; the IRR column is a plain field.
- Linking sheet practices to the Practices master list.
- Sync on a schedule; it runs when someone presses Sync.
- A real SharePoint run. The Graph client is written from Microsoft's
  documentation and has not been exercised against a tenant.
