import sqlite3
from datetime import datetime

DB_PATH = "tickets.db"


def get_conn():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with get_conn() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS tickets (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                message_id TEXT UNIQUE,
                sender TEXT NOT NULL,
                subject TEXT NOT NULL,
                body TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'open',
                created_at TEXT NOT NULL
            )
        """)


def create_ticket(message_id, sender, subject, body):
    with get_conn() as conn:
        cur = conn.execute(
            """
            INSERT OR IGNORE INTO tickets (message_id, sender, subject, body, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (message_id, sender, subject, body, datetime.now().strftime("%Y-%m-%d %H:%M")),
        )
        if cur.rowcount == 0:
            return None, None

        ticket_id = cur.lastrowid
        queue_pos = conn.execute(
            "SELECT COUNT(*) FROM tickets WHERE status != 'closed'"
        ).fetchone()[0]
        return ticket_id, queue_pos