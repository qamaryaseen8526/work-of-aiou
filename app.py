import os, secrets, sqlite3, io, csv
from datetime import datetime, date
from functools import wraps
from pathlib import Path

from flask import (Flask, render_template, request, redirect, url_for, session,
                   flash, send_file, abort)
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename
from dotenv import load_dotenv
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill, Alignment
from reportlab.lib.pagesizes import A4, landscape
from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
from reportlab.lib import colors
from reportlab.lib.styles import getSampleStyleSheet

ROOT = Path(__file__).resolve().parent
for folder in ["database", "backups", "exports", "imports"]:
    (ROOT / folder).mkdir(exist_ok=True)

ENV_PATH = ROOT / ".env"
if not ENV_PATH.exists():
    generated_admin_password = secrets.token_urlsafe(14)
    generated_secret = secrets.token_urlsafe(40)
    ENV_PATH.write_text(
        "ADMIN_USERNAME=admin\n"
        f"ADMIN_PASSWORD={generated_admin_password}\n"
        "OPERATOR_CNIC=ENTER_YOUR_CNIC\n"
        "OPERATOR_PASSWORD=CHANGE_THIS_OPERATOR_PASSWORD\n"
        f"SECRET_KEY={generated_secret}\n",
        encoding="utf-8"
    )
    print("\n" + "=" * 60)
    print("WORK OF AIOU - INITIAL ADMIN CREDENTIALS")
    print("Username: admin")
    print(f"Password: {generated_admin_password}")
    print("Save this password safely. It is also stored in your local .env file.")
    print("=" * 60 + "\n")

load_dotenv(ENV_PATH, override=True)
app = Flask(__name__)
app.secret_key = os.getenv("SECRET_KEY") or secrets.token_urlsafe(40)
app.config["MAX_CONTENT_LENGTH"] = 12 * 1024 * 1024
DB = ROOT / "database" / "work_of_aiou.db"

STUDENT_FIELDS = [
    "NAME", "PROGRAM", "ROLL NUMBER", "REG. NUMBER", "DEPARTMENT",
    "TRANSCRIPT", "DUPLICATE TRANSCRIPT", "DEGREE", "DUPLICATE DEGREE",
    "VERIFICATION", "NOC", "NAME CORRECTION", "OTHER ISSUE", "FEE",
    "OTHER EXPENSE", "TOTAL EXPENSE", "TOTAL AMOUNT RECEIVED", "SAVINGS",
    "ENTRY DATE", "REFRENCE", "THROUGH WHOM", "CASE SUBMITTED DATE", "STATUS"
]
PAYMENT_FIELDS = ["NAME", "AMOUNT", "DATE", "TIME", "PURPOSE"]
PURPOSES = ["NAME", "TRANSCRIPT", "DUPLICATE TRANSCRIPT", "DEGREE",
            "DUPLICATE DEGREE", "VERIFICATION", "NOC", "NAME CORRECTION", "OTHER ISSUE"]
STATUSES = ["Pending", "In Progress", "Completed", "Rejected"]
NUMERIC_FIELDS = {"FEE", "OTHER EXPENSE", "TOTAL EXPENSE", "TOTAL AMOUNT RECEIVED", "SAVINGS"}

def db():
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    return conn

def init_db():
    with db() as con:
        con.executescript("""
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT UNIQUE NOT NULL,
            display_name TEXT NOT NULL,
            role TEXT NOT NULL CHECK(role IN ('admin','operator')),
            password_hash TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS students (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL DEFAULT '',
            program TEXT DEFAULT '', roll_number TEXT DEFAULT '',
            reg_number TEXT DEFAULT '', department TEXT DEFAULT '',
            transcript TEXT DEFAULT '', duplicate_transcript TEXT DEFAULT '',
            degree TEXT DEFAULT '', duplicate_degree TEXT DEFAULT '',
            verification TEXT DEFAULT '', noc TEXT DEFAULT '',
            name_correction TEXT DEFAULT '', other_issue TEXT DEFAULT '',
            fee REAL DEFAULT 0, other_expense REAL DEFAULT 0,
            total_expense REAL DEFAULT 0, total_amount_received REAL DEFAULT 0,
            savings REAL DEFAULT 0, entry_date TEXT DEFAULT '',
            refrence TEXT DEFAULT '', through_whom TEXT DEFAULT '',
            case_submitted_date TEXT DEFAULT '', status TEXT DEFAULT 'Pending',
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS payments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            student_id INTEGER NOT NULL,
            name TEXT NOT NULL DEFAULT '',
            amount REAL NOT NULL DEFAULT 0,
            payment_date TEXT DEFAULT '',
            payment_time TEXT DEFAULT '',
            purpose TEXT NOT NULL DEFAULT 'NAME',
            created_at TEXT NOT NULL,
            FOREIGN KEY(student_id) REFERENCES students(id) ON DELETE CASCADE
        );
        CREATE TABLE IF NOT EXISTS activity_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT, action TEXT, details TEXT, created_at TEXT
        );
        """)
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
        con.execute("DELETE FROM users WHERE role NOT IN ('admin','operator')")

def log_action(action, details=""):
    with db() as con:
        con.execute("INSERT INTO activity_logs(username,action,details,created_at) VALUES(?,?,?,?)",
                    (session.get("username", "system"), action, details, datetime.now().isoformat(timespec="seconds")))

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

@app.context_processor
def inject_globals():
    if "_csrf" not in session:
        session["_csrf"] = secrets.token_urlsafe(24)
    return dict(current_user=session.get("display_name"), current_role=session.get("role"),
                csrf_token=session.get("_csrf"), purposes=PURPOSES, statuses=STATUSES)

def refresh_totals(con, student_id):
    s = con.execute("SELECT fee,other_expense FROM students WHERE id=?", (student_id,)).fetchone()
    if not s:
        return
    received = con.execute("SELECT COALESCE(SUM(amount),0) AS total FROM payments WHERE student_id=?",
                           (student_id,)).fetchone()["total"]
    expense = float(s["fee"] or 0) + float(s["other_expense"] or 0)
    con.execute("""UPDATE students SET total_expense=?, total_amount_received=?, savings=? WHERE id=?""",
                (expense, received, received-expense, student_id))

def clean_float(value):
    try:
        return float(str(value or "0").replace(",", "").strip() or 0)
    except ValueError:
        return 0.0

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
            values["other_expense"] = clean_float(raw)
        elif f == "FEE":
            values["fee"] = clean_float(raw)
        elif f not in ("TOTAL EXPENSE", "TOTAL AMOUNT RECEIVED", "SAVINGS"):
            key = f.lower().replace(" ", "_")
            values[key] = raw
    values["total_expense"] = values.get("fee", 0) + values.get("other_expense", 0)
    return values

@app.route("/")
def index():
    return redirect(url_for("dashboard") if session.get("user_id") else url_for("login"))

@app.route("/login", methods=["GET", "POST"])
def login():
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

@app.route("/dashboard")
@logged_in
def dashboard():
    with db() as con:
        stats = {
            "students": con.execute("SELECT COUNT(*) FROM students").fetchone()[0],
            "cases": con.execute("SELECT COUNT(*) FROM students").fetchone()[0],
            "received": con.execute("SELECT COALESCE(SUM(amount),0) FROM payments").fetchone()[0],
            "expenses": con.execute("SELECT COALESCE(SUM(total_expense),0) FROM students").fetchone()[0],
            "savings": con.execute("SELECT COALESCE(SUM(savings),0) FROM students").fetchone()[0],
            "pending": con.execute("SELECT COUNT(*) FROM students WHERE status='Pending'").fetchone()[0],
            "completed": con.execute("SELECT COUNT(*) FROM students WHERE status='Completed'").fetchone()[0],
        }
        recent_students = con.execute("SELECT * FROM students ORDER BY id DESC LIMIT 7").fetchall()
        recent_payments = con.execute("""SELECT p.*,s.name AS student_name FROM payments p
                                         JOIN students s ON s.id=p.student_id
                                         ORDER BY p.id DESC LIMIT 7""").fetchall()
    return render_template("dashboard.html", stats=stats, students=recent_students, payments=recent_payments)

@app.route("/students")
@logged_in
def students():
    q = request.args.get("q", "").strip()
    status = request.args.get("status", "")
    sql = "SELECT * FROM students WHERE 1=1"
    args = []
    if q:
        sql += " AND (name LIKE ? OR roll_number LIKE ? OR reg_number LIKE ?)"
        args += [f"%{q}%"] * 3
    if status in STATUSES:
        sql += " AND status=?"
        args.append(status)
    sql += " ORDER BY id DESC"
    with db() as con:
        rows = con.execute(sql, args).fetchall()
    return render_template("students.html", students=rows, q=q, selected_status=status)

@app.route("/students/new", methods=["GET", "POST"])
@logged_in
def student_new():
    if request.method == "POST":
        v = student_values(request.form)
        if not v["name"]:
            flash("Student name is required.", "danger")
            return render_template("student_form.html", student=None, fields=STUDENT_FIELDS)
        cols = list(v.keys())
        with db() as con:
            cur = con.execute(f"INSERT INTO students({','.join(cols)},created_at) VALUES({','.join('?' for _ in cols)},?)",
                              [v[c] for c in cols] + [datetime.now().isoformat(timespec="seconds")])
            refresh_totals(con, cur.lastrowid)
        log_action("Add student", v["name"])
        flash("Student record saved.", "success")
        return redirect(url_for("students"))
    return render_template("student_form.html", student=None, fields=STUDENT_FIELDS)

@app.route("/students/<int:sid>/edit", methods=["GET", "POST"])
@admin_only
def student_edit(sid):
    with db() as con:
        s = con.execute("SELECT * FROM students WHERE id=?", (sid,)).fetchone()
        if not s:
            abort(404)
        if request.method == "POST":
            v = student_values(request.form)
            cols = list(v.keys())
            con.execute("UPDATE students SET " + ",".join(f"{c}=?" for c in cols) + " WHERE id=?",
                        [v[c] for c in cols] + [sid])
            refresh_totals(con, sid)
            log_action("Edit student", f"Student ID {sid}")
            flash("Student record updated.", "success")
            return redirect(url_for("students"))
    return render_template("student_form.html", student=s, fields=STUDENT_FIELDS)

@app.route("/students/<int:sid>")
@logged_in
def student_detail(sid):
    with db() as con:
        s = con.execute("SELECT * FROM students WHERE id=?", (sid,)).fetchone()
        if not s:
            abort(404)
        payments = con.execute("SELECT * FROM payments WHERE student_id=? ORDER BY id DESC", (sid,)).fetchall()
    return render_template("student_detail.html", student=s, payments=payments)

@app.route("/students/<int:sid>/delete", methods=["POST"])
@admin_only
def student_delete(sid):
    with db() as con:
        con.execute("DELETE FROM students WHERE id=?", (sid,))
    log_action("Delete student", f"Student ID {sid}")
    flash("Student and linked payments deleted.", "success")
    return redirect(url_for("students"))

@app.route("/payments")
@logged_in
def payments():
    with db() as con:
        rows = con.execute("""SELECT p.*,s.name AS student_name FROM payments p
                              JOIN students s ON s.id=p.student_id ORDER BY p.id DESC""").fetchall()
    return render_template("payments.html", payments=rows)

@app.route("/payments/new", methods=["GET", "POST"])
@logged_in
def payment_new():
    with db() as con:
        student_rows = con.execute("SELECT id,name,roll_number FROM students ORDER BY name").fetchall()
    if request.method == "POST":
        sid = request.form.get("student_id", type=int)
        amount = clean_float(request.form.get("amount"))
        purpose = request.form.get("purpose", "")
        if purpose not in PURPOSES or not sid or not any(x["id"] == sid for x in student_rows):
            flash("Please select a valid student and purpose.", "danger")
        else:
            with db() as con:
                student = con.execute("SELECT name FROM students WHERE id=?", (sid,)).fetchone()
                con.execute("""INSERT INTO payments(student_id,name,amount,payment_date,payment_time,purpose,created_at)
                               VALUES(?,?,?,?,?,?,?)""",
                            (sid, student["name"], amount, request.form.get("payment_date",""),
                             request.form.get("payment_time",""), purpose, datetime.now().isoformat(timespec="seconds")))
                refresh_totals(con, sid)
            log_action("Add payment", f"{amount} / {purpose}")
            flash("Payment saved.", "success")
            return redirect(url_for("payments"))
    return render_template("payment_form.html", students=student_rows, payment=None)

@app.route("/payments/<int:pid>/edit", methods=["GET", "POST"])
@admin_only
def payment_edit(pid):
    with db() as con:
        p = con.execute("SELECT * FROM payments WHERE id=?", (pid,)).fetchone()
        student_rows = con.execute("SELECT id,name,roll_number FROM students ORDER BY name").fetchall()
        if not p:
            abort(404)
        if request.method == "POST":
            sid = request.form.get("student_id", type=int)
            if not sid or request.form.get("purpose") not in PURPOSES:
                flash("Select a valid student and purpose.", "danger")
            else:
                old_sid = p["student_id"]
                st = con.execute("SELECT name FROM students WHERE id=?", (sid,)).fetchone()
                con.execute("""UPDATE payments SET student_id=?,name=?,amount=?,payment_date=?,payment_time=?,purpose=?
                               WHERE id=?""",
                            (sid, st["name"], clean_float(request.form.get("amount")),
                             request.form.get("payment_date",""), request.form.get("payment_time",""),
                             request.form.get("purpose"), pid))
                refresh_totals(con, old_sid)
                refresh_totals(con, sid)
                log_action("Edit payment", f"Payment ID {pid}")
                flash("Payment updated.", "success")
                return redirect(url_for("payments"))
    return render_template("payment_form.html", students=student_rows, payment=p)

@app.route("/payments/<int:pid>/delete", methods=["POST"])
@admin_only
def payment_delete(pid):
    with db() as con:
        p = con.execute("SELECT student_id FROM payments WHERE id=?", (pid,)).fetchone()
        if p:
            con.execute("DELETE FROM payments WHERE id=?", (pid,))
            refresh_totals(con, p["student_id"])
    log_action("Delete payment", f"Payment ID {pid}")
    flash("Payment deleted.", "success")
    return redirect(url_for("payments"))

@app.route("/import-export")
@admin_only
def import_export():
    return render_template("import_export.html")

@app.route("/import-excel", methods=["POST"])
@admin_only
def import_excel():
    f = request.files.get("excel_file")
    if not f or not f.filename.lower().endswith(".xlsx"):
        flash("Please select an .xlsx file. Convert legacy .xls files to .xlsx first.", "danger")
        return redirect(url_for("import_export"))
    filename = secure_filename(f.filename)
    saved = ROOT / "imports" / filename
    f.save(saved)
    try:
        wb = load_workbook(saved, data_only=True)
        imported_students = 0
        imported_payments = 0
        errors = []
        with db() as con:
            for ws in wb.worksheets:
                rows = list(ws.iter_rows(values_only=True))
                header_row = None
                for idx, row in enumerate(rows):
                    vals = [str(x).strip().upper() if x is not None else "" for x in row]
                    if "ROLL NUMBER" in vals and "REG. NUMBER" in vals and "PROGRAM" in vals:
                        header_row = idx
                        break
                if header_row is not None:
                    headers = [str(x).strip().upper() if x is not None else "" for x in rows[header_row]]
                    for row in rows[header_row+1:]:
                        data = dict(zip(headers, row))
                        name = str(data.get("NAME", "") or "").strip()
                        if not name:
                            continue
                        try:
                            fee = clean_float(data.get("FEE"))
                            other = clean_float(data.get("OTHER EXPENSE"))
                            vals_map = {
                                "name": name, "program": str(data.get("PROGRAM") or ""),
                                "roll_number": str(data.get("ROLL NUMBER") or ""),
                                "reg_number": str(data.get("REG. NUMBER") or ""),
                                "department": str(data.get("DEPARTMENT") or ""),
                                "transcript": str(data.get("TRANSCRIPT") or ""),
                                "duplicate_transcript": str(data.get("DUPLICATE TRANSCRIPT") or ""),
                                "degree": str(data.get("DEGREE") or ""),
                                "duplicate_degree": str(data.get("DUPLICATE DEGREE") or ""),
                                "verification": str(data.get("VERIFICATION") or ""),
                                "noc": str(data.get("NOC") or ""),
                                "name_correction": str(data.get("NAME CORRECTION") or ""),
                                "other_issue": str(data.get("OTHER ISSUE") or ""),
                                "fee": fee, "other_expense": other, "total_expense": fee+other,
                                "total_amount_received": 0, "savings": -(fee+other),
                                "entry_date": str(data.get("ENTRY DATE") or ""),
                                "refrence": str(data.get("REFRENCE") or ""),
                                "through_whom": str(data.get("THROUGH WHOM") or ""),
                                "case_submitted_date": str(data.get("CASE SUBMITTED DATE") or ""),
                                "status": str(data.get("STATUS") or "Pending")
                            }
                            duplicate = con.execute("SELECT id FROM students WHERE roll_number=? AND reg_number=?",
                                                     (vals_map["roll_number"], vals_map["reg_number"])).fetchone()
                            if duplicate and (vals_map["roll_number"] or vals_map["reg_number"]):
                                errors.append(f"Skipped possible duplicate student: {name}")
                                continue
                            cols = list(vals_map.keys())
                            cur = con.execute(f"INSERT INTO students({','.join(cols)},created_at) VALUES({','.join('?' for _ in cols)},?)",
                                              [vals_map[c] for c in cols] + [datetime.now().isoformat(timespec="seconds")])
                            imported_students += 1
                        except Exception as e:
                            errors.append(f"Student {name}: {e}")
                # Find a standalone payment header row in this sheet.
                for idx, row in enumerate(rows):
                    vals = [str(x).strip().upper() if x is not None else "" for x in row]
                    if all(x in vals for x in ["NAME", "AMOUNT", "DATE", "TIME", "PURPOSE"]):
                        headers = vals
                        for prow in rows[idx+1:]:
                            d = dict(zip(headers, prow))
                            pname = str(d.get("NAME") or "").strip()
                            amount = d.get("AMOUNT")
                            purpose = str(d.get("PURPOSE") or "").strip().upper()
                            if not pname or amount is None or purpose not in PURPOSES:
                                continue
                            student = con.execute("SELECT id,name FROM students WHERE name=? COLLATE NOCASE ORDER BY id DESC LIMIT 1",
                                                  (pname,)).fetchone()
                            if not student:
                                errors.append(f"Payment skipped: no matching student named {pname}")
                                continue
                            con.execute("""INSERT INTO payments(student_id,name,amount,payment_date,payment_time,purpose,created_at)
                                           VALUES(?,?,?,?,?,?,?)""",
                                        (student["id"], pname, clean_float(amount), str(d.get("DATE") or ""),
                                         str(d.get("TIME") or ""), purpose, datetime.now().isoformat(timespec="seconds")))
                            imported_payments += 1
            for row in con.execute("SELECT id FROM students").fetchall():
                refresh_totals(con, row["id"])
        log_action("Excel import", f"{imported_students} students, {imported_payments} payments")
        msg = f"Imported {imported_students} students and {imported_payments} payments."
        if errors:
            (ROOT / "exports" / "import_errors.txt").write_text("\n".join(errors), encoding="utf-8")
            msg += f" {len(errors)} records were skipped; see exports/import_errors.txt."
        flash(msg, "success")
    except Exception as e:
        flash(f"Could not read workbook: {e}", "danger")
    return redirect(url_for("import_export"))

@app.route("/export-excel")
@admin_only
def export_excel():
    wb = Workbook()
    ws = wb.active
    ws.title = "Students"
    ws.append(STUDENT_FIELDS)
    with db() as con:
        students = con.execute("SELECT * FROM students ORDER BY id").fetchall()
        payments = con.execute("SELECT p.*,s.name AS student_name FROM payments p JOIN students s ON s.id=p.student_id ORDER BY p.id").fetchall()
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
        ws.append([s[mapping[h]] for h in STUDENT_FIELDS])
    pws = wb.create_sheet("Payments")
    pws.append(PAYMENT_FIELDS)
    for p in payments:
        pws.append([p["student_name"], p["amount"], p["payment_date"], p["payment_time"], p["purpose"]])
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
    path = ROOT / "exports" / f"WORK_OF_AIOU_{date.today().isoformat()}.xlsx"
    wb.save(path)
    return send_file(path, as_attachment=True)

@app.route("/reports")
@logged_in
def reports():
    start = request.args.get("start", "")
    end = request.args.get("end", "")
    with db() as con:
        students = con.execute("SELECT * FROM students ORDER BY id DESC").fetchall()
        sql = "SELECT p.*,s.name AS student_name FROM payments p JOIN students s ON s.id=p.student_id WHERE 1=1"
        args = []
        if start:
            sql += " AND p.payment_date>=?"
            args.append(start)
        if end:
            sql += " AND p.payment_date<=?"
            args.append(end)
        payments = con.execute(sql + " ORDER BY p.payment_date DESC", args).fetchall()
    received = sum(float(p["amount"] or 0) for p in payments)
    expenses = sum(float(s["total_expense"] or 0) for s in students)
    savings = sum(float(s["savings"] or 0) for s in students)
    purpose_totals = {}
    for p in payments:
        purpose_totals[p["purpose"]] = purpose_totals.get(p["purpose"], 0) + float(p["amount"] or 0)
    return render_template("reports.html", students=students, payments=payments, received=received,
                           expenses=expenses, savings=savings, purpose_totals=purpose_totals,
                           start=start, end=end)

@app.route("/reports/pdf")
@admin_only
def report_pdf():
    with db() as con:
        rows = con.execute("SELECT name,program,roll_number,total_expense,total_amount_received,savings,status FROM students ORDER BY id DESC").fetchall()
    path = ROOT / "exports" / "student_report.pdf"
    doc = SimpleDocTemplate(str(path), pagesize=landscape(A4))
    styles = getSampleStyleSheet()
    elements = [Paragraph("WORK OF AIOU - Student Financial Report", styles["Title"]), Spacer(1, 14)]
    data = [["Name","Program","Roll Number","Expense","Received","Savings","Status"]]
    for r in rows:
        data.append([str(r["name"]),str(r["program"]),str(r["roll_number"]),
                     f'{float(r["total_expense"] or 0):,.2f}',f'{float(r["total_amount_received"] or 0):,.2f}',
                     f'{float(r["savings"] or 0):,.2f}',str(r["status"])])
    table = Table(data, repeatRows=1)
    table.setStyle(TableStyle([
        ("BACKGROUND",(0,0),(-1,0),colors.HexColor("#173B68")),
        ("TEXTCOLOR",(0,0),(-1,0),colors.white),("GRID",(0,0),(-1,-1),0.4,colors.grey),
        ("FONTSIZE",(0,0),(-1,-1),8),("ROWBACKGROUNDS",(0,1),(-1,-1),[colors.white,colors.HexColor("#F1F5F9")])
    ]))
    elements.append(table)
    doc.build(elements)
    return send_file(path, as_attachment=True)

@app.route("/backup", methods=["POST"])
@admin_only
def backup():
    target = ROOT / "backups" / f"work_of_aiou_{datetime.now().strftime('%Y%m%d_%H%M%S')}.db"
    with db() as con:
        dest = sqlite3.connect(target)
        con.backup(dest)
        dest.close()
    log_action("Database backup", target.name)
    flash(f"Backup created: {target.name}", "success")
    return redirect(url_for("import_export"))

@app.route("/backups")
@admin_only
def backups():
    items = sorted((ROOT / "backups").glob("*.db"), key=lambda p: p.stat().st_mtime, reverse=True)
    return render_template("backups.html", backups=items)

@app.route("/backups/download/<name>")
@admin_only
def backup_download(name):
    if Path(name).name != name:
        abort(400)
    path = ROOT / "backups" / name
    if not path.exists():
        abort(404)
    return send_file(path, as_attachment=True)

@app.route("/backups/restore/<name>", methods=["POST"])
@admin_only
def backup_restore(name):
    if Path(name).name != name:
        abort(400)
    source = ROOT / "backups" / name
    if not source.exists():
        abort(404)
    # Keep a safety backup before replacing the current database.
    safety = ROOT / "backups" / f"before_restore_{datetime.now().strftime('%Y%m%d_%H%M%S')}.db"
    with db() as con:
        dest = sqlite3.connect(safety)
        con.backup(dest)
        dest.close()
    test = sqlite3.connect(source)
    try:
        test.execute("PRAGMA integrity_check").fetchone()
    finally:
        test.close()
    import shutil
    shutil.copy2(source, DB)
    flash("Database restored. Please log in again if your session expires.", "success")
    session.clear()
    return redirect(url_for("login"))

@app.errorhandler(403)
def forbidden(e):
    return render_template("error.html", code=403, message="You do not have permission to perform this action."), 403

@app.errorhandler(404)
def not_found(e):
    return render_template("error.html", code=404, message="The requested page or record was not found."), 404

@app.errorhandler(413)
def too_large(e):
    return render_template("error.html", code=413, message="The uploaded file is too large. Maximum size is 12 MB."), 413

init_db()

if __name__ == "__main__":
    print("WORK OF AIOU is starting at http://127.0.0.1:5000")
    app.run(host="127.0.0.1", port=5000, debug=False)
