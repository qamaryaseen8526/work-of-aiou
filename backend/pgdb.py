import os
import re
from contextlib import contextmanager

import psycopg


_INSERT_PRIMARY_KEYS = {
    "students": "id",
    "cases": "case_id",
    "payments": "id",
    "bulk_payment_receipts": "id",
    "bulk_payment_allocations": "id",
    "users": "id",
    "activity_logs": "id",
}


class Row(dict):
    def __getitem__(self, key):
        if isinstance(key, int):
            return tuple(self.values())[key]
        return super().__getitem__(key)


def _row_factory(cursor):
    if cursor.description is None:
        return lambda values: values
    columns = [column.name for column in cursor.description]
    return lambda values: Row(zip(columns, values))


class Cursor:
    def __init__(self, cursor, returned_row=None):
        self._cursor = cursor
        self._returned_row = returned_row
        self.lastrowid = returned_row[0] if returned_row is not None else None

    def fetchone(self):
        if self._returned_row is not None:
            row = self._returned_row
            self._returned_row = None
            return row
        return self._cursor.fetchone()

    def fetchall(self):
        rows = self._cursor.fetchall()
        if self._returned_row is not None:
            rows.insert(0, self._returned_row)
            self._returned_row = None
        return rows

    def fetchmany(self, size=None):
        rows = self._cursor.fetchmany() if size is None else self._cursor.fetchmany(size)
        if self._returned_row is not None:
            rows.insert(0, self._returned_row)
            self._returned_row = None
            return rows[:size] if size is not None else rows
        return rows

    def __iter__(self):
        return self

    def __next__(self):
        row = self.fetchone()
        if row is None:
            raise StopIteration
        return row

    def __getattr__(self, name):
        return getattr(self._cursor, name)


class Connection:
    def __init__(self, connection):
        self._connection = connection

    @staticmethod
    def _translate(sql):
        if re.fullmatch(r"\s*BEGIN\s+IMMEDIATE\s*;?\s*", sql, re.IGNORECASE):
            return "SELECT 1"

        sql = re.sub(
            r"([A-Za-z_][\w.]*)\s*=\s*(\?)\s+COLLATE\s+NOCASE",
            r"LOWER(\1)=LOWER(\2)",
            sql,
            flags=re.IGNORECASE,
        )
        sql = re.sub(
            r"([A-Za-z_][\w.]*)\s+COLLATE\s+NOCASE",
            r"LOWER(\1)",
            sql,
            flags=re.IGNORECASE,
        )
        sql = re.sub(r"\bLIKE\b", "ILIKE", sql, flags=re.IGNORECASE)
        sql = re.sub(r"\bGROUP_CONCAT\s*\(", "STRING_AGG(", sql, flags=re.IGNORECASE)
        sql = re.sub(
            r"\bMAX\s*\(\s*0\s*,",
            "GREATEST(0,",
            sql,
            flags=re.IGNORECASE,
        )

        insert = re.match(
            r"(\s*)INSERT\s+(OR\s+IGNORE\s+)?INTO\s+([A-Za-z_][\w.]*)",
            sql,
            flags=re.IGNORECASE,
        )
        if insert:
            ignore = bool(insert.group(2))
            table = insert.group(3).split(".")[-1].lower()
            if ignore:
                sql = re.sub(
                    r"^(\s*)INSERT\s+OR\s+IGNORE\s+INTO",
                    r"\1INSERT INTO",
                    sql,
                    count=1,
                    flags=re.IGNORECASE,
                )
                sql = sql.rstrip().rstrip(";") + " ON CONFLICT DO NOTHING"
            primary_key = _INSERT_PRIMARY_KEYS.get(table)
            if primary_key and not re.search(r"\bRETURNING\b", sql, re.IGNORECASE):
                sql = sql.rstrip().rstrip(";") + f" RETURNING {primary_key}"

        return sql.replace("?", "%s")

    def execute(self, sql, params=()):
        translated = self._translate(sql)
        cursor = self._connection.cursor()
        cursor.execute(translated, params if params else None)
        returned_row = None
        if re.search(r"\bRETURNING\b", translated, re.IGNORECASE):
            returned_row = cursor.fetchone()
        return Cursor(cursor, returned_row)

    def transaction(self, *args, **kwargs):
        return self._connection.transaction(*args, **kwargs)

    def __getattr__(self, name):
        return getattr(self._connection, name)


@contextmanager
def db():
    connection = psycopg.connect(
        os.getenv("DATABASE_URL"),
        row_factory=_row_factory,
        prepare_threshold=None,
        connect_timeout=15,
    )
    try:
        yield Connection(connection)
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def create_schema(con):
    statements = [
        """
        CREATE TABLE IF NOT EXISTS users (
            id SERIAL PRIMARY KEY,
            username TEXT UNIQUE NOT NULL,
            display_name TEXT NOT NULL,
            role TEXT NOT NULL CHECK(role IN ('admin','operator')),
            password_hash TEXT NOT NULL
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS activity_logs (
            id SERIAL PRIMARY KEY,
            username TEXT,
            action TEXT,
            details TEXT,
            created_at TEXT
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS students (
            id SERIAL PRIMARY KEY,
            name TEXT NOT NULL DEFAULT '',
            roll_number TEXT NOT NULL DEFAULT '',
            reg_number TEXT NOT NULL DEFAULT '',
            identity_key TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS cases (
            case_id SERIAL PRIMARY KEY,
            student_id INTEGER NOT NULL REFERENCES students(id) ON DELETE CASCADE,
            program TEXT DEFAULT '',
            department TEXT DEFAULT '',
            transcript TEXT DEFAULT '',
            duplicate_transcript TEXT DEFAULT '',
            degree TEXT DEFAULT '',
            duplicate_degree TEXT DEFAULT '',
            verification TEXT DEFAULT '',
            noc TEXT DEFAULT '',
            name_correction TEXT DEFAULT '',
            other_issue TEXT DEFAULT '',
            fee TEXT,
            other_expense TEXT,
            total_expense DOUBLE PRECISION DEFAULT 0,
            total_amount_received DOUBLE PRECISION DEFAULT 0,
            savings DOUBLE PRECISION DEFAULT 0,
            entry_date TEXT DEFAULT '',
            refrence TEXT DEFAULT '',
            through_whom TEXT DEFAULT '',
            case_submitted_date TEXT DEFAULT '',
            status TEXT DEFAULT 'Pending',
            created_at TEXT NOT NULL,
            case_number INTEGER
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS case_number_state (
            id INTEGER PRIMARY KEY CHECK(id=1),
            next_number INTEGER NOT NULL DEFAULT 1,
            initialized INTEGER NOT NULL DEFAULT 0
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS payments (
            id SERIAL PRIMARY KEY,
            case_id INTEGER NOT NULL REFERENCES cases(case_id) ON DELETE CASCADE,
            name TEXT NOT NULL DEFAULT '',
            amount DOUBLE PRECISION NOT NULL DEFAULT 0,
            payment_date TEXT DEFAULT '',
            payment_time TEXT DEFAULT '',
            purpose TEXT NOT NULL DEFAULT 'NAME',
            through_whom TEXT NOT NULL DEFAULT '',
            payment_given_by TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS bulk_payment_receipts (
            id SERIAL PRIMARY KEY,
            sender_name TEXT NOT NULL,
            amount_received DOUBLE PRECISION NOT NULL CHECK(amount_received > 0),
            payment_date TEXT NOT NULL DEFAULT '',
            payment_time TEXT DEFAULT '',
            payment_method TEXT DEFAULT '',
            reference_number TEXT DEFAULT '',
            notes TEXT DEFAULT '',
            created_at TEXT NOT NULL
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS bulk_payment_allocations (
            id SERIAL PRIMARY KEY,
            receipt_id INTEGER NOT NULL
                REFERENCES bulk_payment_receipts(id) ON DELETE RESTRICT,
            case_id INTEGER NOT NULL REFERENCES cases(case_id) ON DELETE CASCADE,
            amount DOUBLE PRECISION NOT NULL CHECK(amount > 0),
            purpose TEXT NOT NULL DEFAULT '',
            department TEXT NOT NULL DEFAULT '',
            allocation_purpose TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS legacy_students (
            id SERIAL PRIMARY KEY,
            name TEXT NOT NULL,
            program TEXT,
            roll_number TEXT,
            reg_number TEXT,
            department TEXT,
            transcript TEXT,
            duplicate_transcript TEXT,
            degree TEXT,
            duplicate_degree TEXT,
            verification TEXT,
            noc TEXT,
            name_correction TEXT,
            other_issue TEXT,
            fee DOUBLE PRECISION,
            other_expense DOUBLE PRECISION,
            total_expense DOUBLE PRECISION,
            total_amount_received DOUBLE PRECISION,
            savings DOUBLE PRECISION,
            entry_date TEXT,
            refrence TEXT,
            through_whom TEXT,
            case_submitted_date TEXT,
            status TEXT,
            created_at TEXT NOT NULL
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS legacy_payments (
            id SERIAL PRIMARY KEY,
            student_id INTEGER NOT NULL
                REFERENCES legacy_students(id) ON DELETE CASCADE,
            name TEXT NOT NULL,
            amount DOUBLE PRECISION NOT NULL,
            payment_date TEXT,
            payment_time TEXT,
            purpose TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_students_identity_key ON students(identity_key)",
        "CREATE INDEX IF NOT EXISTS idx_cases_student_id ON cases(student_id)",
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_cases_case_number ON cases(case_number)",
        "CREATE INDEX IF NOT EXISTS idx_bulk_allocations_receipt ON bulk_payment_allocations(receipt_id)",
        "CREATE INDEX IF NOT EXISTS idx_bulk_allocations_case ON bulk_payment_allocations(case_id)",
        """
        CREATE OR REPLACE FUNCTION enforce_bulk_allocation_limit()
        RETURNS TRIGGER AS $$
        DECLARE
            allocated_total DOUBLE PRECISION;
            receipt_total DOUBLE PRECISION;
        BEGIN
            IF TG_OP = 'UPDATE' THEN
                SELECT COALESCE(SUM(amount), 0) INTO allocated_total
                FROM bulk_payment_allocations
                WHERE receipt_id = NEW.receipt_id AND id <> OLD.id;
            ELSE
                SELECT COALESCE(SUM(amount), 0) INTO allocated_total
                FROM bulk_payment_allocations
                WHERE receipt_id = NEW.receipt_id;
            END IF;

            SELECT amount_received INTO receipt_total
            FROM bulk_payment_receipts WHERE id = NEW.receipt_id;

            IF COALESCE(allocated_total, 0) + NEW.amount
               > COALESCE(receipt_total, 0) + 0.000001 THEN
                RAISE EXCEPTION 'Allocations exceed the receipt balance';
            END IF;
            RETURN NEW;
        END;
        $$ LANGUAGE plpgsql
        """,
        """
        DROP TRIGGER IF EXISTS bulk_allocations_limit_insert
            ON bulk_payment_allocations
        """,
        """
        DROP TRIGGER IF EXISTS bulk_allocations_limit_update
            ON bulk_payment_allocations
        """,
        """
        CREATE TRIGGER bulk_allocations_limit_insert
        BEFORE INSERT ON bulk_payment_allocations
        FOR EACH ROW EXECUTE FUNCTION enforce_bulk_allocation_limit()
        """,
        """
        CREATE TRIGGER bulk_allocations_limit_update
        BEFORE UPDATE OF receipt_id, amount ON bulk_payment_allocations
        FOR EACH ROW EXECUTE FUNCTION enforce_bulk_allocation_limit()
        """,
        """
        CREATE OR REPLACE FUNCTION enforce_bulk_receipt_amount_limit()
        RETURNS TRIGGER AS $$
        DECLARE
            allocated_total DOUBLE PRECISION;
        BEGIN
            SELECT COALESCE(SUM(amount), 0) INTO allocated_total
            FROM bulk_payment_allocations WHERE receipt_id = OLD.id;

            IF NEW.amount_received + 0.000001 < COALESCE(allocated_total, 0) THEN
                RAISE EXCEPTION 'Receipt amount is below allocated total';
            END IF;
            RETURN NEW;
        END;
        $$ LANGUAGE plpgsql
        """,
        """
        DROP TRIGGER IF EXISTS bulk_receipt_amount_limit ON bulk_payment_receipts
        """,
        """
        CREATE TRIGGER bulk_receipt_amount_limit
        BEFORE UPDATE OF amount_received ON bulk_payment_receipts
        FOR EACH ROW EXECUTE FUNCTION enforce_bulk_receipt_amount_limit()
        """,
    ]
    for statement in statements:
        con.execute(statement)
