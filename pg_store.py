import os
import re
import psycopg2
from datetime import datetime

def translate(sql):
    sql = sql.replace("INTEGER PRIMARY KEY AUTOINCREMENT", "BIGSERIAL PRIMARY KEY")
    sql = re.sub(r"\bINTEGER\b", "BIGINT", sql, flags=re.I)
    sql = re.sub(r"\bDATETIME\b", "TIMESTAMP", sql, flags=re.I)
    sql = sql.replace("ADD COLUMN deal_value", "ADD COLUMN IF NOT EXISTS deal_value")
    sql = sql.replace("target_id GLOB '[0-9]*'", "target_id ~ '^[0-9]'")
    if "INSERT OR IGNORE INTO" in sql:
        sql = sql.replace("INSERT OR IGNORE INTO", "INSERT INTO") + " ON CONFLICT DO NOTHING"
    if "INSERT OR REPLACE INTO" in sql:
        sql = sql.replace("INSERT OR REPLACE INTO", "INSERT INTO")
        table = re.search(r"INSERT INTO (\w+)", sql).group(1)
        keys = {"banned_logs": ["group_id", "user_id"], "resolved_appeals": ["user_id"], "user_badges": ["user_id"]}[table]
        cols = re.search(r"INSERT INTO \w+\s*\(([^)]+)\)", sql).group(1).split(",")
        cols = [x.strip() for x in cols]
        sql += " ON CONFLICT (" + ",".join(keys) + ") DO UPDATE SET " + ",".join(x+"=EXCLUDED."+x for x in cols if x not in keys)
    return sql.replace("?", "%s")

def norm(row):
    if row is None: return None
    return tuple(v.strftime("%Y-%m-%d %H:%M:%S") if isinstance(v, datetime) else v for v in row)

class Cursor:
    def __init__(self, conn):
        self.raw = conn.cursor()
        self.lastrowid = None
    def execute(self, sql, params=()):
        sql = translate(sql)
        report_insert = bool(re.match(r"\s*INSERT INTO reports\s*\(", sql, re.I))
        if report_insert: sql += " RETURNING report_id"
        self.raw.execute(sql, params)
        if report_insert: self.lastrowid = self.raw.fetchone()[0]
        return self
    def fetchone(self): return norm(self.raw.fetchone())
    def fetchall(self): return [norm(r) for r in self.raw.fetchall()]
    @property
    def rowcount(self): return self.raw.rowcount

class Connection:
    def __init__(self):
        self.raw = psycopg2.connect(os.environ["DATABASE_URL"], connect_timeout=15)
    def cursor(self): return Cursor(self.raw)
    def execute(self, sql, params=()): return self.cursor().execute(sql, params)
    def commit(self): self.raw.commit()
    def close(self): self.raw.close()
    def __enter__(self): return self
    def __exit__(self, typ, val, tb):
        try:
            if typ: self.raw.rollback()
            else: self.raw.commit()
        finally: self.raw.close()

def get_db(): return Connection()
