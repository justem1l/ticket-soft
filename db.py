from datetime import datetime
import re
import sqlite3

DB_PATH = "tickets.db"
CATEGORIES = ["General", "Network", "Printers", "POS", "Phones", "Workstation", "Access / Accounts"]
PRIORITIES = ["urgent", "normal", "low"]
STATUSES = ["open", "in_progress", "closed"]


def now_str():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def get_conn():
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_db():
    with get_conn() as conn:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS tickets (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                sender TEXT NOT NULL,
                subject TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'open',
                priority TEXT NOT NULL DEFAULT 'normal',
                category TEXT NOT NULL DEFAULT 'General',
                location TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                closed_at TEXT
            );

            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ticket_id INTEGER NOT NULL,
                message_id TEXT UNIQUE,
                sender TEXT NOT NULL,
                body TEXT NOT NULL,
                direction TEXT NOT NULL,
                created_at TEXT NOT NULL,
                FOREIGN KEY (ticket_id) REFERENCES tickets(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS attachments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ticket_id INTEGER NOT NULL,
                message_row_id INTEGER NOT NULL,
                filename TEXT NOT NULL,
                stored_name TEXT NOT NULL,
                content_type TEXT NOT NULL,
                FOREIGN KEY (ticket_id) REFERENCES tickets(id) ON DELETE CASCADE,
                FOREIGN KEY (message_row_id) REFERENCES messages(id) ON DELETE CASCADE
            );

            CREATE INDEX IF NOT EXISTS idx_messages_ticket ON messages(ticket_id);
            CREATE INDEX IF NOT EXISTS idx_messages_msgid ON messages(message_id);
        """)


def message_exists(message_id):
    if not message_id:
        return False
    with get_conn() as conn:
        row = conn.execute("SELECT 1 FROM messages WHERE message_id = ?", (message_id,)).fetchone()
        return row is not None


def find_ticket_for_reply(subject, in_reply_to="", references=""):
    match = re.search(r"\[Ticket\s*#(\d+)\]", subject or "", re.IGNORECASE)
    if match:
        ticket_id = int(match.group(1))
        with get_conn() as conn:
            row = conn.execute("SELECT id FROM tickets WHERE id = ?", (ticket_id,)).fetchone()
            if row:
                return row["id"]

    ref_ids = []
    if in_reply_to:
        ref_ids.append(in_reply_to.strip())
    if references:
        ref_ids.extend(references.split())

    if ref_ids:
        placeholders = ",".join("?" for _ in ref_ids)
        with get_conn() as conn:
            row = conn.execute(
                f"SELECT ticket_id FROM messages WHERE message_id IN ({placeholders}) LIMIT 1",
                ref_ids,
            ).fetchone()
            if row:
                return row["ticket_id"]

    return None


def create_ticket(sender, subject, body, message_id=None, priority="normal", category="General", location=""):
    ts = now_str()
    with get_conn() as conn:
        if message_id:
            exists = conn.execute("SELECT 1 FROM messages WHERE message_id = ?", (message_id,)).fetchone()
            if exists:
                return None, None, None

        cur = conn.execute(
            """
            INSERT INTO tickets (sender, subject, status, priority, category, location, created_at, updated_at)
            VALUES (?, ?, 'open', ?, ?, ?, ?, ?)
            """,
            (sender, subject, priority, category, location, ts, ts),
        )
        ticket_id = cur.lastrowid

        msg_cur = conn.execute(
            """
            INSERT INTO messages (ticket_id, message_id, sender, body, direction, created_at)
            VALUES (?, ?, ?, ?, 'in', ?)
            """,
            (ticket_id, message_id, sender, body, ts),
        )
        queue_pos = conn.execute(
            "SELECT COUNT(*) FROM tickets WHERE status != 'closed'"
        ).fetchone()[0]
        return ticket_id, queue_pos, msg_cur.lastrowid


def add_message(ticket_id, sender, body, direction, message_id=None, reopen_if_closed=False):
    ts = now_str()
    with get_conn() as conn:
        if message_id:
            exists = conn.execute("SELECT 1 FROM messages WHERE message_id = ?", (message_id,)).fetchone()
            if exists:
                return None

        cur = conn.execute(
            """
            INSERT INTO messages (ticket_id, message_id, sender, body, direction, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (ticket_id, message_id, sender, body, direction, ts),
        )

        if reopen_if_closed:
            conn.execute(
                """
                UPDATE tickets
                SET status = CASE WHEN status = 'closed' THEN 'open' ELSE status END,
                    closed_at = CASE WHEN status = 'closed' THEN NULL ELSE closed_at END,
                    updated_at = ?
                WHERE id = ?
                """,
                (ts, ticket_id),
            )
        else:
            conn.execute("UPDATE tickets SET updated_at = ? WHERE id = ?", (ts, ticket_id))

        return cur.lastrowid


def add_attachment(ticket_id, message_row_id, filename, stored_name, content_type):
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO attachments (ticket_id, message_row_id, filename, stored_name, content_type)
            VALUES (?, ?, ?, ?, ?)
            """,
            (ticket_id, message_row_id, filename, stored_name, content_type),
        )


def get_tickets(search="", priority="", category=""):
    clauses = []
    params = []

    if priority in PRIORITIES:
        clauses.append("t.priority = ?")
        params.append(priority)
    if category and category in CATEGORIES:
        clauses.append("t.category = ?")
        params.append(category)
    if search:
        like = f"%{search}%"
        clauses.append(
            "(CAST(t.id AS TEXT) LIKE ? OR t.sender LIKE ? OR t.subject LIKE ? OR t.location LIKE ? "
            "OR EXISTS (SELECT 1 FROM messages m WHERE m.ticket_id = t.id AND m.body LIKE ?))"
        )
        params.extend([like, like, like, like, like])

    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    query = f"""
        SELECT t.*,
               (SELECT body FROM messages m WHERE m.ticket_id = t.id ORDER BY m.id ASC LIMIT 1) AS preview,
               (SELECT COUNT(*) FROM messages m WHERE m.ticket_id = t.id) AS msg_count,
               (SELECT COUNT(*) FROM attachments a WHERE a.ticket_id = t.id) AS att_count
        FROM tickets t
        {where}
        ORDER BY
            CASE t.priority WHEN 'urgent' THEN 0 WHEN 'normal' THEN 1 ELSE 2 END,
            t.updated_at DESC
    """
    with get_conn() as conn:
        return conn.execute(query, params).fetchall()


def get_ticket_detail(ticket_id):
    with get_conn() as conn:
        ticket = conn.execute("SELECT * FROM tickets WHERE id = ?", (ticket_id,)).fetchone()
        if not ticket:
            return None, [], {}

        messages = conn.execute(
            "SELECT * FROM messages WHERE ticket_id = ? ORDER BY id ASC", (ticket_id,)
        ).fetchall()

        attachments = conn.execute(
            "SELECT * FROM attachments WHERE ticket_id = ? ORDER BY id ASC", (ticket_id,)
        ).fetchall()

    att_by_msg = {}
    for att in attachments:
        att_by_msg.setdefault(att["message_row_id"], []).append(att)

    return ticket, messages, att_by_msg


def get_latest_email_message_id(ticket_id):
    with get_conn() as conn:
        row = conn.execute(
            """
            SELECT message_id FROM messages
            WHERE ticket_id = ? AND message_id IS NOT NULL AND direction != 'note'
            ORDER BY id DESC LIMIT 1
            """,
            (ticket_id,),
        ).fetchone()
        return row["message_id"] if row else None


def update_ticket(ticket_id, status=None, priority=None, category=None, location=None):
    with get_conn() as conn:
        current = conn.execute("SELECT * FROM tickets WHERE id = ?", (ticket_id,)).fetchone()
        if not current:
            return None, None

        new_status = status if status in STATUSES else current["status"]
        new_priority = priority if priority in PRIORITIES else current["priority"]
        new_category = category if category in CATEGORIES else current["category"]
        new_location = location.strip() if location is not None else current["location"]

        ts = now_str()
        closed_at = current["closed_at"]
        if new_status == "closed" and current["status"] != "closed":
            closed_at = ts
        elif new_status != "closed":
            closed_at = None

        conn.execute(
            """
            UPDATE tickets
            SET status = ?, priority = ?, category = ?, location = ?, updated_at = ?, closed_at = ?
            WHERE id = ?
            """,
            (new_status, new_priority, new_category, new_location, ts, closed_at, ticket_id),
        )
        updated = conn.execute("SELECT * FROM tickets WHERE id = ?", (ticket_id,)).fetchone()
        return current["status"], updated


def get_stats():
    with get_conn() as conn:
        counts = {"open": 0, "in_progress": 0, "closed": 0}
        for row in conn.execute("SELECT status, COUNT(*) AS cnt FROM tickets GROUP BY status"):
            counts[row["status"]] = row["cnt"]

        closed_rows = conn.execute(
            "SELECT created_at, closed_at FROM tickets WHERE status = 'closed' AND closed_at IS NOT NULL"
        ).fetchall()

    durations = []
    for row in closed_rows:
        try:
            start = datetime.strptime(row["created_at"], "%Y-%m-%d %H:%M:%S")
            end = datetime.strptime(row["closed_at"], "%Y-%m-%d %H:%M:%S")
            durations.append(max(0.0, (end - start).total_seconds() / 3600))
        except ValueError:
            pass

    avg_hours = round(sum(durations) / len(durations), 1) if durations else None
    return {
        "open": counts["open"],
        "in_progress": counts["in_progress"],
        "closed": counts["closed"],
        "avg_hours": avg_hours,
    }


def get_attachment(att_id):
    with get_conn() as conn:
        return conn.execute("SELECT * FROM attachments WHERE id = ?", (att_id,)).fetchone()


def get_export_rows():
    with get_conn() as conn:
        return conn.execute(
            """
            SELECT id, created_at, closed_at, status, priority, category, location, sender, subject
            FROM tickets
            ORDER BY id DESC
            """
        ).fetchall()