# WORK OF AIOU

A private Flask student, case and payment management application using PostgreSQL
(Neon) for its database.
This is an independent personal-use application, not an official AIOU or government website.

## 1. Requirements
- Windows 10/11
- Python 3.10 or newer
- VS Code (optional)

## 2. First-time setup (Windows PowerShell)
Open this project folder in VS Code, set `DATABASE_URL` in `.env` to your Neon
connection string, then run:

```powershell
py -m venv venv
.\venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
python run.py
```

Run this command from the project folder containing `run.py`. Do not launch
`backend/app.py` directly; it is imported as part of the `backend` package.

If PowerShell blocks activation, run this once in the current terminal:
```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
```

In VS Code, you can also start the app with **Terminal > Run Task > Run AIOU app**. To start it directly in PowerShell without activating the virtual environment, run:
```powershell
& ".\venv\Scripts\python.exe" ".\run.py"
```

On first local launch the application creates `.env`, generates an Admin password, and prints that password in the terminal. Save it safely. The password is also stored in the local `.env` file. Vercel deployments require `DATABASE_URL` and `SECRET_KEY` in Vercel Environment Variables and never create `.env`.

## 3. Configure Operator
1. Stop the application with Ctrl+C.
2. Open `.env` in VS Code.
3. Set `OPERATOR_CNIC` to the Operator's CNIC number.
4. Set `OPERATOR_PASSWORD` to a strong password.
5. Save the file and restart `python run.py`.

The application supports exactly two account roles: Admin and Operator. There is no registration or user-creation page. Operator is initialized only when the two Operator values are configured.

## 4. Open the website
Visit: http://127.0.0.1:5000

Authenticated sessions automatically log out after 5 minutes without user activity. Mouse movement, clicks, typing, scrolling, and form interactions reset the inactivity timer.
The Dashboard and Reports calculate received totals from saved payment transactions; case-level financial totals are not treated as payment transactions.

On **Add Payment**, search by student name, roll number, or registration number, then select the exact Case ID. Matching cases are shown separately; use **Load more matching cases** when there are more than 50 results.
Each payment can also record independent **Through Whom** and **Payment Given By** names. These are stored on that payment, shown in payment history and reports, and included in Excel exports.

## 5. Bulk payments from senders
Use **Bulk Payments** to record one master receipt from a sender and allocate any portion of it to multiple individual cases. Each allocation is saved separately and increases only that case's Total Amount Received. The receipt may retain an undistributed balance that can be allocated later. Editing or deleting an allocation does not delete the master receipt or other allocations.
Each allocation also stores its own required department and purpose, plus an optional purpose description. Departments and purposes are shown in bulk payment history, student payment history, and reports. The bulk payment workbook export and import preserve these allocation-level fields.

Dashboard and report grand totals count the bulk master receipt once; allocations are not counted as additional receipts. Student-wise totals include individual payments and case allocations, while sender-wise totals use the master receipt amounts. Reports filter receipts and allocations by the receipt date, and case expenses/savings by the case Entry Date. Admins can export receipts and allocations to separate Excel sheets from **Excel Import / Export**.

## 6. Excel
Admin can import `.xlsx` files. The importer recognizes the original student headers from Book1.xlsx and the separate payment header row (`NAME`, `AMOUNT`, `DATE`, `TIME`, `PURPOSE`) when present. Payment sheets may also include `THROUGH WHOM` and `PAYMENT GIVEN BY`.
Each non-empty student row imports as a separate case. Matching name, roll number and registration number reuse one student profile; repeated cases are not skipped. Each case keeps its own department, fees, dates, status and financial amounts. Exported workbooks have separate `Students` and `Payments` sheets and include Student IDs and Case IDs so payments can be linked to the correct case.

The database stores student profiles separately from individual cases. To transfer
an existing SQLite database, configure `DATABASE_URL` and run
`python migrate_sqlite_to_postgres.py database/<file>.db` before the first app
launch. The migration script creates the PostgreSQL schema, preserves source IDs
and sequences, and refuses to import into tables that already contain records.
Legacy student/payment rows are retained in separate legacy tables rather than
being duplicated as active students or cases. The migration is not run automatically;
use an empty Neon branch.

For legacy `.xls` files, first open the file in Excel and save it as `.xlsx`.

## 7. Deploying on Vercel

The project includes a Vercel Flask entrypoint and Python 3.14 selection. Import the
GitHub repository into Vercel with the project root as the Root Directory. Vercel
detects Flask from `requirements.txt`; keep the Output Directory empty. The
`vercel.json` build command copies `frontend/static/` into Vercel's `public/` CDN
directory, while the Flask function bundles `frontend/templates/`.

Set these Production Environment Variables as secrets:
- `DATABASE_URL`: use the Neon PostgreSQL connection string, preferably its pooled
  connection endpoint.
- `SECRET_KEY`: use a long, random value; never commit it.

For Preview deployments, use a separate Neon branch/database and a different
`SECRET_KEY`. Do not point Preview deployments at production data. If you do not
have a separate database branch, leave the Preview database variable unset and
deploy changes to Production only.

The existing Neon database already contains the application schema and users.
Vercel startup intentionally does not run schema initialization or seed/reset
accounts. `ADMIN_*` and `OPERATOR_*` are only needed for local database
initialization; they are not required for this already-migrated deployment.

Vercel's default request body limit is 4.5 MB, so uploads are limited to 4 MB on
Vercel (12 MB locally). Uploaded workbooks are processed for the request only;
Excel and PDF exports are returned as downloads without being retained on the
function filesystem. PostgreSQL backups and restores are managed in Neon. Use a
private Vercel Blob store if uploaded files or generated exports must be archived.

## 8. Data and privacy
- Database: PostgreSQL via Neon; configure it with `DATABASE_URL` in `.env`
- Existing SQLite databases: `database/` (migration sources only)
- Backups: `backups/`
- Exports: `exports/`
- Imported files: `imports/`
- Keep `.env` private. Do not send it to anyone or upload it to public repositories.
- Local development binds to `127.0.0.1`. A Vercel deployment is reachable by its
  public URL, so keep account credentials strong and all environment variables private.

## 9. Important
Use Neon branches and point-in-time restore for database backups. Existing `.db`
files in `backups/` remain available to download, but database restore/export is
managed through Neon. Before importing a large workbook, keep a copy of the original file.

## 10. Project structure

```text
app.py
backend/
  app.py
  config.py
  __init__.py
frontend/
  templates/
  static/
    css/
    js/
build_vercel.py
migrate_sqlite_to_postgres.py
vercel.json
.python-version
database/
  work_of_aiou.db (optional SQLite migration source)
backups/
exports/
imports/
run.py
requirements.txt
```

The existing Flask application serves the frontend templates and assets from `frontend/`.
The case-search UI uses the authenticated JSON endpoint `/api/cases/search`; existing
form workflows remain on their established Flask routes to preserve their behavior.
Local environment, backup, import, and export paths remain at the project root and
are not part of the frontend static directory. Vercel uses transient request memory
for uploads/exports and Neon for database backup; PostgreSQL schema initialization
occurs on local startup only. SQLite migration remains a separate, manual operation.
