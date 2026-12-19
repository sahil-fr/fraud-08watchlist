"""Run once from Termux: DATABASE_URL=... python migrate.py /path/anti_scam.db
Imports into an EMPTY PostgreSQL database in one transaction. Back up first.
"""
import sys, sqlite3, os
from pg_store import translate
import psycopg2
src = sqlite3.connect("file:" + os.path.abspath(sys.argv[1]) + "?mode=ro", uri=True)
if src.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
    raise SystemExit("SQLite integrity check failed")
tables = ["banned_logs", "reports", "groups", "users", "resolved_appeals",
          "banned_reporters", "report_notification_settings", "user_badges"]
conn = psycopg2.connect(os.environ["DATABASE_URL"])
try:
    with conn:
        with conn.cursor() as cur:
            for table in tables:
                schema = src.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()
                if not schema: raise RuntimeError("Missing source table: " + table)
                cur.execute(translate(schema[0]).replace("CREATE TABLE ", "CREATE TABLE IF NOT EXISTS ", 1) if "IF NOT EXISTS" not in schema[0] else translate(schema[0]))
                cur.execute('SELECT COUNT(*) FROM "' + table + '"')
                if cur.fetchone()[0]: raise RuntimeError("Destination not empty: " + table)
                rows = src.execute('SELECT * FROM "' + table + '"')
                cols = [d[0] for d in rows.description]
                data = rows.fetchall()
                if data:
                    cur.executemany('INSERT INTO "' + table + '" (' + ",".join('"'+x+'"' for x in cols) + ') VALUES (' + ",".join(["%s"]*len(cols)) + ')', data)
                print(table, len(data))
            cur.execute("SELECT setval(pg_get_serial_sequence('reports','report_id'), COALESCE(MAX(report_id),1), COUNT(*) > 0) FROM reports")
    print("Migration committed successfully.")
finally:
    conn.close()
    src.close()
