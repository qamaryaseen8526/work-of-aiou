if not __package__:
    raise SystemExit("Run the application from the project root with `python run.py`.")

import os, secrets, io
import time
from datetime import datetime, date
from decimal import Decimal, InvalidOperation
from functools import wraps
from pathlib import Path

import psycopg
from flask import (Flask, render_template, request, redirect, url_for, session,
                   flash, send_file, abort, jsonify)
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename
from dotenv import load_dotenv
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill, Alignment
from reportlab.lib.pagesizes import A4, landscape
from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
from reportlab.lib import colors
from reportlab.lib.styles import getSampleStyleSheet

from .config import (
    BACKUP_DIRECTORY,
    EXPORT_DIRECTORY,
    FRONTEND_ROOT,
    IMPORT_DIRECTORY,
    MAX_CONTENT_LENGTH_BYTES,
    PROJECT_ROOT,
    SESSION_IDLE_TIMEOUT_SECONDS,
)
from .pgdb import db, create_schema

ROOT = PROJECT_ROOT
IS_VERCEL = os.getenv("VERCEL") == "1"
if not IS_VERCEL:
    for folder in ["database", "backups", "exports", "imports"]:
        (ROOT / folder).mkdir(exist_ok=True)

ENV_PATH = ROOT / ".env"
if not ENV_PATH.exists() and not IS_VERCEL:
    generated_admin_password = secrets.token_urlsafe(14)
    generated_secret = secrets.token_urlsafe(40)
    ENV_PATH.write_text(
        "ADMIN_USERNAME=admin\n"
        f"ADMIN_PASSWORD={generated_admin_password}\n"
        "OPERATOR_CNIC=ENTER_YOUR_CNIC\n"
        "OPERATOR_PASSWORD=CHANGE_THIS_OPERATOR_PASSWORD\n"
        "DATABASE_URL=\n"
        f"SECRET_KEY={generated_secret}\n",
        encoding="utf-8"
    )
    print("\n" + "=" * 60)
    print("WORK OF AIOU - INITIAL ADMIN CREDENTIALS")
    print("Username: admin")
    print(f"Password: {generated_admin_password}")
    print("Save this password safely. It is also stored in your local .env file.")
    print("=" * 60 + "\n")

if ENV_PATH.exists():
    load_dotenv(ENV_PATH, override=not IS_VERCEL)
if IS_VERCEL and not os.getenv("DATABASE_URL"):
    raise RuntimeError("DATABASE_URL must be configured in the Vercel project.")
if IS_VERCEL and not os.getenv("SECRET_KEY"):
    raise RuntimeError("SECRET_KEY must be configured in the Vercel project.")

app = Flask(
    __name__,
    template_folder=str(FRONTEND_ROOT / "templates"),
    static_folder=None if IS_VERCEL else str(FRONTEND_ROOT / "static"),
    static_url_path="/static",
)
if IS_VERCEL:
    app.add_url_rule("/static/<path:filename>", endpoint="static", build_only=True)
app.secret_key = os.getenv("SECRET_KEY") or secrets.token_urlsafe(40)
SESSION_IDLE_TIMEOUT_MESSAGE = "Your session has expired due to 5 minutes of inactivity. Please log in again."
app.config.update(
    MAX_CONTENT_LENGTH=MAX_CONTENT_LENGTH_BYTES,
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SECURE=IS_VERCEL,
    SESSION_COOKIE_SAMESITE="Lax",
)

STUDENT_FIELDS = [
    "NAME", "PROGRAM", "ROLL NUMBER", "REG. NUMBER", "DEPARTMENT",
    "TRANSCRIPT", "DUPLICATE TRANSCRIPT", "DEGREE", "DUPLICATE DEGREE",
    "VERIFICATION", "NOC", "NAME CORRECTION", "OTHER ISSUE", "FEE",
    "OTHER EXPENSE", "TOTAL EXPENSE", "TOTAL AMOUNT RECEIVED", "SAVINGS",
    "ENTRY DATE", "REFRENCE", "THROUGH WHOM", "CASE SUBMITTED DATE", "STATUS"
]
PAYMENT_FIELDS = [
    "NAME", "AMOUNT", "DATE", "TIME", "PURPOSE", "THROUGH WHOM", "PAYMENT GIVEN BY"
]
PURPOSES = ["NAME", "TRANSCRIPT", "DUPLICATE TRANSCRIPT", "DEGREE",
            "DUPLICATE DEGREE", "VERIFICATION", "NOC", "NAME CORRECTION", "OTHER ISSUE"]
ALLOCATION_DEPARTMENTS = [
    "EXAMINATION", "ADMISSION", "FACILITATION CENTRE", "OTHER DEPARTMENT",
]
ALLOCATION_PURPOSES = [
    "TRANSCRIPT", "DUPLICATE TRANSCRIPT", "DEGREE", "DUPLICATE DEGREE",
    "VERIFICATION", "NOC", "NAME CORRECTION / FATHER NAME CORRECTION",
    "OTHER ISSUE",
]
STATUSES = ["Pending", "In Progress", "Completed", "Rejected"]

def identity_key(name, roll_number, reg_number):
    return repr(tuple(
        "" if value is None else str(value).strip().casefold()
        for value in (name, roll_number, reg_number)
    ))

def ensure_case_numbers(con):
    con.execute(
        "INSERT OR IGNORE INTO case_number_state(id,next_number,initialized) VALUES(1,1,0)"
    )
    state = con.execute(
        "SELECT initialized FROM case_number_state WHERE id=1"
    ).fetchone()
    if not state or not state["initialized"]:
        rows = con.execute(
            """SELECT case_id FROM cases
               ORDER BY COALESCE(created_at,''), case_id ASC"""
        ).fetchall()
        for number, row in enumerate(rows, start=1):
            con.execute(
                "UPDATE cases SET case_number=? WHERE case_id=?",
                (number, row["case_id"]),
            )
        con.execute(
            "UPDATE case_number_state SET next_number=?, initialized=1 WHERE id=1",
            (len(rows) + 1,),
        )
    else:
        max_number = con.execute(
            "SELECT COALESCE(MAX(case_number),0) FROM cases"
        ).fetchone()[0]
        con.execute(
            "UPDATE case_number_state SET next_number=? WHERE id=1",
            (max(max_number + 1, con.execute(
                "SELECT next_number FROM case_number_state WHERE id=1"
            ).fetchone()[0]),),
        )

def init_db():
    with db() as con:
        create_schema(con)
        ensure_case_numbers(con)
        admin_user = os.getenv("ADMIN_USERNAME", "admin")
        admin_pass = os.getenv("ADMIN_PASSWORD", "")
        if admin_pass:
            row = con.execute("SELECT id FROM users WHERE role='admin'").fetchone()
            if row:
                con.execute("UPDATE users SET username=?, password_hash=? WHERE role='admin'",
                            (admin_user, generate_password_hash(admin_pass)))
            else:
                con.execute("INSERT INTO users(username,display_name,role,password_hash) VALUES(?,?,?,?)",
                            (admin_user, "Admin", "admin", generate_password_hash(admin_pass)))
        op_cnic = os.getenv("OPERATOR_CNIC", "").strip()
        op_pass = os.getenv("OPERATOR_PASSWORD", "")
        if op_cnic and op_pass and op_cnic != "ENTER_YOUR_CNIC" and op_pass != "CHANGE_THIS_OPERATOR_PASSWORD":
            existing = con.execute("SELECT id FROM users WHERE role='operator'").fetchone()
            if existing:
                con.execute("UPDATE users SET username=?, password_hash=? WHERE role='operator'",
                            (op_cnic, generate_password_hash(op_pass)))
            else:
                con.execute("INSERT INTO users(username,display_name,role,password_hash) VALUES(?,?,?,?)",
                            (op_cnic, "Operator", "operator", generate_password_hash(op_pass)))

def log_action(action, details=""):
    with db() as con:
        con.execute("INSERT INTO activity_logs(username,action,details,created_at) VALUES(?,?,?,?)",
                    (session.get("username", "system"), action, details, datetime.now().isoformat(timespec="seconds")))

def payment_summary(con, start="", end=""):
    filters = []
    receipt_filters = []
    args = []
    if start:
        filters.append("payment_date>=?")
        receipt_filters.append("payment_date>=?")
        args.append(start)
    if end:
        filters.append("payment_date<=?")
        receipt_filters.append("payment_date<=?")
        args.append(end)
    where = " WHERE " + " AND ".join(filters) if filters else ""
    receipt_where = " WHERE " + " AND ".join(receipt_filters) if receipt_filters else ""
    individual_total = con.execute(
        "SELECT COALESCE(SUM(amount),0) FROM payments" + where, args
    ).fetchone()[0]
    bulk_total = con.execute(
        "SELECT COALESCE(SUM(amount_received),0) FROM bulk_payment_receipts" + receipt_where,
        args,
    ).fetchone()[0]
    purpose_totals = {
        row["purpose"]: float(row["amount"] or 0)
        for row in con.execute(
            """SELECT purpose,COALESCE(SUM(amount),0) AS amount
               FROM payments""" + where + " GROUP BY purpose ORDER BY purpose",
            args,
        ).fetchall()
    }
    bulk_purposes = con.execute(
        """SELECT COALESCE(NULLIF(a.allocation_purpose,''),
                           NULLIF(a.purpose,''),'Bulk Allocation') AS purpose,
                  COALESCE(SUM(a.amount),0) AS amount
           FROM bulk_payment_allocations a
           JOIN bulk_payment_receipts r ON r.id=a.receipt_id""" +
        (" WHERE " + " AND ".join(
            clause.replace("payment_date", "r.payment_date") for clause in receipt_filters
        ) if receipt_filters else "") +
        """ GROUP BY COALESCE(NULLIF(a.allocation_purpose,''),
                             NULLIF(a.purpose,''),'Bulk Allocation')""",
        args,
    ).fetchall()
    for row in bulk_purposes:
        purpose_totals[row["purpose"]] = purpose_totals.get(row["purpose"], 0) + float(row["amount"] or 0)
    remaining = con.execute(
        """SELECT COALESCE(SUM(MAX(0,r.amount_received-COALESCE(a.distributed,0))),0)
           FROM bulk_payment_receipts r
           LEFT JOIN (
               SELECT receipt_id,SUM(amount) AS distributed
               FROM bulk_payment_allocations GROUP BY receipt_id
           ) a ON a.receipt_id=r.id""" + receipt_where,
        args,
    ).fetchone()[0]
    if remaining:
        purpose_totals["Undistributed Balance"] = (
            purpose_totals.get("Undistributed Balance", 0) + float(remaining)
        )
    return float(individual_total or 0) + float(bulk_total or 0), purpose_totals

def bulk_receipt_snapshot(con, receipt_id):
    return con.execute(
        """SELECT r.*,COUNT(a.id) AS allocation_count,
                  COALESCE(SUM(a.amount),0) AS total_distributed,
                  MAX(0,r.amount_received-COALESCE(SUM(a.amount),0)) AS remaining_balance
           FROM bulk_payment_receipts r
           LEFT JOIN bulk_payment_allocations a ON a.receipt_id=r.id
           WHERE r.id=? GROUP BY r.id""",
        (receipt_id,),
    ).fetchone()

def allocated_cents(con, receipt_id, exclude_allocation_id=None):
    sql = "SELECT amount FROM bulk_payment_allocations WHERE receipt_id=?"
    args = [receipt_id]
    if exclude_allocation_id is not None:
        sql += " AND id<>?"
        args.append(exclude_allocation_id)
    return sum(int(round(float(row["amount"] or 0) * 100)) for row in con.execute(sql, args))

def insert_bulk_allocation(con, receipt_id, allocation):
    amount = allocation["amount_cents"] / 100
    con.execute(
        """INSERT INTO bulk_payment_allocations(
               receipt_id,case_id,amount,purpose,department,allocation_purpose,created_at
           ) VALUES(?,?,?,?,?,?,?)""",
        (receipt_id, allocation["case_id"], amount, allocation["description"],
         allocation["department"], allocation["allocation_purpose"],
         datetime.now().isoformat(timespec="seconds")),
    )
    con.execute(
        """UPDATE cases
           SET total_amount_received=COALESCE(total_amount_received,0)+?
           WHERE case_id=?""",
        (amount, allocation["case_id"]),
    )

def logged_in(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not session.get("user_id"):
            return redirect(url_for("login"))
        return fn(*args, **kwargs)
    return wrapper

def admin_only(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not session.get("user_id"):
            return redirect(url_for("login"))
        if session.get("role") != "admin":
            abort(403)
        return fn(*args, **kwargs)
    return wrapper

@app.before_request
def csrf_guard():
    if request.method == "POST" and request.endpoint not in (None,):
        token = session.get("_csrf")
        supplied = request.form.get("_csrf")
        if not token or not supplied or not secrets.compare_digest(token, supplied):
            abort(400, "Invalid or missing security token. Refresh the page and try again.")
    if session.get("user_id") and request.endpoint != "static":
        now = time.time()
        last_activity = session.get("last_activity")
        if (
            not isinstance(last_activity, (int, float))
            or now - last_activity >= SESSION_IDLE_TIMEOUT_SECONDS
        ):
            session.clear()
            flash(SESSION_IDLE_TIMEOUT_MESSAGE, "danger")
            return redirect(url_for("login"))
        if request.endpoint != "session_expired":
            session["last_activity"] = now

@app.context_processor
def inject_globals():
    if "_csrf" not in session:
        session["_csrf"] = secrets.token_urlsafe(24)
    return dict(current_user=session.get("display_name"), current_role=session.get("role"),
                csrf_token=session.get("_csrf"), purposes=PURPOSES, statuses=STATUSES,
                allocation_departments=ALLOCATION_DEPARTMENTS,
                allocation_purposes=ALLOCATION_PURPOSES,
                session_timeout_ms=SESSION_IDLE_TIMEOUT_SECONDS * 1000,
                vercel_deployment=IS_VERCEL,
                max_upload_size_mb=MAX_CONTENT_LENGTH_BYTES // (1024 * 1024))

def clean_float(value):
    try:
        return float(str(value or "0").replace(",", "").strip() or 0)
    except ValueError:
        return 0.0

def money_to_cents(value):
    try:
        amount = Decimal(str(value or "").replace(",", "").strip())
        quantized = amount.quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        raise ValueError("Enter a valid amount with no more than two decimal places.")
    if not amount.is_finite() or amount != quantized or amount <= 0:
        raise ValueError("Amounts must be greater than zero and have at most two decimal places.")
    return int(quantized * 100)

def bulk_form_rows(form):
    case_ids = form.getlist("case_id[]")
    labels = form.getlist("case_label[]")
    amounts = form.getlist("allocation_amount[]")
    purposes = form.getlist("allocation_purpose[]")
    departments = form.getlist("allocation_department[]")
    descriptions = form.getlist("allocation_description[]")
    row_count = max(len(case_ids), len(labels), len(amounts), len(purposes),
                    len(descriptions),
                    len(departments), 0)
    return [
        {
            "case_id": case_ids[index] if index < len(case_ids) else "",
            "case_label": labels[index] if index < len(labels) else "",
            "amount": amounts[index] if index < len(amounts) else "",
            "purpose": purposes[index] if index < len(purposes) else "",
            "description": descriptions[index] if index < len(descriptions) else "",
            "department": departments[index] if index < len(departments) else "",
        }
        for index in range(row_count)
    ]

def validate_bulk_rows(rows):
    validated = []
    for row in rows:
        case_id = str(row["case_id"]).strip()
        amount = str(row["amount"]).strip()
        purpose = str(row.get("purpose", "")).strip()
        description = str(row.get("description", "")).strip()
        department = str(row.get("department", "")).strip()
        label = str(row["case_label"]).strip()
        if not any((case_id, amount, purpose, description, label, department)):
            continue
        if not case_id:
            raise ValueError("Select a student case for every allocation.")
        try:
            case_id = int(case_id)
        except ValueError:
            raise ValueError("Select a valid student case for every allocation.")
        if department not in ALLOCATION_DEPARTMENTS:
            raise ValueError("Select a department for every allocation.")
        if purpose not in ALLOCATION_PURPOSES:
            raise ValueError("Select a purpose for every allocation.")
        validated.append({
            "case_id": case_id,
            "amount_cents": money_to_cents(amount),
            "allocation_purpose": purpose,
            "description": description,
            "department": department,
        })
    return validated

def bulk_case_labels(con, rows):
    ids = []
    for row in rows:
        try:
            case_id = int(row["case_id"])
        except (ValueError, TypeError):
            continue
        if case_id > 0:
            ids.append(case_id)
    if not ids:
        return rows
    placeholders = ",".join("?" for _ in set(ids))
    cases = con.execute(
        f"""SELECT c.case_id,c.case_number,s.name,s.roll_number,s.reg_number,c.program,c.department
            FROM cases c JOIN students s ON s.id=c.student_id
            WHERE c.case_id IN ({placeholders})""",
        list(dict.fromkeys(ids)),
    ).fetchall()
    labels = {
        row["case_id"]: " · ".join(
            value for value in (
                f"Case #{row['case_number']} — {row['name']}",
                f"Roll: {row['roll_number']}" if row["roll_number"] else "",
                f"Reg: {row['reg_number']}" if row["reg_number"] else "",
                row["program"] or "",
                row["department"] or "",
            ) if value
        )
        for row in cases
    }
    labeled_rows = []
    for row in rows:
        try:
            case_id = int(row["case_id"])
        except (ValueError, TypeError):
            case_id = None
        label = row["case_label"] or labels.get(case_id, "")
        labeled_rows.append({**row, "case_label": label})
    return labeled_rows

def clean_amount_or_text(value):
    raw = str(value or "").replace(",", "").strip()
    return raw or "0"

def student_values(form):
    values = {}
    for f in STUDENT_FIELDS:
        raw = form.get(f, "").strip()
        if f == "NAME":
            values["name"] = raw
        elif f == "ROLL NUMBER":
            values["roll_number"] = raw
        elif f == "REG. NUMBER":
            values["reg_number"] = raw
        elif f == "ENTRY DATE":
            values["entry_date"] = raw
        elif f == "CASE SUBMITTED DATE":
            values["case_submitted_date"] = raw
        elif f == "THROUGH WHOM":
            values["through_whom"] = raw
        elif f == "REFRENCE":
            values["refrence"] = raw
        elif f == "OTHER EXPENSE":
            values["other_expense"] = clean_amount_or_text(raw)
        elif f == "FEE":
            values["fee"] = clean_amount_or_text(raw)
        elif f in ("TOTAL EXPENSE", "TOTAL AMOUNT RECEIVED", "SAVINGS"):
            values[f.lower().replace(" ", "_")] = clean_float(raw)
        else:
            key = f.lower().replace(" ", "_")
            values[key] = raw
    return values

def get_or_create_profile(con, name, roll_number, reg_number, existing_profile_id=None):
    key = identity_key(name, roll_number, reg_number)
    profile = con.execute(
        "SELECT id FROM students WHERE identity_key=? ORDER BY id LIMIT 1", (key,)
    ).fetchone()
    if profile:
        profile_id = profile["id"]
        con.execute(
            "UPDATE students SET name=?,roll_number=?,reg_number=? WHERE id=?",
            (name, roll_number, reg_number, profile_id),
        )
        return profile_id

    if existing_profile_id:
        case_count = con.execute(
            "SELECT COUNT(*) FROM cases WHERE student_id=?", (existing_profile_id,)
        ).fetchone()[0]
        if case_count <= 1:
            con.execute(
                """UPDATE students SET name=?,roll_number=?,reg_number=?,identity_key=?
                   WHERE id=?""",
                (name, roll_number, reg_number, key, existing_profile_id),
            )
            return existing_profile_id

    cursor = con.execute(
        """INSERT INTO students(name,roll_number,reg_number,identity_key,created_at)
           VALUES(?,?,?,?,?)""",
        (name, roll_number, reg_number, key, datetime.now().isoformat(timespec="seconds")),
    )
    return cursor.lastrowid

def insert_case(con, values, profile_id):
    case_values = {key: value for key, value in values.items()
                   if key not in {"name", "roll_number", "reg_number"}}
    state = con.execute(
        "SELECT next_number FROM case_number_state WHERE id=1 FOR UPDATE"
    ).fetchone()
    case_number = state["next_number"] if state else 1
    columns = ["student_id", "case_number"] + list(case_values) + ["created_at"]
    placeholders = ",".join("?" for _ in columns)
    cursor = con.execute(
        f"INSERT INTO cases({','.join(columns)}) VALUES({placeholders})",
        [profile_id, case_number] + list(case_values.values()) + [
            datetime.now().isoformat(timespec="seconds")
        ],
    )
    con.execute(
        "UPDATE case_number_state SET next_number=? WHERE id=1",
        (case_number + 1,),
    )
    return cursor.lastrowid

@app.route("/")
def index():
    return redirect(url_for("dashboard") if session.get("user_id") else url_for("login"))

@app.route("/login", methods=["GET", "POST"])
def login():
    if request.args.get("expired") == "1":
        session.clear()
        flash(SESSION_IDLE_TIMEOUT_MESSAGE, "danger")
    if session.get("user_id"):
        return redirect(url_for("dashboard"))
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        with db() as con:
            user = con.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
        if user and check_password_hash(user["password_hash"], password):
            session.clear()
            session["user_id"] = user["id"]
            session["username"] = user["username"]
            session["display_name"] = user["display_name"]
            session["role"] = user["role"]
            session["_csrf"] = secrets.token_urlsafe(24)
            session["last_activity"] = time.time()
            log_action("Login", "Successful login")
            return redirect(url_for("dashboard"))
        flash("Invalid Username or Password", "danger")
    return render_template("login.html")

@app.route("/logout", methods=["POST"])
@logged_in
def logout():
    log_action("Logout")
    session.clear()
    flash("You have been logged out.", "success")
    return redirect(url_for("login"))

@app.route("/session/activity", methods=["POST"])
@logged_in
def session_activity():
    return jsonify(ok=True)

@app.route("/session/expired", methods=["POST"])
@logged_in
def session_expired():
    session.clear()
    flash(SESSION_IDLE_TIMEOUT_MESSAGE, "danger")
    return redirect(url_for("login"))

@app.route("/dashboard")
@logged_in
def dashboard():
    with db() as con:
        received, _ = payment_summary(con)
        stats = {
            "students": con.execute("SELECT COUNT(*) FROM students").fetchone()[0],
            "cases": con.execute("SELECT COUNT(*) FROM cases").fetchone()[0],
            "received": received,
            "expenses": con.execute("SELECT COALESCE(SUM(total_expense),0) FROM cases").fetchone()[0],
            "savings": con.execute("SELECT COALESCE(SUM(savings),0) FROM cases").fetchone()[0],
            "pending": con.execute("SELECT COUNT(*) FROM cases WHERE status='Pending'").fetchone()[0],
            "completed": con.execute(
                "SELECT COUNT(*) FROM cases WHERE status IN ('Completed','COMPLETE','Complete')"
            ).fetchone()[0],
        }
        recent_students = con.execute("""SELECT c.case_number AS id,c.case_id AS internal_id,c.program,c.department,c.status,
                                         s.name,s.roll_number,s.reg_number
                                         FROM cases c JOIN students s ON s.id=c.student_id
                                         ORDER BY c.case_number DESC LIMIT 7""").fetchall()
        recent_payments = con.execute("""SELECT p.*,s.name AS student_name,c.department,c.case_id,c.case_number
                                         FROM payments p JOIN cases c ON c.case_id=p.case_id
                                         JOIN students s ON s.id=c.student_id
                                         ORDER BY p.id DESC LIMIT 7""").fetchall()
    return render_template("dashboard.html", stats=stats, students=recent_students, payments=recent_payments)

@app.route("/students")
@logged_in
def students():
    q = request.args.get("q", "").strip()
    status = request.args.get("status", "")
    with db() as con:
        rows = case_record_rows(con, q, status)
        status_options = sorted(set(STATUSES + [
            row[0] for row in con.execute(
                "SELECT DISTINCT status FROM cases WHERE status IS NOT NULL AND status<>''"
            ).fetchall()
        ]))
    return render_template("students.html", students=rows, q=q, selected_status=status,
                           status_options=status_options)

def case_record_rows(con, q="", status=""):
    sql = """SELECT c.*,c.case_id AS id,c.case_id AS internal_id,c.case_number AS case_number,s.name,s.roll_number,s.reg_number,
                    s.id AS profile_id
             FROM cases c JOIN students s ON s.id=c.student_id WHERE 1=1"""
    args = []
    if q:
        sql += " AND (s.name LIKE ? OR s.roll_number LIKE ? OR s.reg_number LIKE ?)"
        args += [f"%{q}%"] * 3
    if status:
        sql += " AND c.status=?"
        args.append(status)
    sql += " ORDER BY c.case_number DESC"
    return con.execute(sql, args).fetchall()

def create_case_records_workbook(rows):
    wb = Workbook()
    sheet = wb.active
    sheet.title = "Case Records"
    sheet.append([
        "Case ID", "Student Profile", "Program", "Department / Case",
        "Roll Number", "Reg. Number", "Received", "Status",
    ])
    for row in rows:
        sheet.append([
            row["case_number"], row["name"], row["program"], row["department"],
            row["roll_number"], row["reg_number"],
            float(row["total_amount_received"] or 0), row["status"],
        ])
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions
    for cell in sheet[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="173B68")
        cell.alignment = Alignment(horizontal="center", wrap_text=True)
    for column in sheet.columns:
        letter = column[0].column_letter
        max_length = max((len(str(cell.value or "")) for cell in column), default=10)
        sheet.column_dimensions[letter].width = min(max(max_length + 2, 12), 34)
    for cell in sheet["G"][1:]:
        cell.number_format = '"Rs. "#,##0.00'
    return wb

@app.route("/students/export-excel")
@logged_in
def export_case_records():
    q = request.args.get("q", "").strip()
    status = request.args.get("status", "")
    with db() as con:
        rows = case_record_rows(con, q, status)
    wb = create_case_records_workbook(rows)
    output = io.BytesIO()
    wb.save(output)
    output.seek(0)
    return send_file(
        output,
        as_attachment=True,
        download_name=f"CASE_RECORDS_{date.today().isoformat()}.xlsx",
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )

@app.route("/students/new", methods=["GET", "POST"])
@logged_in
def student_new():
    if request.method == "POST":
        v = student_values(request.form)
        if not v["name"]:
            flash("Student name is required.", "danger")
            return render_template("student_form.html", student=None, fields=STUDENT_FIELDS)
        with db() as con:
            profile_id = get_or_create_profile(
                con, v["name"], v["roll_number"], v["reg_number"]
            )
            case_id = insert_case(con, v, profile_id)
        log_action("Add case", f"Case ID {case_id} / {v['name']}")
        flash("Case record saved under the student profile.", "success")
        return redirect(url_for("students"))
    return render_template("student_form.html", student=None, fields=STUDENT_FIELDS)

@app.route("/students/<int:sid>/edit", methods=["GET", "POST"])
@admin_only
def student_edit(sid):
    with db() as con:
        s = con.execute("""SELECT c.*,c.case_id AS id,s.name,s.roll_number,s.reg_number,
                                  s.id AS profile_id
                           FROM cases c JOIN students s ON s.id=c.student_id
                           WHERE c.case_id=?""", (sid,)).fetchone()
        if not s:
            abort(404)
        if request.method == "POST":
            v = student_values(request.form)
            if not v["name"]:
                flash("Student name is required.", "danger")
                return render_template("student_form.html", student=s, fields=STUDENT_FIELDS)
            profile_id = get_or_create_profile(
                con, v["name"], v["roll_number"], v["reg_number"],
                existing_profile_id=s["student_id"],
            )
            case_values = {key: value for key, value in v.items()
                           if key not in {"name", "roll_number", "reg_number"}}
            columns = list(case_values)
            con.execute(
                "UPDATE cases SET student_id=?,"
                + ",".join(f"{column}=?" for column in columns)
                + " WHERE case_id=?",
                [profile_id] + list(case_values.values()) + [sid],
            )
    if request.method == "POST":
        log_action("Edit case", f"Case ID {sid}")
        flash("Case record updated.", "success")
        return redirect(url_for("students"))
    return render_template("student_form.html", student=s, fields=STUDENT_FIELDS)

@app.route("/students/<int:sid>")
@logged_in
def student_detail(sid):
    with db() as con:
        s = con.execute("""SELECT c.*,c.case_id AS id,s.name,s.roll_number,s.reg_number,
                                  s.id AS profile_id
                           FROM cases c JOIN students s ON s.id=c.student_id
                           WHERE c.case_id=?""", (sid,)).fetchone()
        if not s:
            abort(404)
        payments = con.execute(
            """SELECT id,'Individual Payment' AS record_type,NULL AS receipt_id,case_id,
                      name,amount,payment_date,payment_time,purpose,
                      '' AS allocation_department,'' AS allocation_description,
                      through_whom,
                      payment_given_by,'' AS payment_method,created_at
               FROM payments WHERE case_id=?
               UNION ALL
               SELECT a.id,'Bulk Allocation' AS record_type,r.id AS receipt_id,a.case_id,
                      r.sender_name AS name,a.amount,r.payment_date,r.payment_time,
                      a.allocation_purpose AS purpose,
                      a.department AS allocation_department,
                      a.purpose AS allocation_description,
                      '' AS through_whom,r.sender_name AS payment_given_by,
                      r.payment_method,a.created_at
               FROM bulk_payment_allocations a
               JOIN bulk_payment_receipts r ON r.id=a.receipt_id
               WHERE a.case_id=?
               ORDER BY payment_date DESC,created_at DESC,id DESC""",
            (sid, sid),
        ).fetchall()
        cases = con.execute("""SELECT c.case_number AS id,c.case_id AS internal_id,c.program,c.department,c.status,
                                      c.entry_date,c.total_expense,c.total_amount_received,
                                      s.name,s.roll_number,s.reg_number
                               FROM cases c JOIN students s ON s.id=c.student_id
                               WHERE c.student_id=? ORDER BY c.case_id DESC""",
                            (s["student_id"],)).fetchall()
    return render_template("student_detail.html", student=s, payments=payments, cases=cases)

@app.route("/students/<int:sid>/delete", methods=["POST"])
@admin_only
def student_delete(sid):
    with db() as con:
        con.execute("BEGIN IMMEDIATE")
        case = con.execute(
            "SELECT student_id FROM cases WHERE case_id=?", (sid,)
        ).fetchone()
        if not case:
            abort(404)
        con.execute("DELETE FROM cases WHERE case_id=?", (sid,))
        remaining_cases = con.execute(
            "SELECT COUNT(*) FROM cases WHERE student_id=?", (case["student_id"],)
        ).fetchone()[0]
        if not remaining_cases:
            con.execute("DELETE FROM students WHERE id=?", (case["student_id"],))
    log_action(
        "Delete case",
        f"Case ID {sid}" + ("; empty student profile removed" if not remaining_cases else ""),
    )
    flash("Case and its linked payments deleted.", "success")
    return redirect(url_for("students"))

@app.route("/profiles/<int:student_id>")
@logged_in
def student_profile(student_id):
    with db() as con:
        profile = con.execute("SELECT * FROM students WHERE id=?", (student_id,)).fetchone()
        if not profile:
            abort(404)
        cases = con.execute(
            "SELECT * FROM cases WHERE student_id=? ORDER BY case_id DESC", (student_id,)
        ).fetchall()
        payment_history_count = con.execute(
            """SELECT
                   (SELECT COUNT(*) FROM payments p
                    JOIN cases c ON c.case_id=p.case_id WHERE c.student_id=?)
                   +
                   (SELECT COUNT(*) FROM bulk_payment_allocations a
                    JOIN cases c ON c.case_id=a.case_id WHERE c.student_id=?)""",
            (student_id, student_id),
        ).fetchone()[0]
    return render_template(
        "student_profile.html", profile=profile, cases=cases,
        payment_history_count=payment_history_count,
    )

@app.route("/profiles/<int:student_id>/delete", methods=["POST"])
@admin_only
def student_profile_delete(student_id):
    with db() as con:
        con.execute("BEGIN IMMEDIATE")
        profile = con.execute(
            "SELECT id,name FROM students WHERE id=?", (student_id,)
        ).fetchone()
        if not profile:
            abort(404)
        case_count = con.execute(
            "SELECT COUNT(*) FROM cases WHERE student_id=?", (student_id,)
        ).fetchone()[0]
        payment_count = con.execute(
            """SELECT
                   (SELECT COUNT(*) FROM payments p
                    JOIN cases c ON c.case_id=p.case_id WHERE c.student_id=?)
                   +
                   (SELECT COUNT(*) FROM bulk_payment_allocations a
                    JOIN cases c ON c.case_id=a.case_id WHERE c.student_id=?)""",
            (student_id, student_id),
        ).fetchone()[0]
        con.execute("DELETE FROM students WHERE id=?", (student_id,))
    log_action(
        "Delete student profile",
        f"Student ID {student_id} / {case_count} cases / {payment_count} payment records",
    )
    flash("Student profile and its linked cases and payment history deleted.", "success")
    return redirect(url_for("students"))

@app.route("/payments")
@logged_in
def payments():
    with db() as con:
        rows = con.execute("""SELECT p.*,s.name AS student_name,s.roll_number,
                                     c.case_id,c.case_number,c.department,c.program
                              FROM payments p JOIN cases c ON c.case_id=p.case_id
                              JOIN students s ON s.id=c.student_id ORDER BY p.id DESC""").fetchall()
    return render_template("payments.html", payments=rows)

@app.route("/payments/new", methods=["GET", "POST"])
@logged_in
def payment_new():
    payment_saved = False
    if request.method == "POST":
        case_id = request.form.get("case_id", type=int)
        amount = clean_float(request.form.get("amount"))
        purpose = request.form.get("purpose", "")
        with db() as con:
            student = con.execute("""SELECT s.name FROM cases c
                                     JOIN students s ON s.id=c.student_id
                                     WHERE c.case_id=?""", (case_id,)).fetchone() if case_id else None
            if not student or purpose not in PURPOSES:
                flash("Please select a valid case and purpose.", "danger")
            else:
                con.execute("""INSERT INTO payments(
                                   case_id,name,amount,payment_date,payment_time,purpose,
                                   through_whom,payment_given_by,created_at
                               ) VALUES(?,?,?,?,?,?,?,?,?)""",
                            (case_id, student["name"], amount, request.form.get("payment_date",""),
                             request.form.get("payment_time",""), purpose,
                             request.form.get("through_whom", "").strip(),
                             request.form.get("payment_given_by", "").strip(),
                             datetime.now().isoformat(timespec="seconds")))
                payment_saved = True
        if payment_saved:
            log_action("Add payment", f"{amount} / {purpose}")
            flash("Payment saved.", "success")
            return redirect(url_for("payments"))
    return render_template("payment_form.html", payment=None, selected_case=None)

@app.route("/api/cases/search")
@logged_in
def case_search():
    query = request.args.get("q", "").strip()
    limit = 50
    offset = max(request.args.get("offset", default=0, type=int) or 0, 0)
    if not query:
        return jsonify(results=[], total=0, offset=0, limit=limit, has_more=False)

    escaped = query.replace("!", "!!").replace("%", "!%").replace("_", "!_")
    pattern = f"%{escaped}%"
    where = """(s.name LIKE ? ESCAPE '!' OR s.roll_number LIKE ? ESCAPE '!'
                OR s.reg_number LIKE ? ESCAPE '!')"""
    with db() as con:
        total = con.execute(
            """SELECT COUNT(*) FROM cases c JOIN students s ON s.id=c.student_id
               WHERE """ + where,
            (pattern, pattern, pattern),
        ).fetchone()[0]
        rows = con.execute(
            """SELECT c.case_id,c.case_number,s.name,s.roll_number,s.reg_number,c.program,c.department
               FROM cases c JOIN students s ON s.id=c.student_id
               WHERE """ + where + """
               ORDER BY s.name COLLATE NOCASE,c.case_id DESC LIMIT ? OFFSET ?""",
            (pattern, pattern, pattern, limit, offset),
        ).fetchall()
    return jsonify(
        results=[dict(row) for row in rows],
        total=total,
        offset=offset,
        limit=limit,
        has_more=offset + len(rows) < total,
    )

@app.route("/payments/<int:pid>/edit", methods=["GET", "POST"])
@admin_only
def payment_edit(pid):
    payment_updated = False
    with db() as con:
        p = con.execute("SELECT * FROM payments WHERE id=?", (pid,)).fetchone()
        if not p:
            abort(404)
        selected_case = con.execute(
            """SELECT c.case_id,s.name,s.roll_number,s.reg_number,c.program,c.department
               FROM cases c JOIN students s ON s.id=c.student_id WHERE c.case_id=?""",
            (p["case_id"],),
        ).fetchone()
        if request.method == "POST":
            case_id = request.form.get("case_id", type=int)
            candidate_case = con.execute(
                """SELECT c.case_id,s.name,s.roll_number,s.reg_number,c.program,c.department
                   FROM cases c JOIN students s ON s.id=c.student_id WHERE c.case_id=?""",
                (case_id,),
            ).fetchone() if case_id else None
            if candidate_case:
                selected_case = candidate_case
            if not candidate_case or request.form.get("purpose") not in PURPOSES:
                flash("Select a valid case and purpose.", "danger")
            else:
                con.execute("""UPDATE payments
                               SET case_id=?,name=?,amount=?,payment_date=?,payment_time=?,purpose=?,
                                   through_whom=?,payment_given_by=?
                               WHERE id=?""",
                            (case_id, candidate_case["name"], clean_float(request.form.get("amount")),
                             request.form.get("payment_date",""), request.form.get("payment_time",""),
                             request.form.get("purpose"),
                             request.form.get("through_whom", "").strip(),
                             request.form.get("payment_given_by", "").strip(), pid))
                payment_updated = True
    if payment_updated:
        log_action("Edit payment", f"Payment ID {pid}")
        flash("Payment updated.", "success")
        return redirect(url_for("payments"))
    return render_template("payment_form.html", payment=p, selected_case=selected_case)

@app.route("/payments/<int:pid>/delete", methods=["POST"])
@admin_only
def payment_delete(pid):
    with db() as con:
        con.execute("DELETE FROM payments WHERE id=?", (pid,))
    log_action("Delete payment", f"Payment ID {pid}")
    flash("Payment deleted.", "success")
    return redirect(url_for("payments"))

@app.route("/bulk-payments")
@logged_in
def bulk_payment_history():
    with db() as con:
        receipts = con.execute(
            """SELECT r.id,r.sender_name,r.amount_received,
                      CASE WHEN length(r.payment_date)=10
                                AND substr(r.payment_date,1,2)='00'
                           THEN '20'||substr(r.payment_date,3)
                           ELSE r.payment_date END AS payment_date,
                      r.payment_time,
                      r.payment_method,r.reference_number,r.notes,
                      COUNT(a.id) AS allocation_count,
                      GROUP_CONCAT(NULLIF(a.department,''), ', ') AS departments,
                      GROUP_CONCAT(NULLIF(a.allocation_purpose,''), ', ') AS purposes,
                      COALESCE(SUM(a.amount),0) AS total_distributed,
                      MAX(0,r.amount_received-COALESCE(SUM(a.amount),0)) AS remaining_balance
               FROM bulk_payment_receipts r
               LEFT JOIN bulk_payment_allocations a ON a.receipt_id=r.id
               GROUP BY r.id ORDER BY r.payment_date DESC,r.id DESC"""
        ).fetchall()
    return render_template("bulk_payments.html", receipts=receipts)

@app.route("/bulk-payments/new", methods=["GET", "POST"])
@logged_in
def bulk_payment_new():
    if request.method == "POST":
        rows = bulk_form_rows(request.form)
        if not rows:
            rows = [{"case_id": "", "case_label": "", "amount": "", "purpose": "",
                     "description": "", "department": ""}]
        values = {
            "sender_name": request.form.get("sender_name", "").strip(),
            "amount_received": request.form.get("amount_received", "").strip(),
            "payment_date": request.form.get("payment_date", "").strip(),
            "payment_time": request.form.get("payment_time", "").strip(),
            "payment_method": request.form.get("payment_method", "").strip(),
            "reference_number": request.form.get("reference_number", "").strip(),
            "notes": request.form.get("notes", "").strip(),
        }
        try:
            if not values["sender_name"]:
                raise ValueError("Payment sender name is required.")
            if not values["payment_date"]:
                raise ValueError("Payment date is required.")
            try:
                date.fromisoformat(values["payment_date"])
                if values["payment_time"]:
                    datetime.strptime(values["payment_time"], "%H:%M")
            except ValueError:
                raise ValueError("Enter a valid payment date and time.")
            total_cents = money_to_cents(values["amount_received"])
            allocations = validate_bulk_rows(rows)
            if sum(item["amount_cents"] for item in allocations) > total_cents:
                raise ValueError("Total distributed cannot exceed the amount received.")
            with db() as con:
                con.execute("BEGIN IMMEDIATE")
                case_ids = list({item["case_id"] for item in allocations})
                if case_ids:
                    placeholders = ",".join("?" for _ in case_ids)
                    found = con.execute(
                        f"SELECT COUNT(*) FROM cases WHERE case_id IN ({placeholders})",
                        case_ids,
                    ).fetchone()[0]
                    if found != len(case_ids):
                        raise ValueError("One or more selected student cases no longer exist.")
                cursor = con.execute(
                    """INSERT INTO bulk_payment_receipts(
                           sender_name,amount_received,payment_date,payment_time,
                           payment_method,reference_number,notes,created_at
                       ) VALUES(?,?,?,?,?,?,?,?)""",
                    (values["sender_name"], total_cents / 100, values["payment_date"],
                     values["payment_time"], values["payment_method"],
                     values["reference_number"], values["notes"],
                     datetime.now().isoformat(timespec="seconds")),
                )
                receipt_id = cursor.lastrowid
                for allocation in allocations:
                    insert_bulk_allocation(con, receipt_id, allocation)
        except ValueError as exc:
            with db() as con:
                rows = bulk_case_labels(con, rows)
            return render_template(
                "bulk_payment_form.html", receipt_values=values, allocation_rows=rows,
                error=str(exc),
            )
        log_action("Add bulk receipt", f"Receipt ID {receipt_id} / {values['sender_name']}")
        flash("Bulk payment receipt saved.", "success")
        return redirect(url_for("bulk_payment_detail", receipt_id=receipt_id))
    return render_template(
        "bulk_payment_form.html",
        receipt_values={},
        allocation_rows=[{"case_id": "", "case_label": "", "amount": "", "purpose": "",
                          "description": "", "department": ""}],
        error="",
    )

def render_bulk_payment_detail(receipt_id, allocation_rows=None, error=""):
    with db() as con:
        receipt = bulk_receipt_snapshot(con, receipt_id)
        if not receipt:
            abort(404)
        allocations = con.execute(
            """SELECT a.*,c.program,c.department AS case_department,
                      s.name,s.roll_number,s.reg_number
               FROM bulk_payment_allocations a
               JOIN cases c ON c.case_id=a.case_id
               JOIN students s ON s.id=c.student_id
               WHERE a.receipt_id=? ORDER BY a.id""",
            (receipt_id,),
        ).fetchall()
        if allocation_rows is None:
            allocation_rows = [{"case_id": "", "case_label": "", "amount": "",
                                "purpose": "", "description": "", "department": ""}]
        allocation_rows = bulk_case_labels(con, allocation_rows)
    return render_template(
        "bulk_payment_detail.html", receipt=receipt, allocations=allocations,
        allocation_rows=allocation_rows, error=error,
    )

@app.route("/bulk-payments/<int:receipt_id>", methods=["GET", "POST"])
@logged_in
def bulk_payment_detail(receipt_id):
    if request.method == "POST":
        rows = bulk_form_rows(request.form)
        if not rows:
            rows = [{"case_id": "", "case_label": "", "amount": "", "purpose": "",
                     "description": "", "department": ""}]
        try:
            allocations = validate_bulk_rows(rows)
            if not allocations:
                raise ValueError("Add at least one student case allocation.")
            with db() as con:
                con.execute("BEGIN IMMEDIATE")
                receipt = con.execute(
                    "SELECT amount_received FROM bulk_payment_receipts WHERE id=?",
                    (receipt_id,),
                ).fetchone()
                if not receipt:
                    abort(404)
                total_cents = int(round(float(receipt["amount_received"]) * 100))
                remaining_cents = total_cents - allocated_cents(con, receipt_id)
                new_total = sum(item["amount_cents"] for item in allocations)
                if new_total > remaining_cents:
                    raise ValueError("New allocations exceed this receipt's undistributed balance.")
                case_ids = list({item["case_id"] for item in allocations})
                placeholders = ",".join("?" for _ in case_ids)
                found = con.execute(
                    f"SELECT COUNT(*) FROM cases WHERE case_id IN ({placeholders})",
                    case_ids,
                ).fetchone()[0]
                if found != len(case_ids):
                    raise ValueError("One or more selected student cases no longer exist.")
                for allocation in allocations:
                    insert_bulk_allocation(con, receipt_id, allocation)
        except ValueError as exc:
            return render_bulk_payment_detail(receipt_id, rows, str(exc))
        log_action("Allocate bulk receipt", f"Receipt ID {receipt_id}")
        flash("Student case allocations saved.", "success")
        return redirect(url_for("bulk_payment_detail", receipt_id=receipt_id))
    return render_bulk_payment_detail(receipt_id)

@app.route("/bulk-payments/allocations/<int:allocation_id>/edit", methods=["GET", "POST"])
@admin_only
def bulk_allocation_edit(allocation_id):
    allocation_updated = False
    form_values = {}
    with db() as con:
        allocation = con.execute(
            """SELECT a.*,r.amount_received,r.sender_name,r.payment_date,
                      c.program,c.department AS case_department,
                      s.name,s.roll_number,s.reg_number
               FROM bulk_payment_allocations a
               JOIN bulk_payment_receipts r ON r.id=a.receipt_id
               JOIN cases c ON c.case_id=a.case_id
               JOIN students s ON s.id=c.student_id WHERE a.id=?""",
            (allocation_id,),
        ).fetchone()
        if not allocation:
            abort(404)
        receipt_id = allocation["receipt_id"]
        selected_case = {
            "case_id": allocation["case_id"], "name": allocation["name"],
            "roll_number": allocation["roll_number"], "reg_number": allocation["reg_number"],
            "program": allocation["program"], "department": allocation["case_department"],
        }
        if request.method == "POST":
            form_values = request.form
            con.execute("BEGIN IMMEDIATE")
            current_allocation = con.execute(
                "SELECT receipt_id,case_id,amount FROM bulk_payment_allocations WHERE id=?",
                (allocation_id,),
            ).fetchone()
            if not current_allocation:
                abort(404)
            receipt_id = current_allocation["receipt_id"]
            case_id = request.form.get("case_id", type=int)
            amount_raw = request.form.get("amount", "").strip()
            purpose = request.form.get("allocation_purpose", "").strip()
            description = request.form.get("description", "").strip()
            department = request.form.get("department", "").strip()
            candidate_case = con.execute(
                """SELECT c.case_id,s.name,s.roll_number,s.reg_number,c.program,c.department
                   FROM cases c JOIN students s ON s.id=c.student_id WHERE c.case_id=?""",
                (case_id,),
            ).fetchone() if case_id else None
            if candidate_case:
                selected_case = candidate_case
            try:
                if not candidate_case:
                    raise ValueError("Select a valid student case.")
                amount_cents = money_to_cents(amount_raw)
                if department not in ALLOCATION_DEPARTMENTS:
                    raise ValueError("Select a department for this allocation.")
                if purpose not in ALLOCATION_PURPOSES:
                    raise ValueError("Select a purpose for this allocation.")
                receipt_amount = con.execute(
                    "SELECT amount_received FROM bulk_payment_receipts WHERE id=?",
                    (receipt_id,),
                ).fetchone()
                available_cents = (
                    int(round(float(receipt_amount["amount_received"]) * 100))
                    - allocated_cents(con, receipt_id, allocation_id)
                )
                if amount_cents > available_cents:
                    raise ValueError("Allocation exceeds the receipt's available balance.")
                old_amount_cents = int(round(float(current_allocation["amount"]) * 100))
                old_case_id = current_allocation["case_id"]
                new_amount = amount_cents / 100
                if old_case_id == case_id:
                    con.execute(
                        """UPDATE cases SET total_amount_received=
                               COALESCE(total_amount_received,0)+? WHERE case_id=?""",
                        ((amount_cents - old_amount_cents) / 100, case_id),
                    )
                else:
                    con.execute(
                        """UPDATE cases SET total_amount_received=
                               COALESCE(total_amount_received,0)-? WHERE case_id=?""",
                        (old_amount_cents / 100, old_case_id),
                    )
                    con.execute(
                        """UPDATE cases SET total_amount_received=
                               COALESCE(total_amount_received,0)+? WHERE case_id=?""",
                        (new_amount, case_id),
                    )
                con.execute(
                    """UPDATE bulk_payment_allocations
                       SET case_id=?,amount=?,purpose=?,department=?,
                           allocation_purpose=? WHERE id=?""",
                    (case_id, new_amount, description, department, purpose, allocation_id),
                )
                allocation_updated = True
            except ValueError as exc:
                flash(str(exc), "danger")
    if allocation_updated:
        log_action("Edit bulk allocation", f"Allocation ID {allocation_id}")
        flash("Allocation updated.", "success")
        return redirect(url_for("bulk_payment_detail", receipt_id=receipt_id))
    return render_template(
        "bulk_allocation_form.html", allocation=allocation,
        selected_case=selected_case, form_values=form_values,
    )

@app.route("/bulk-payments/allocations/<int:allocation_id>/delete", methods=["POST"])
@admin_only
def bulk_allocation_delete(allocation_id):
    with db() as con:
        con.execute("BEGIN IMMEDIATE")
        allocation = con.execute(
            "SELECT receipt_id,case_id,amount FROM bulk_payment_allocations WHERE id=?",
            (allocation_id,),
        ).fetchone()
        if not allocation:
            abort(404)
        con.execute(
            """UPDATE cases SET total_amount_received=COALESCE(total_amount_received,0)-?
               WHERE case_id=?""",
            (allocation["amount"], allocation["case_id"]),
        )
        con.execute("DELETE FROM bulk_payment_allocations WHERE id=?", (allocation_id,))
        receipt_id = allocation["receipt_id"]
    log_action("Delete bulk allocation", f"Allocation ID {allocation_id}")
    flash("Allocation deleted; the master receipt remains unchanged.", "success")
    return redirect(url_for("bulk_payment_detail", receipt_id=receipt_id))

@app.route("/import-export")
@admin_only
def import_export():
    return render_template("import_export.html")

@app.route("/import-excel", methods=["POST"])
@admin_only
def import_excel():
    f = request.files.get("excel_file")
    if not f or not (f.filename or "").lower().endswith(".xlsx"):
        flash("Please select an .xlsx file. Convert legacy .xls files to .xlsx first.", "danger")
        return redirect(url_for("import_export"))
    if IS_VERCEL:
        workbook_source = f.stream
    else:
        filename = secure_filename(f.filename or "import.xlsx")
        saved = IMPORT_DIRECTORY / filename
        f.save(saved)
        workbook_source = saved
    try:
        wb = load_workbook(workbook_source, data_only=True)
        imported_cases = 0
        imported_payments = 0
        imported_bulk_receipts = 0
        imported_bulk_allocations = 0
        errors = []
        source_case_map = {}
        pending_payments = []
        pending_bulk_receipts = []
        pending_bulk_allocations = []
        with db() as con:
            for ws in wb.worksheets:
                rows = list(ws.iter_rows(values_only=True))
                for idx, row in enumerate(rows):
                    headers = [
                        str(value).strip().upper() if value is not None else ""
                        for value in row
                    ]
                    header_set = set(headers)
                    if {
                        "RECEIPT ID", "SENDER NAME", "TOTAL AMOUNT RECEIVED", "DATE"
                    }.issubset(header_set):
                        for receipt_row in rows[idx + 1:]:
                            data = dict(zip(headers, receipt_row))
                            if any(value is not None for value in receipt_row):
                                pending_bulk_receipts.append(data)
                    if {
                        "RECEIPT ID", "CASE ID", "STUDENT NAME", "ALLOCATED AMOUNT"
                    }.issubset(header_set):
                        for allocation_row in rows[idx + 1:]:
                            data = dict(zip(headers, allocation_row))
                            if any(value is not None for value in allocation_row):
                                pending_bulk_allocations.append(data)
                header_row = None
                for idx, row in enumerate(rows):
                    row_headers = {
                        str(value).strip().upper() for value in row if value is not None
                    }
                    is_case_header = {"ROLL NUMBER", "REG. NUMBER", "PROGRAM"}.issubset(row_headers)
                    is_payment_header = {"NAME", "AMOUNT", "DATE", "TIME", "PURPOSE"}.issubset(row_headers)
                    if is_case_header and not is_payment_header:
                        header_row = idx
                        break
                if header_row is not None:
                    headers = [str(x).strip().upper() if x is not None else "" for x in rows[header_row]]
                    for row in rows[header_row+1:]:
                        data = dict(zip(headers, row))
                        name = import_cell_text(data.get("NAME"))
                        if not name:
                            continue
                        try:
                            vals_map = {
                                "name": name,
                                "program": import_cell_text(data.get("PROGRAM")),
                                "roll_number": import_cell_text(data.get("ROLL NUMBER")),
                                "reg_number": import_cell_text(data.get("REG. NUMBER")),
                                "department": import_cell_text(data.get("DEPARTMENT")),
                                "transcript": import_cell_text(data.get("TRANSCRIPT")),
                                "duplicate_transcript": import_cell_text(data.get("DUPLICATE TRANSCRIPT")),
                                "degree": import_cell_text(data.get("DEGREE")),
                                "duplicate_degree": import_cell_text(data.get("DUPLICATE DEGREE")),
                                "verification": import_cell_text(data.get("VERIFICATION")),
                                "noc": import_cell_text(data.get("NOC")),
                                "name_correction": import_cell_text(data.get("NAME CORRECTION")),
                                "other_issue": import_cell_text(data.get("OTHER ISSUE")),
                                "fee": clean_amount_or_text(data.get("FEE")),
                                "other_expense": clean_amount_or_text(data.get("OTHER EXPENSE")),
                                "total_expense": clean_float(data.get("TOTAL EXPENSE")),
                                "total_amount_received": clean_float(data.get("TOTAL AMOUNT RECEIVED")),
                                "savings": clean_float(data.get("SAVINGS")),
                                "entry_date": import_date_text(data.get("ENTRY DATE")),
                                "refrence": import_cell_text(data.get("REFRENCE")),
                                "through_whom": import_cell_text(data.get("THROUGH WHOM")),
                                "case_submitted_date": import_date_text(data.get("CASE SUBMITTED DATE")),
                                "status": import_cell_text(data.get("STATUS")) or "Pending",
                            }
                            with con.transaction():
                                profile_id = get_or_create_profile(
                                    con, name, vals_map["roll_number"], vals_map["reg_number"]
                                )
                                case_id = insert_case(con, vals_map, profile_id)
                            source_case_id = import_cell_text(data.get("CASE ID"))
                            if source_case_id:
                                source_case_map[source_case_id] = case_id
                            source_report_case_no = import_cell_text(data.get("REPORT CASE NO."))
                            if source_report_case_no:
                                source_case_map[f"REPORT:{source_report_case_no}"] = case_id
                            imported_cases += 1
                        except Exception as e:
                            errors.append(f"Case for {name}: {e}")

                for idx, row in enumerate(rows):
                    vals = [str(x).strip().upper() if x is not None else "" for x in row]
                    if all(x in vals for x in ["NAME", "AMOUNT", "DATE", "TIME", "PURPOSE"]):
                        headers = [str(x).strip().upper() if x is not None else "" for x in row]
                        for prow in rows[idx+1:]:
                            d = dict(zip(headers, prow))
                            pname = import_cell_text(d.get("NAME"))
                            amount = d.get("AMOUNT")
                            purpose = str(d.get("PURPOSE") or "").strip().upper()
                            if not pname or amount is None or purpose not in PURPOSES:
                                continue
                            pending_payments.append(d)

            for payment in pending_payments:
                try:
                    with con.transaction():
                        case_id = resolve_import_payment_case(
                            con, payment, source_case_map
                        )
                        if not case_id:
                            raise ValueError(
                                "no unique matching case; include REPORT CASE NO., "
                                "CASE ID, or case details."
                            )
                        student = con.execute(
                            """SELECT s.name FROM cases c JOIN students s ON s.id=c.student_id
                               WHERE c.case_id=?""", (case_id,)
                        ).fetchone()
                        con.execute(
                            """INSERT INTO payments(
                                   case_id,name,amount,payment_date,payment_time,purpose,
                                   through_whom,payment_given_by,created_at
                               ) VALUES(?,?,?,?,?,?,?,?,?)""",
                            (case_id, student["name"], clean_float(payment.get("AMOUNT")),
                             import_date_text(payment.get("DATE")), import_cell_text(payment.get("TIME")),
                             str(payment.get("PURPOSE") or "").strip().upper(),
                             import_cell_text(payment.get("THROUGH WHOM")),
                             import_cell_text(payment.get("PAYMENT GIVEN BY")),
                             datetime.now().isoformat(timespec="seconds")),
                        )
                    imported_payments += 1
                except (ValueError, psycopg.Error) as exc:
                    errors.append(
                        f"Payment skipped for {import_cell_text(payment.get('NAME'))}: {exc}"
                    )

            source_receipt_map = {}
            for receipt in pending_bulk_receipts:
                source_receipt_id = import_cell_text(receipt.get("RECEIPT ID"))
                sender_name = import_cell_text(receipt.get("SENDER NAME"))
                payment_date = import_date_text(receipt.get("DATE"))
                try:
                    if not source_receipt_id or not sender_name or not payment_date:
                        raise ValueError("Receipt ID, sender name, and date are required.")
                    date.fromisoformat(payment_date)
                    amount_cents = money_to_cents(receipt.get("TOTAL AMOUNT RECEIVED"))
                    if source_receipt_id in source_receipt_map:
                        raise ValueError("Duplicate receipt ID in workbook.")
                    with con.transaction():
                        cursor = con.execute(
                            """INSERT INTO bulk_payment_receipts(
                                   sender_name,amount_received,payment_date,payment_time,
                                   payment_method,reference_number,notes,created_at
                               ) VALUES(?,?,?,?,?,?,?,?)""",
                            (sender_name, amount_cents / 100, payment_date,
                             import_cell_text(receipt.get("TIME")),
                             import_cell_text(receipt.get("PAYMENT METHOD")),
                             import_cell_text(receipt.get("REFERENCE / TRANSACTION NUMBER")),
                             import_cell_text(receipt.get("NOTES")),
                             datetime.now().isoformat(timespec="seconds")),
                        )
                    source_receipt_map[source_receipt_id] = cursor.lastrowid
                    imported_bulk_receipts += 1
                except (ValueError, psycopg.Error) as exc:
                    errors.append(f"Bulk receipt {source_receipt_id or '(unknown)'}: {exc}")

            legacy_purpose_map = {
                "NAME CORRECTION": "NAME CORRECTION / FATHER NAME CORRECTION",
            }
            for allocation in pending_bulk_allocations:
                allocation_label = import_cell_text(allocation.get("ALLOCATION ID"))
                source_receipt_id = import_cell_text(allocation.get("RECEIPT ID"))
                try:
                    with con.transaction():
                        receipt_id = source_receipt_map.get(source_receipt_id)
                        if receipt_id is None and source_receipt_id:
                            try:
                                receipt_id = con.execute(
                                    "SELECT id FROM bulk_payment_receipts WHERE id=?",
                                    (int(source_receipt_id),),
                                ).fetchone()
                            except ValueError:
                                receipt_id = None
                            receipt_id = receipt_id["id"] if receipt_id else None
                        if receipt_id is None:
                            raise ValueError("No matching bulk receipt was imported or found.")
                        case_id = resolve_import_allocation_case(
                            con, allocation, source_case_map
                        )
                        if not case_id:
                            raise ValueError(
                                "No unique matching case; include CASE ID or case details."
                            )
                        department = import_cell_text(allocation.get("DEPARTMENT"))
                        allocation_purpose = import_cell_text(
                            allocation.get("ALLOCATION PURPOSE")
                        )
                        legacy_allocation = False
                        if not allocation_purpose and department in (
                            set(ALLOCATION_PURPOSES) | set(legacy_purpose_map)
                        ):
                            allocation_purpose = legacy_purpose_map.get(department, department)
                            department = ""
                            legacy_allocation = True
                        if department not in ALLOCATION_DEPARTMENTS and not (
                            legacy_allocation and not department
                        ):
                            raise ValueError("Unknown or missing allocation department.")
                        if allocation_purpose not in ALLOCATION_PURPOSES:
                            raise ValueError("Unknown or missing allocation purpose.")
                        amount_cents = money_to_cents(
                            allocation.get("ALLOCATED AMOUNT")
                        )
                        insert_bulk_allocation(
                            con,
                            receipt_id,
                            {
                                "case_id": case_id,
                                "amount_cents": amount_cents,
                                "department": department,
                                "allocation_purpose": allocation_purpose,
                                "description": import_cell_text(
                                    allocation.get("PURPOSE / DESCRIPTION")
                                ),
                            },
                        )
                    imported_bulk_allocations += 1
                except (ValueError, psycopg.Error) as exc:
                    errors.append(
                        f"Bulk allocation {allocation_label or '(unknown)'}: {exc}"
                    )

        log_action(
            "Excel import",
            f"{imported_cases} cases, {imported_payments} payments, "
            f"{imported_bulk_receipts} bulk receipts, "
            f"{imported_bulk_allocations} bulk allocations",
        )
        msg = (
            f"Imported {imported_cases} cases, {imported_payments} payments, "
            f"{imported_bulk_receipts} bulk receipts, and "
            f"{imported_bulk_allocations} bulk allocations."
        )
        if errors:
            if IS_VERCEL:
                msg += f" {len(errors)} records were skipped; uploads are not retained on Vercel."
            else:
                (EXPORT_DIRECTORY / "import_errors.txt").write_text(
                    "\n".join(errors), encoding="utf-8"
                )
                msg += f" {len(errors)} records were skipped; see exports/import_errors.txt."
        flash(msg, "success")
        wb.close()
    except Exception as e:
        flash(f"Could not read workbook: {e}", "danger")
    return redirect(url_for("import_export"))

def import_cell_text(value):
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return str(value).strip()

def import_date_text(value):
    raw = import_cell_text(value)
    for date_format in (
        "%d/%m/%Y", "%d-%m-%Y", "%Y/%m/%d", "%Y-%m-%d",
        "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S",
    ):
        try:
            return datetime.strptime(raw, date_format).date().isoformat()
        except ValueError:
            continue
    return raw

app.add_template_filter(import_date_text, "date_input")

def resolve_import_payment_case(con, payment, source_case_map):
    source_report_case_no = import_cell_text(payment.get("REPORT CASE NO."))
    if source_report_case_no:
        mapped_case_id = source_case_map.get(f"REPORT:{source_report_case_no}")
        if mapped_case_id is not None:
            return mapped_case_id

    source_id = import_cell_text(payment.get("CASE ID"))
    if source_id and source_id in source_case_map:
        return source_case_map[source_id]

    candidates = con.execute(
        """SELECT c.case_id,s.name,s.roll_number,s.reg_number,c.program,c.department
           FROM cases c JOIN students s ON s.id=c.student_id
           WHERE s.name=? COLLATE NOCASE""",
        (import_cell_text(payment.get("NAME")),),
    ).fetchall()
    filters = {
        "ROLL NUMBER": "roll_number",
        "REG. NUMBER": "reg_number",
        "PROGRAM": "program",
        "DEPARTMENT": "department",
    }
    for header, field in filters.items():
        value = import_cell_text(payment.get(header))
        if value:
            candidates = [
                candidate for candidate in candidates
                if import_cell_text(candidate[field]).casefold() == value.casefold()
            ]
    return candidates[0]["case_id"] if len(candidates) == 1 else None

def resolve_import_allocation_case(con, allocation, source_case_map):
    source_report_case_no = import_cell_text(allocation.get("REPORT CASE NO."))
    if source_report_case_no:
        mapped_case_id = source_case_map.get(f"REPORT:{source_report_case_no}")
        if mapped_case_id is not None:
            return mapped_case_id

    source_id = import_cell_text(allocation.get("CASE ID"))
    if source_id and source_id in source_case_map:
        return source_case_map[source_id]

    try:
        case_id = int(source_id)
    except ValueError:
        case_id = 0
    student_name = import_cell_text(allocation.get("STUDENT NAME"))
    # Bulk exports include internal Case IDs; verify identifying details before trusting them.
    if case_id > 0 and student_name:
        case = con.execute(
            """SELECT c.case_id,s.name,s.roll_number,s.reg_number,c.program,c.department
               FROM cases c JOIN students s ON s.id=c.student_id
               WHERE c.case_id=?""",
            (case_id,),
        ).fetchone()
        case_department = (
            import_cell_text(allocation.get("CASE DEPARTMENT"))
            or import_cell_text(allocation.get("CASE TYPE / DEPARTMENT"))
        )
        identity_fields = [
            ("ROLL NUMBER", "roll_number"),
            ("REG. NUMBER", "reg_number"),
            ("PROGRAM", "program"),
        ]
        if case_department:
            identity_fields.append(("CASE DEPARTMENT", "department"))
        provided_fields = [
            (header, field, import_cell_text(allocation.get(header)))
            for header, field in identity_fields
            if import_cell_text(allocation.get(header))
        ]
        if case_department and not import_cell_text(allocation.get("CASE DEPARTMENT")):
            provided_fields.append(("CASE TYPE / DEPARTMENT", "department", case_department))
        if (
            case
            and import_cell_text(case["name"]).casefold() == student_name.casefold()
            and provided_fields
            and all(
                import_cell_text(case[field]).casefold() == value.casefold()
                for _, field, value in provided_fields
            )
        ):
            return case["case_id"]

    payment_case = dict(allocation)
    payment_case["NAME"] = student_name
    payment_case["DEPARTMENT"] = (
        allocation.get("CASE DEPARTMENT")
        or allocation.get("CASE TYPE / DEPARTMENT")
        or ""
    )
    return resolve_import_payment_case(con, payment_case, source_case_map)

@app.route("/export-excel")
@admin_only
def export_excel():
    with db() as con:
        wb = create_excel_workbook(con)
    if IS_VERCEL:
        output = io.BytesIO()
        wb.save(output)
        output.seek(0)
        return send_file(
            output,
            as_attachment=True,
            download_name=f"WORK_OF_AIOU_{date.today().isoformat()}.xlsx",
            mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
    path = EXPORT_DIRECTORY / f"WORK_OF_AIOU_{date.today().isoformat()}.xlsx"
    wb.save(path)
    return send_file(path, as_attachment=True)

@app.route("/export-bulk-payments")
@admin_only
def export_bulk_payments():
    with db() as con:
        receipts = con.execute(
            """SELECT r.*,COUNT(a.id) AS allocation_count,
                      COALESCE(SUM(a.amount),0) AS total_distributed,
                      MAX(0,r.amount_received-COALESCE(SUM(a.amount),0)) AS remaining_balance
               FROM bulk_payment_receipts r
               LEFT JOIN bulk_payment_allocations a ON a.receipt_id=r.id
               GROUP BY r.id ORDER BY r.payment_date,r.id"""
        ).fetchall()
        allocations = con.execute(
            """SELECT r.id AS receipt_id,r.sender_name,r.amount_received,r.payment_date,
                      r.payment_time,r.payment_method,r.reference_number,r.notes,
                      a.id AS allocation_id,a.amount AS allocated_amount,a.purpose,
                      a.department AS allocation_department,
                      a.allocation_purpose AS allocation_purpose,
                      c.case_id,s.name,s.roll_number,s.reg_number,c.program,
                      c.department AS case_department,
                      MAX(0,r.amount_received-COALESCE(t.distributed,0)) AS remaining_balance
               FROM bulk_payment_allocations a
               JOIN bulk_payment_receipts r ON r.id=a.receipt_id
               JOIN cases c ON c.case_id=a.case_id
               JOIN students s ON s.id=c.student_id
               LEFT JOIN (
                   SELECT receipt_id,SUM(amount) AS distributed
                   FROM bulk_payment_allocations GROUP BY receipt_id
               ) t ON t.receipt_id=r.id
               ORDER BY r.payment_date,r.id,a.id"""
        ).fetchall()
        wb = create_bulk_payment_workbook(receipts, allocations)
    output = io.BytesIO()
    wb.save(output)
    output.seek(0)
    return send_file(
        output,
        as_attachment=True,
        download_name=f"BULK_PAYMENT_DETAILS_{date.today().isoformat()}.xlsx",
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )

def create_bulk_payment_workbook(receipts, allocations):
    wb = Workbook()
    receipt_sheet = wb.active
    receipt_sheet.title = "Receipts"
    receipt_sheet.append([
        "RECEIPT ID", "SENDER NAME", "TOTAL AMOUNT RECEIVED", "DATE", "TIME",
        "PAYMENT METHOD", "REFERENCE / TRANSACTION NUMBER", "NOTES",
        "CASE COUNT", "TOTAL DISTRIBUTED", "REMAINING BALANCE",
    ])
    for receipt in receipts:
        receipt_sheet.append([
            receipt["id"], receipt["sender_name"], receipt["amount_received"],
            receipt["payment_date"], receipt["payment_time"], receipt["payment_method"],
            receipt["reference_number"], receipt["notes"], receipt["allocation_count"],
            receipt["total_distributed"], receipt["remaining_balance"],
        ])

    allocation_sheet = wb.create_sheet("Allocations")
    allocation_sheet.append([
        "RECEIPT ID", "SENDER NAME", "TOTAL AMOUNT RECEIVED", "DATE", "TIME",
        "PAYMENT METHOD", "REFERENCE / TRANSACTION NUMBER", "ALLOCATION ID",
        "CASE ID", "STUDENT NAME", "ROLL NUMBER", "REG. NUMBER", "PROGRAM",
        "CASE DEPARTMENT", "DEPARTMENT", "ALLOCATION PURPOSE",
        "ALLOCATED AMOUNT", "PURPOSE / DESCRIPTION",
        "REMAINING BALANCE",
    ])
    for allocation in allocations:
        allocation_sheet.append([
            allocation["receipt_id"], allocation["sender_name"],
            allocation["amount_received"], allocation["payment_date"],
            allocation["payment_time"], allocation["payment_method"],
            allocation["reference_number"], allocation["allocation_id"],
            allocation["case_id"], allocation["name"], allocation["roll_number"],
            allocation["reg_number"], allocation["program"], allocation["case_department"],
            allocation["allocation_department"], allocation["allocation_purpose"],
            allocation["allocated_amount"], allocation["purpose"],
            allocation["remaining_balance"],
        ])

    for sheet in wb.worksheets:
        sheet.freeze_panes = "A2"
        sheet.auto_filter.ref = sheet.dimensions
        for cell in sheet[1]:
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="173B68")
            cell.alignment = Alignment(horizontal="center", wrap_text=True)
        for column in sheet.columns:
            letter = column[0].column_letter
            max_length = max((len(str(cell.value or "")) for cell in column), default=10)
            sheet.column_dimensions[letter].width = min(max(max_length + 2, 12), 34)
    return wb

def create_excel_workbook(con):
    wb = Workbook()
    ws = wb.active
    ws.title = "Students"
    ws.append(STUDENT_FIELDS + ["STUDENT ID", "REPORT CASE NO."])
    has_cases = True
    students = con.execute(
        """SELECT c.*,s.name,s.roll_number,s.reg_number
           FROM cases c JOIN students s ON s.id=c.student_id
           ORDER BY CASE WHEN COALESCE(c.entry_date,'')='' THEN 1 ELSE 0 END,
                    c.entry_date ASC,c.case_id ASC"""
    ).fetchall()
    payments = con.execute(
        """SELECT p.*,p.through_whom AS payment_through_whom,
                  p.payment_given_by AS payment_given_by_export,
                  c.case_id,c.program,c.department,s.name AS student_name,
                  s.roll_number,s.reg_number
           FROM payments p JOIN cases c ON c.case_id=p.case_id
           JOIN students s ON s.id=c.student_id
           ORDER BY CASE WHEN COALESCE(p.payment_date,'')='' THEN 1 ELSE 0 END,
                    p.payment_date ASC,p.case_id ASC,p.id ASC"""
    ).fetchall()
    case_report_numbers = {
        (student["case_id"] if has_cases else student["id"]): report_case_no
        for report_case_no, student in enumerate(students, start=1)
    }
    mapping = {
        "NAME":"name","PROGRAM":"program","ROLL NUMBER":"roll_number","REG. NUMBER":"reg_number",
        "DEPARTMENT":"department","TRANSCRIPT":"transcript","DUPLICATE TRANSCRIPT":"duplicate_transcript",
        "DEGREE":"degree","DUPLICATE DEGREE":"duplicate_degree","VERIFICATION":"verification",
        "NOC":"noc","NAME CORRECTION":"name_correction","OTHER ISSUE":"other_issue","FEE":"fee",
        "OTHER EXPENSE":"other_expense","TOTAL EXPENSE":"total_expense",
        "TOTAL AMOUNT RECEIVED":"total_amount_received","SAVINGS":"savings","ENTRY DATE":"entry_date",
        "REFRENCE":"refrence","THROUGH WHOM":"through_whom","CASE SUBMITTED DATE":"case_submitted_date","STATUS":"status"
    }
    for s in students:
        case_id = s["case_id"] if has_cases else s["id"]
        student_id = s["student_id"] if has_cases else s["id"]
        ws.append([s[mapping[h]] for h in STUDENT_FIELDS] +
                  [student_id, case_report_numbers[case_id]])
    pws = wb.create_sheet("Payments")
    pws.append(PAYMENT_FIELDS + [
        "CASE ID", "REPORT CASE NO.", "ROLL NUMBER", "REG. NUMBER", "PROGRAM", "DEPARTMENT",
    ])
    for p in payments:
        pws.append([
            p["student_name"], p["amount"], p["payment_date"], p["payment_time"],
            p["purpose"], p["payment_through_whom"], p["payment_given_by_export"],
            p["case_id"], case_report_numbers.get(p["case_id"], ""),
            p["roll_number"], p["reg_number"],
            p["program"], p["department"],
        ])
    for sheet in wb.worksheets:
        sheet.freeze_panes = "A2"
        sheet.auto_filter.ref = sheet.dimensions
        for cell in sheet[1]:
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="173B68")
            cell.alignment = Alignment(horizontal="center")
        for col in sheet.columns:
            letter = col[0].column_letter
            maxlen = max((len(str(c.value or "")) for c in col), default=10)
            sheet.column_dimensions[letter].width = min(max(maxlen + 2, 12), 32)
    return wb

@app.route("/reports")
@logged_in
def reports():
    start = request.args.get("start", "")
    end = request.args.get("end", "")
    payment_filters = []
    receipt_filters = []
    case_filters = []
    payment_args = []
    case_args = []
    if start:
        payment_filters.append("p.payment_date>=?")
        receipt_filters.append("r.payment_date>=?")
        case_filters.append("entry_date>=?")
        payment_args.append(start)
        case_args.append(start)
    if end:
        payment_filters.append("p.payment_date<=?")
        receipt_filters.append("r.payment_date<=?")
        case_filters.append("entry_date<=?")
        payment_args.append(end)
        case_args.append(end)
    payment_where = " WHERE " + " AND ".join(payment_filters) if payment_filters else ""
    receipt_where = " WHERE " + " AND ".join(receipt_filters) if receipt_filters else ""
    case_where = " WHERE " + " AND ".join(case_filters) if case_filters else ""
    with db() as con:
        received, purpose_totals = payment_summary(con, start, end)
        students = con.execute(
            """SELECT c.*,c.case_id AS id,s.name,s.roll_number,s.reg_number
               FROM cases c JOIN students s ON s.id=c.student_id
               """ + case_where +
            " ORDER BY CASE WHEN COALESCE(c.entry_date,'')='' THEN 1 ELSE 0 END,"
            "c.entry_date ASC,c.case_id ASC",
            case_args,
        ).fetchall()
        payments = con.execute(
            """SELECT p.*,COALESCE(s.name,p.name,'') AS student_name,
                      c.department,c.program
               FROM payments p
               LEFT JOIN cases c ON c.case_id=p.case_id
               LEFT JOIN students s ON s.id=c.student_id""" + payment_where
            + " ORDER BY CASE WHEN COALESCE(p.payment_date,'')='' THEN 1 ELSE 0 END,"
            "p.payment_date ASC,p.case_id ASC,p.id ASC",
            payment_args,
        ).fetchall()
        bulk_receipts = con.execute(
            """SELECT r.id,r.sender_name,r.amount_received,
                      CASE WHEN length(r.payment_date)=10
                                AND substr(r.payment_date,1,2)='00'
                           THEN '20'||substr(r.payment_date,3)
                           ELSE r.payment_date END AS payment_date,
                      r.payment_time,
                      r.payment_method,r.reference_number,r.notes,
                      COUNT(a.id) AS allocation_count,
                      GROUP_CONCAT(NULLIF(a.department,''), ', ') AS departments,
                      GROUP_CONCAT(NULLIF(a.allocation_purpose,''), ', ') AS purposes,
                      COALESCE(SUM(a.amount),0) AS total_distributed,
                      MAX(0,r.amount_received-COALESCE(SUM(a.amount),0)) AS remaining_balance
               FROM bulk_payment_receipts r
               LEFT JOIN bulk_payment_allocations a ON a.receipt_id=r.id""" +
            receipt_where +
            " GROUP BY r.id ORDER BY CASE WHEN length(r.payment_date)=10"
            " AND substr(r.payment_date,1,2)='00' THEN '20'||substr(r.payment_date,3)"
            " ELSE r.payment_date END ASC,r.id ASC",
            payment_args,
        ).fetchall()
        bulk_allocations = con.execute(
            """SELECT a.id AS allocation_id,a.department,a.allocation_purpose,
                      a.purpose,a.amount,r.id AS receipt_id,r.sender_name,r.payment_date,
                      c.case_id,c.entry_date,s.name,s.roll_number,s.reg_number
               FROM bulk_payment_allocations a
               JOIN bulk_payment_receipts r ON r.id=a.receipt_id
               JOIN cases c ON c.case_id=a.case_id
               JOIN students s ON s.id=c.student_id""" +
            receipt_where +
            " ORDER BY CASE WHEN COALESCE(c.entry_date,'')='' THEN 1 ELSE 0 END,"
            "c.entry_date ASC,c.case_id ASC,r.id ASC,a.id ASC",
            payment_args,
        ).fetchall()
        sender_totals = con.execute(
            """SELECT r.sender_name,COUNT(r.id) AS receipt_count,
                      SUM(r.amount_received) AS total_received,
                      SUM(COALESCE(a.distributed,0)) AS total_distributed,
                      SUM(MAX(0,r.amount_received-COALESCE(a.distributed,0))) AS remaining_balance
               FROM bulk_payment_receipts r
               LEFT JOIN (
                   SELECT receipt_id,SUM(amount) AS distributed
                   FROM bulk_payment_allocations GROUP BY receipt_id
               ) a ON a.receipt_id=r.id""" + receipt_where +
            " GROUP BY r.sender_name ORDER BY r.sender_name COLLATE NOCASE",
            payment_args,
        ).fetchall()
        transaction_filters = []
        if start:
            transaction_filters.append("payment_date>=?")
        if end:
            transaction_filters.append("payment_date<=?")
        transaction_where = (
            " WHERE " + " AND ".join(transaction_filters) if transaction_filters else ""
        )
        student_receipts = con.execute(
            """SELECT s.name,s.roll_number,COALESCE(SUM(t.amount),0) AS total_received
               FROM (
                   SELECT p.case_id,p.amount,p.payment_date FROM payments p""" +
            transaction_where +
            """ UNION ALL
                   SELECT a.case_id,a.amount,r.payment_date
                   FROM bulk_payment_allocations a
                   JOIN bulk_payment_receipts r ON r.id=a.receipt_id""" +
            transaction_where +
            """) t
               JOIN cases c ON c.case_id=t.case_id
               JOIN students s ON s.id=c.student_id
               GROUP BY s.id ORDER BY s.name COLLATE NOCASE""",
            payment_args + payment_args,
        ).fetchall()
        status_counts = {
            row["status"]: row["count"] for row in con.execute(
                "SELECT status,COUNT(*) AS count FROM cases GROUP BY status"
            ).fetchall()
        }
        case_financials = con.execute(
            """SELECT COALESCE(SUM(total_expense),0) AS expenses,
                      COALESCE(SUM(savings),0) AS savings
               FROM cases""" + case_where,
            case_args,
        ).fetchone()
    expenses = float(case_financials["expenses"] or 0)
    savings = float(case_financials["savings"] or 0)
    return render_template("reports.html", students=students, payments=payments, received=received,
                           expenses=expenses, savings=savings, purpose_totals=purpose_totals,
                           status_counts=status_counts, start=start, end=end,
                           bulk_receipts=bulk_receipts, sender_totals=sender_totals,
                           student_receipts=student_receipts,
                           bulk_allocations=bulk_allocations)

def report_excel_rows(con, section, start, end):
    payment_filters = []
    receipt_filters = []
    case_filters = []
    payment_args = []
    case_args = []
    if start:
        payment_filters.append("p.payment_date>=?")
        receipt_filters.append("r.payment_date>=?")
        case_filters.append("entry_date>=?")
        payment_args.append(start)
        case_args.append(start)
    if end:
        payment_filters.append("p.payment_date<=?")
        receipt_filters.append("r.payment_date<=?")
        case_filters.append("entry_date<=?")
        payment_args.append(end)
        case_args.append(end)
    payment_where = " WHERE " + " AND ".join(payment_filters) if payment_filters else ""
    receipt_where = " WHERE " + " AND ".join(receipt_filters) if receipt_filters else ""
    case_where = " WHERE " + " AND ".join(case_filters) if case_filters else ""
    receipt_display_date = (
        "CASE WHEN length(r.payment_date)=10 AND substr(r.payment_date,1,2)='00' "
        "THEN '20'||substr(r.payment_date,3) ELSE r.payment_date END"
    )

    if section == "financial_summary":
        received, _ = payment_summary(con, start, end)
        financials = con.execute(
            """SELECT COALESCE(SUM(total_expense),0) AS expenses,
                      COALESCE(SUM(savings),0) AS savings
               FROM cases""" + case_where,
            case_args,
        ).fetchone()
        return ["Item", "Amount"], [
            ("Amount Received (filtered)", float(received or 0)),
            ("Total Expenses", float(financials["expenses"] or 0)),
            ("Total Savings", float(financials["savings"] or 0)),
        ]

    if section == "case_details":
        rows = con.execute(
            """SELECT c.case_id,c.entry_date,s.name,c.total_expense,c.savings
               FROM cases c JOIN students s ON s.id=c.student_id""" +
            case_where +
            " ORDER BY CASE WHEN COALESCE(c.entry_date,'')='' THEN 1 ELSE 0 END,"
            "c.entry_date ASC,c.case_id ASC",
            case_args,
        ).fetchall()
        return ["Report Case No.", "Student", "Entry Date", "Total Expense", "Savings"], [
            (number, row["name"], row["entry_date"], row["total_expense"], row["savings"])
            for number, row in enumerate(rows, start=1)
        ]

    if section == "purpose_payments":
        _, purpose_totals = payment_summary(con, start, end)
        return ["Purpose", "Amount"], [
            (purpose, amount) for purpose, amount in purpose_totals.items()
        ]

    if section == "case_status":
        rows = con.execute(
            "SELECT status,COUNT(*) AS count FROM cases GROUP BY status"
        ).fetchall()
        return ["Status", "Cases"], [(row["status"], row["count"]) for row in rows]

    if section == "bulk_receipts":
        rows = con.execute(
            f"""SELECT r.id,r.sender_name,r.amount_received,
                       {receipt_display_date} AS payment_date,r.payment_method,
                       COUNT(a.id) AS allocation_count,
                       GROUP_CONCAT(NULLIF(a.department,''), ', ') AS departments,
                       GROUP_CONCAT(NULLIF(a.allocation_purpose,''), ', ') AS purposes,
                       COALESCE(SUM(a.amount),0) AS total_distributed,
                       MAX(0,r.amount_received-COALESCE(SUM(a.amount),0)) AS remaining_balance
                FROM bulk_payment_receipts r
                LEFT JOIN bulk_payment_allocations a ON a.receipt_id=r.id""" +
            receipt_where +
            f" GROUP BY r.id ORDER BY {receipt_display_date} ASC,r.id ASC",
            payment_args,
        ).fetchall()
        return [
            "Sr. No.", "Sender", "Total Received", "Date", "Method", "Cases",
            "Departments", "Purposes", "Distributed", "Remaining",
        ], [
            (number, row["sender_name"], row["amount_received"], row["payment_date"],
             row["payment_method"], row["allocation_count"], row["departments"],
             row["purposes"], row["total_distributed"], row["remaining_balance"])
            for number, row in enumerate(rows, start=1)
        ]

    if section == "bulk_allocations":
        rows = con.execute(
            """SELECT a.department,a.allocation_purpose,a.purpose,a.amount,
                      r.sender_name,c.entry_date,c.case_id,s.name
               FROM bulk_payment_allocations a
               JOIN bulk_payment_receipts r ON r.id=a.receipt_id
               JOIN cases c ON c.case_id=a.case_id
               JOIN students s ON s.id=c.student_id""" +
            receipt_where +
            " ORDER BY CASE WHEN COALESCE(c.entry_date,'')='' THEN 1 ELSE 0 END,"
            "c.entry_date ASC,c.case_id ASC,r.id ASC,a.id ASC",
            payment_args,
        ).fetchall()
        return [
            "Sr. No.", "Student", "Sender", "Case Entry Date", "Department",
            "Purpose", "Purpose / Description", "Amount",
        ], [
            (number, row["name"], row["sender_name"], row["entry_date"],
             row["department"], row["allocation_purpose"], row["purpose"], row["amount"])
            for number, row in enumerate(rows, start=1)
        ]

    if section == "sender_totals":
        rows = con.execute(
            """SELECT r.sender_name,COUNT(r.id) AS receipt_count,
                      SUM(r.amount_received) AS total_received,
                      SUM(COALESCE(a.distributed,0)) AS total_distributed,
                      SUM(MAX(0,r.amount_received-COALESCE(a.distributed,0))) AS remaining_balance
               FROM bulk_payment_receipts r
               LEFT JOIN (
                   SELECT receipt_id,SUM(amount) AS distributed
                   FROM bulk_payment_allocations GROUP BY receipt_id
               ) a ON a.receipt_id=r.id""" + receipt_where +
            " GROUP BY r.sender_name ORDER BY r.sender_name COLLATE NOCASE",
            payment_args,
        ).fetchall()
        return ["Sender", "Receipts", "Total Received", "Distributed", "Remaining"], [
            (row["sender_name"], row["receipt_count"], row["total_received"],
             row["total_distributed"], row["remaining_balance"])
            for row in rows
        ]

    if section == "student_receipts":
        transaction_filters = []
        if start:
            transaction_filters.append("payment_date>=?")
        if end:
            transaction_filters.append("payment_date<=?")
        transaction_where = (
            " WHERE " + " AND ".join(transaction_filters) if transaction_filters else ""
        )
        rows = con.execute(
            """SELECT s.name,s.roll_number,COALESCE(SUM(t.amount),0) AS total_received
               FROM (
                   SELECT p.case_id,p.amount,p.payment_date FROM payments p""" +
            transaction_where +
            """ UNION ALL
                   SELECT a.case_id,a.amount,r.payment_date
                   FROM bulk_payment_allocations a
                   JOIN bulk_payment_receipts r ON r.id=a.receipt_id""" +
            transaction_where +
            """) t
               JOIN cases c ON c.case_id=t.case_id
               JOIN students s ON s.id=c.student_id
               GROUP BY s.id ORDER BY s.name COLLATE NOCASE""",
            payment_args + payment_args,
        ).fetchall()
        return ["Student", "Roll Number", "Allocated / Paid"], [
            (row["name"], row["roll_number"], row["total_received"]) for row in rows
        ]

    abort(404)

@app.route("/reports/export/<section>.xlsx")
@logged_in
def report_export_excel(section):
    section_titles = {
        "financial_summary": ("Financial Summary", "financial_summary"),
        "case_details": ("Case Details", "case_details"),
        "purpose_payments": ("Purpose-wise Payments", "purpose_payments"),
        "case_status": ("Case Status Summary", "case_status"),
        "bulk_receipts": ("Bulk Receipts", "bulk_receipts"),
        "bulk_allocations": ("Bulk Allocation Details", "bulk_allocations"),
        "sender_totals": ("Sender-wise Receipts", "sender_totals"),
        "student_receipts": ("Student-wise Allocated Receipts", "student_receipts"),
    }
    if section not in section_titles:
        abort(404)

    start = request.args.get("start", "")
    end = request.args.get("end", "")
    with db() as con:
        headers, rows = report_excel_rows(con, section, start, end)

    title, filename = section_titles[section]
    wb = Workbook()
    sheet = wb.active
    sheet.title = title[:31]
    sheet.append(headers)
    for row in rows:
        sheet.append(row)
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions
    for cell in sheet[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="173B68")
        cell.alignment = Alignment(horizontal="center", wrap_text=True)
    for column in sheet.columns:
        letter = column[0].column_letter
        max_length = max((len(str(cell.value or "")) for cell in column), default=10)
        sheet.column_dimensions[letter].width = min(max(max_length + 2, 12), 34)

    output = io.BytesIO()
    wb.save(output)
    output.seek(0)
    return send_file(
        output,
        as_attachment=True,
        download_name=f"{filename}_{date.today().isoformat()}.xlsx",
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )

@app.route("/reports/pdf")
@admin_only
def report_pdf():
    with db() as con:
        rows = con.execute(
            """SELECT s.name,c.program,s.roll_number,c.department,c.total_expense,
                      c.total_amount_received,c.savings,c.status,c.case_id,c.entry_date
               FROM cases c JOIN students s ON s.id=c.student_id
               ORDER BY CASE WHEN COALESCE(c.entry_date,'')='' THEN 1 ELSE 0 END,
                        c.entry_date ASC,c.case_id ASC"""
        ).fetchall()
    output = io.BytesIO() if IS_VERCEL else None
    path = EXPORT_DIRECTORY / "student_report.pdf"
    destination = output if output is not None else str(path)
    doc = SimpleDocTemplate(destination, pagesize=landscape(A4))
    styles = getSampleStyleSheet()
    elements = [Paragraph("WORK OF AIOU - Student Financial Report", styles["Title"]), Spacer(1, 14)]
    data = [["Report Case No.","Name","Program","Department","Entry Date","Roll Number",
             "Expense","Received","Savings","Status"]]
    for serial_number, r in enumerate(rows, start=1):
        data.append([str(serial_number),str(r["name"]),str(r["program"]),
                     str(r["department"]),str(r["entry_date"] or ""),
                     str(r["roll_number"]),
                     f'{float(r["total_expense"] or 0):,.2f}',f'{float(r["total_amount_received"] or 0):,.2f}',
                     f'{float(r["savings"] or 0):,.2f}',str(r["status"])])
    table = Table(data, colWidths=[75, 105, 55, 65, 60, 70, 62, 62, 58, 50], repeatRows=1)
    table.setStyle(TableStyle([
        ("BACKGROUND",(0,0),(-1,0),colors.HexColor("#173B68")),
        ("TEXTCOLOR",(0,0),(-1,0),colors.white),("GRID",(0,0),(-1,-1),0.4,colors.grey),
        ("FONTSIZE",(0,0),(-1,-1),8),("ROWBACKGROUNDS",(0,1),(-1,-1),[colors.white,colors.HexColor("#F1F5F9")])
    ]))
    elements.append(table)
    doc.build(elements)
    if output is not None:
        output.seek(0)
        return send_file(
            output,
            as_attachment=True,
            download_name="student_report.pdf",
            mimetype="application/pdf",
        )
    return send_file(path, as_attachment=True)

@app.route("/backup", methods=["POST"])
@admin_only
def backup():
    flash(
        "Database backups are managed through Neon branches and point-in-time restore.",
        "info",
    )
    return redirect(url_for("import_export"))

@app.route("/backups")
@admin_only
def backups():
    items = [] if IS_VERCEL else sorted(
        BACKUP_DIRECTORY.glob("*.db"), key=lambda p: p.stat().st_mtime, reverse=True
    )
    return render_template(
        "backups.html", backups=items, vercel_deployment=IS_VERCEL
    )

@app.route("/backups/download/<name>")
@admin_only
def backup_download(name):
    if Path(name).name != name:
        abort(400)
    path = BACKUP_DIRECTORY / name
    if not path.exists():
        abort(404)
    if not name.lower().endswith(".db"):
        abort(400)
    return send_file(
        path,
        as_attachment=True,
        download_name=name,
        mimetype="application/vnd.sqlite3",
    )

@app.route("/backups/export-excel/<name>")
@admin_only
def backup_export_excel(name):
    flash(
        f"SQLite backup {name} cannot be exported here. Database backups are managed "
        "through Neon branches and point-in-time restore.",
        "info",
    )
    return redirect(url_for("import_export"))

@app.route("/backups/restore/<name>", methods=["POST"])
@admin_only
def backup_restore(name):
    flash(
        f"SQLite backup {name} cannot be restored here. Database backups are managed "
        "through Neon branches and point-in-time restore.",
        "info",
    )
    return redirect(url_for("import_export"))

@app.errorhandler(403)
def forbidden(e):
    return render_template("error.html", code=403, message="You do not have permission to perform this action."), 403

@app.errorhandler(404)
def not_found(e):
    return render_template("error.html", code=404, message="The requested page or record was not found."), 404

@app.errorhandler(413)
def too_large(e):
    max_size_mb = MAX_CONTENT_LENGTH_BYTES // (1024 * 1024)
    return render_template(
        "error.html",
        code=413,
        message=f"The uploaded file is too large. Maximum size is {max_size_mb} MB.",
    ), 413

if not IS_VERCEL:
    init_db()

if __name__ == "__main__":
    print("WORK OF AIOU is starting at http://127.0.0.1:5000")
    app.run(host="127.0.0.1", port=5000, debug=False)
