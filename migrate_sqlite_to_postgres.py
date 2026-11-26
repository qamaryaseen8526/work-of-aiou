import argparse
import os
import sqlite3
from pathlib import Path

from dotenv import load_dotenv

from backend.pgdb import create_schema, db


ROOT = Path(__file__).resolve().parent
TABLES = (
    "users",
    "activity_logs",
    "students",
    "cases",
    "case_number_state",
    "payments",
    "bulk_payment_receipts",
    "bulk_payment_allocations",
    "legacy_students",
    "legacy_payments",
)
SERIAL_KEYS = {
    "users": "id",
    "activity_logs": "id",
    "students": "id",
    "cases": "case_id",
    "payments": "id",
    "bulk_payment_receipts": "id",
    "bulk_payment_allocations": "id",
    "legacy_students": "id",
    "legacy_payments": "id",
}
CASE_FIELDS = (
    "program", "department", "transcript", "duplicate_transcript", "degree",
    "duplicate_degree", "verification", "noc", "name_correction", "other_issue",
    "fee", "other_expense", "total_expense", "total_amount_received", "savings",
    "entry_date", "refrence", "through_whom", "case_submitted_date", "status",
)
REQUIRED_EMPTY_TABLES = (
    "activity_logs",
    "students",
    "cases",
    "payments",
    "bulk_payment_receipts",
    "bulk_payment_allocations",
    "legacy_students",
    "legacy_payments",
)


def source_value(row, name, default=None):
    return row[name] if name in row.keys() else default


def identity_key(name, roll_number, reg_number):
    return repr(tuple(
        "" if value is None else str(value).strip().casefold()
        for value in (name, roll_number, reg_number)
    ))


def migrated_case_value(row, key):
    value = source_value(row, key)
    if key == "case_number" and value is None:
        return source_value(row, "case_id")
    if key in ("fee", "other_expense") and value is not None:
        return str(value)
    if value is None and key in ("fee", "other_expense"):
        return "0"
    return value


def insert_rows(con, table, columns, rows):
    if not rows:
        return 0
    names = ",".join(columns)
    placeholders = ",".join("%s" for _ in columns)
    statement = f"INSERT INTO {table}({names}) VALUES({placeholders})"
    for row in rows:
        con.execute(statement, row)
    return len(rows)


def migrate(source_path):
    source_path = source_path.resolve()
    if not source_path.is_file():
        raise FileNotFoundError(f"SQLite source database does not exist: {source_path}")

    source = sqlite3.connect(
        f"{source_path.as_uri()}?mode=ro",
        uri=True,
    )
    source.row_factory = sqlite3.Row
    try:
        available_tables = {
            row["name"] for row in source.execute(
                "SELECT name FROM sqlite_schema WHERE type='table'"
            )
        }
        missing = {"students", "users"} - available_tables
        if missing:
            raise ValueError(
                "Source database is missing required tables: "
                + ", ".join(sorted(missing))
            )
        if "legacy_payments" in available_tables and "legacy_students" not in available_tables:
            raise ValueError("Source database has legacy_payments but no legacy_students table.")

        integrity = source.execute("PRAGMA integrity_check").fetchone()[0]
        if integrity != "ok":
            raise ValueError(f"SQLite integrity check failed: {integrity}")
        foreign_key_violations = source.execute("PRAGMA foreign_key_check").fetchall()
        if foreign_key_violations:
            raise ValueError(
                f"SQLite foreign-key check found {len(foreign_key_violations)} violation(s)."
            )

        with db() as con:
            create_schema(con)
            for table in ("users", "case_number_state") + REQUIRED_EMPTY_TABLES:
                count = con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                if count:
                    raise RuntimeError(
                        f"Neon table {table} is not empty. Use a fresh Neon branch "
                        "before importing SQLite data."
                    )

            counts = {table: 0 for table in TABLES}
            users = source.execute("SELECT * FROM users").fetchall()
            counts["users"] = insert_rows(
                con,
                "users",
                ("id", "username", "display_name", "role", "password_hash"),
                [
                    tuple(source_value(row, key) for key in
                          ("id", "username", "display_name", "role", "password_hash"))
                    for row in users
                ],
            )

            if "cases" in available_tables:
                students = source.execute("SELECT * FROM students ORDER BY id").fetchall()
                counts["students"] = insert_rows(
                    con,
                    "students",
                    ("id", "name", "roll_number", "reg_number", "identity_key", "created_at"),
                    [
                        (
                            source_value(row, "id"),
                            source_value(row, "name", ""),
                            source_value(row, "roll_number", ""),
                            source_value(row, "reg_number", ""),
                            source_value(
                                row,
                                "identity_key",
                                identity_key(
                                    source_value(row, "name", ""),
                                    source_value(row, "roll_number", ""),
                                    source_value(row, "reg_number", ""),
                                ),
                            ),
                            source_value(row, "created_at", ""),
                        )
                        for row in students
                    ],
                )
                cases = source.execute("SELECT * FROM cases ORDER BY case_id").fetchall()
                case_columns = ("case_id", "student_id", "case_number") + CASE_FIELDS + (
                    "created_at",
                )
                counts["cases"] = insert_rows(
                    con,
                    "cases",
                    case_columns,
                    [
                        tuple(
                            migrated_case_value(row, key)
                            for key in case_columns
                        )
                        for row in cases
                    ],
                )
                payment_rows = source.execute("SELECT * FROM payments ORDER BY id").fetchall() \
                    if "payments" in available_tables else []
                counts["payments"] = insert_rows(
                    con,
                    "payments",
                    (
                        "id", "case_id", "name", "amount", "payment_date",
                        "payment_time", "purpose", "through_whom",
                        "payment_given_by", "created_at",
                    ),
                    [
                        (
                            source_value(row, "id"),
                            source_value(row, "case_id"),
                            source_value(row, "name", ""),
                            source_value(row, "amount", 0),
                            source_value(row, "payment_date", ""),
                            source_value(row, "payment_time", ""),
                            source_value(row, "purpose", "NAME"),
                            source_value(row, "through_whom", ""),
                            source_value(row, "payment_given_by", ""),
                            source_value(row, "created_at", ""),
                        )
                        for row in payment_rows
                    ],
                )
            else:
                legacy_students = source.execute("SELECT * FROM students ORDER BY id").fetchall()
                student_rows = []
                case_rows = []
                for row in legacy_students:
                    profile_id = source_value(row, "id")
                    name = source_value(row, "name", "")
                    roll_number = source_value(row, "roll_number", "")
                    reg_number = source_value(row, "reg_number", "")
                    student_rows.append(
                        (
                            profile_id, name, roll_number, reg_number,
                            identity_key(name, roll_number, reg_number),
                            source_value(row, "created_at", ""),
                        )
                    )
                    case_rows.append(
                        (
                            profile_id, profile_id, profile_id,
                            *(
                                str(source_value(row, key))
                                if key in ("fee", "other_expense")
                                and source_value(row, key) is not None
                                else source_value(
                                    row,
                                    key,
                                    "0" if key in ("fee", "other_expense") else (
                                        "Pending" if key == "status" else ""
                                    ),
                                )
                                for key in CASE_FIELDS
                            ),
                            source_value(row, "created_at", ""),
                        )
                    )
                counts["students"] = insert_rows(
                    con,
                    "students",
                    ("id", "name", "roll_number", "reg_number", "identity_key", "created_at"),
                    student_rows,
                )
                counts["cases"] = insert_rows(
                    con,
                    "cases",
                    ("case_id", "student_id", "case_number") + CASE_FIELDS + ("created_at",),
                    case_rows,
                )
                legacy_payments = (
                    source.execute("SELECT * FROM payments ORDER BY id").fetchall()
                    if "payments" in available_tables else []
                )
                counts["payments"] = insert_rows(
                    con,
                    "payments",
                    (
                        "id", "case_id", "name", "amount", "payment_date",
                        "payment_time", "purpose", "through_whom",
                        "payment_given_by", "created_at",
                    ),
                    [
                        (
                            source_value(row, "id"),
                            source_value(row, "case_id", source_value(row, "student_id")),
                            source_value(row, "name", ""),
                            source_value(row, "amount", 0),
                            source_value(row, "payment_date", ""),
                            source_value(row, "payment_time", ""),
                            source_value(row, "purpose", "NAME"),
                            source_value(row, "through_whom", ""),
                            source_value(row, "payment_given_by", ""),
                            source_value(row, "created_at", ""),
                        )
                        for row in legacy_payments
                    ],
                )

            if "legacy_students" in available_tables:
                legacy_students = source.execute(
                    "SELECT * FROM legacy_students ORDER BY id"
                ).fetchall()
                counts["legacy_students"] = insert_rows(
                    con,
                    "legacy_students",
                    (
                        "id", "name", "program", "roll_number", "reg_number",
                        "department", "transcript", "duplicate_transcript", "degree",
                        "duplicate_degree", "verification", "noc", "name_correction",
                        "other_issue", "fee", "other_expense", "total_expense",
                        "total_amount_received", "savings", "entry_date", "refrence",
                        "through_whom", "case_submitted_date", "status", "created_at",
                    ),
                    [
                        tuple(source_value(row, key) for key in (
                            "id", "name", "program", "roll_number", "reg_number",
                            "department", "transcript", "duplicate_transcript", "degree",
                            "duplicate_degree", "verification", "noc", "name_correction",
                            "other_issue", "fee", "other_expense", "total_expense",
                            "total_amount_received", "savings", "entry_date", "refrence",
                            "through_whom", "case_submitted_date", "status", "created_at",
                        ))
                        for row in legacy_students
                    ],
                )
                legacy_payments = (
                    source.execute("SELECT * FROM legacy_payments ORDER BY id").fetchall()
                    if "legacy_payments" in available_tables else []
                )
                counts["legacy_payments"] = insert_rows(
                    con,
                    "legacy_payments",
                    (
                        "id", "student_id", "name", "amount", "payment_date",
                        "payment_time", "purpose", "created_at",
                    ),
                    [
                        tuple(source_value(row, key) for key in (
                            "id", "student_id", "name", "amount", "payment_date",
                            "payment_time", "purpose", "created_at",
                        ))
                        for row in legacy_payments
                    ],
                )

            for table, columns, order_by in (
                (
                    "bulk_payment_receipts",
                    (
                        "id", "sender_name", "amount_received", "payment_date",
                        "payment_time", "payment_method", "reference_number", "notes",
                        "created_at",
                    ),
                    "id",
                ),
                (
                    "bulk_payment_allocations",
                    (
                        "id", "receipt_id", "case_id", "amount", "purpose",
                        "department", "allocation_purpose", "created_at",
                    ),
                    "id",
                ),
                ("activity_logs", ("id", "username", "action", "details", "created_at"), "id"),
            ):
                if table not in available_tables:
                    continue
                rows = source.execute(f"SELECT * FROM {table} ORDER BY {order_by}").fetchall()
                defaults = {
                    "bulk_payment_receipts": {"payment_time": "", "payment_method": "",
                                              "reference_number": "", "notes": ""},
                    "bulk_payment_allocations": {"purpose": "", "department": "",
                                                 "allocation_purpose": ""},
                    "activity_logs": {},
                }[table]
                counts[table] = insert_rows(
                    con,
                    table,
                    columns,
                    [
                        tuple(source_value(row, key, defaults.get(key)) for key in columns)
                        for row in rows
                    ],
                )

            if "case_number_state" in available_tables:
                state = source.execute(
                    "SELECT id,next_number,initialized FROM case_number_state WHERE id=1"
                ).fetchone()
            else:
                state = None
            if state:
                con.execute(
                    """INSERT INTO case_number_state(id,next_number,initialized)
                       VALUES(%s,%s,%s)
                       ON CONFLICT(id) DO UPDATE SET
                           next_number=EXCLUDED.next_number,
                           initialized=EXCLUDED.initialized""",
                    (state["id"], state["next_number"], state["initialized"]),
                )
                counts["case_number_state"] = 1
            else:
                max_number = con.execute(
                    "SELECT COALESCE(MAX(case_number),0) FROM cases"
                ).fetchone()[0]
                con.execute(
                    """INSERT INTO case_number_state(id,next_number,initialized)
                       VALUES(1,%s,1)
                       ON CONFLICT(id) DO UPDATE SET
                           next_number=EXCLUDED.next_number,
                           initialized=EXCLUDED.initialized""",
                    (max_number + 1,),
                )
                counts["case_number_state"] = 1

            for table in TABLES:
                actual = con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                if actual != counts[table]:
                    raise RuntimeError(
                        f"Post-migration row count mismatch for {table}: "
                        f"expected {counts[table]}, found {actual}."
                    )

            for table, column in SERIAL_KEYS.items():
                con.execute(
                    f"""SELECT setval(
                            pg_get_serial_sequence('{table}', '{column}'),
                            COALESCE(MAX({column}), 1),
                            COUNT(*) > 0
                        ) FROM {table}"""
                )
    finally:
        source.close()

    print("SQLite migration completed. Rows copied:")
    for table in TABLES:
        print(f"  {table}: {counts[table]}")


def main():
    parser = argparse.ArgumentParser(
        description="Copy a SQLite application database into the configured Neon database."
    )
    parser.add_argument("sqlite_file", type=Path, help="Path to the source .db file")
    args = parser.parse_args()

    load_dotenv(ROOT / ".env")
    if not os.getenv("DATABASE_URL"):
        raise SystemExit("Set DATABASE_URL in .env before migrating data.")
    migrate(args.sqlite_file)


if __name__ == "__main__":
    main()
