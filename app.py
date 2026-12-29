import csv
from functools import wraps
import hmac
import io
import logging
from logging.handlers import RotatingFileHandler
import os

from dotenv import load_dotenv
from flask import (
    Flask,
    Response,
    abort,
    flash,
    redirect,
    render_template,
    request,
    send_from_directory,
    session,
    url_for,
)
from waitress import serve

from db import (
    CATEGORIES,
    PRIORITIES,
    STATUSES,
    add_message,
    create_ticket,
    get_attachment,
    get_export_rows,
    get_latest_email_message_id,
    get_stats,
    get_ticket_detail,
    get_tickets,
    init_db,
    update_ticket,
)
from mailer import EMAIL_USER, send_email

load_dotenv()

UPLOAD_DIR = os.path.abspath("uploads")
LOG_DIR = "logs"
os.makedirs(UPLOAD_DIR, exist_ok=True)
os.makedirs(LOG_DIR, exist_ok=True)

logger = logging.getLogger("ticket_app")
logger.setLevel(logging.INFO)
fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")
file_handler = RotatingFileHandler(os.path.join(LOG_DIR, "app.log"), maxBytes=5_000_000, backupCount=3, encoding="utf-8")
file_handler.setFormatter(fmt)
console_handler = logging.StreamHandler()
console_handler.setFormatter(fmt)
logger.addHandler(file_handler)
logger.addHandler(console_handler)

app = Flask(__name__)
app.secret_key = os.getenv("SECRET_KEY", "dev-change-me")

ADMIN_USER = os.getenv("ADMIN_USER", "admin")
ADMIN_PASS = os.getenv("ADMIN_PASS", "admin")


def login_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not session.get("logged_in"):
            return redirect(url_for("login", next=request.full_path))
        return fn(*args, **kwargs)
    return wrapper


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        user = request.form.get("username", "")
        pwd = request.form.get("password", "")
        if hmac.compare_digest(user, ADMIN_USER) and hmac.compare_digest(pwd, ADMIN_PASS):
            session["logged_in"] = True
            session["username"] = user
            return redirect(request.args.get("next") or url_for("board"))
        flash("Invalid username or password.", "error")
    return render_template("login.html")


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.route("/")
@login_required
def board():
    search = request.args.get("q", "").strip()
    priority = request.args.get("priority", "").strip()
    category = request.args.get("category", "").strip()

    tickets = get_tickets(search=search, priority=priority, category=category)
    columns = {
        "open": [t for t in tickets if t["status"] == "open"],
        "in_progress": [t for t in tickets if t["status"] == "in_progress"],
        "closed": [t for t in tickets if t["status"] == "closed"],
    }

    return render_template(
        "board.html",
        columns=columns,
        stats=get_stats(),
        search=search,
        priority=priority,
        category=category,
        priorities=PRIORITIES,
        categories=CATEGORIES,
    )


@app.route("/tickets/new", methods=["POST"])
@login_required
def new_ticket():
    sender = request.form.get("sender", "").strip() or "Walk-in / Phone"
    subject = request.form.get("subject", "").strip()
    body = request.form.get("body", "").strip() or "(No details provided)"
    priority = request.form.get("priority", "normal")
    category = request.form.get("category", "General")
    location = request.form.get("location", "").strip()

    if not subject:
        flash("Subject is required.", "error")
        return redirect(url_for("board"))

    ticket_id, _, _ = create_ticket(
        sender=sender,
        subject=subject,
        body=body,
        priority=priority if priority in PRIORITIES else "normal",
        category=category if category in CATEGORIES else "General",
        location=location,
    )
    flash(f"Created Ticket #{ticket_id}.", "success")
    return redirect(url_for("ticket_detail", ticket_id=ticket_id))


@app.route("/ticket/<int:ticket_id>")
@login_required
def ticket_detail(ticket_id):
    ticket, messages, att_by_msg = get_ticket_detail(ticket_id)
    if not ticket:
        abort(404)
    return render_template(
        "ticket.html",
        ticket=ticket,
        messages=messages,
        att_by_msg=att_by_msg,
        statuses=STATUSES,
        priorities=PRIORITIES,
        categories=CATEGORIES,
    )


@app.route("/ticket/<int:ticket_id>/update", methods=["POST"])
@login_required
def ticket_update(ticket_id):
    status = request.form.get("status")
    priority = request.form.get("priority")
    category = request.form.get("category")
    location = request.form.get("location")
    notify_closed = request.form.get("notify_closed") == "1"

    old_status, ticket = update_ticket(ticket_id, status, priority, category, location)
    if not ticket:
        abort(404)

    if notify_closed and ticket["status"] == "closed" and old_status != "closed" and "@" in ticket["sender"]:
        close_body = (
            f"Your IT support ticket #{ticket['id']} ({ticket['subject']}) has been marked as resolved and closed.\n\n"
            f"If the issue comes back, simply reply to this email to reopen the ticket."
        )
        try:
            in_reply_to = get_latest_email_message_id(ticket_id)
            sent_id = send_email(
                to_addr=ticket["sender"],
                subject=ticket["subject"],
                body=close_body,
                ticket_id=ticket_id,
                in_reply_to=in_reply_to,
                is_auto=True,
            )
            add_message(ticket_id, EMAIL_USER, close_body, direction="out", message_id=sent_id)
            flash(f"Ticket #{ticket_id} closed and notification email sent.", "success")
        except Exception as exc:
            logger.exception("Failed sending closed email for #%s", ticket_id)
            flash(f"Ticket closed, but email failed: {exc}", "error")
    else:
        flash(f"Ticket #{ticket_id} updated.", "success")

    return redirect(request.form.get("next") or url_for("ticket_detail", ticket_id=ticket_id))


@app.route("/ticket/<int:ticket_id>/reply", methods=["POST"])
@login_required
def ticket_reply(ticket_id):
    ticket, _, _ = get_ticket_detail(ticket_id)
    if not ticket:
        abort(404)

    body = request.form.get("body", "").strip()
    mode = request.form.get("mode", "note")
    if not body:
        flash("Message cannot be empty.", "error")
        return redirect(url_for("ticket_detail", ticket_id=ticket_id))

    if mode == "email":
        if "@" not in ticket["sender"]:
            flash("This ticket does not have a valid sender email address.", "error")
            return redirect(url_for("ticket_detail", ticket_id=ticket_id))
        try:
            in_reply_to = get_latest_email_message_id(ticket_id)
            sent_id = send_email(
                to_addr=ticket["sender"],
                subject=ticket["subject"],
                body=body,
                ticket_id=ticket_id,
                in_reply_to=in_reply_to,
            )
            add_message(ticket_id, EMAIL_USER, body, direction="out", message_id=sent_id)
            flash("Email reply sent.", "success")
        except Exception as exc:
            logger.exception("Reply failed for Ticket #%s", ticket_id)
            flash(f"Failed to send email: {exc}", "error")
    else:
        add_message(ticket_id, session.get("username", "IT"), body, direction="note")
        flash("Internal note added.", "success")

    return redirect(url_for("ticket_detail", ticket_id=ticket_id))


@app.route("/attachments/<int:att_id>")
@login_required
def download_attachment(att_id):
    att = get_attachment(att_id)
    if not att:
        abort(404)
    as_attachment = not att["content_type"].startswith("image/")
    return send_from_directory(
        UPLOAD_DIR,
        att["stored_name"],
        as_attachment=as_attachment,
        download_name=att["filename"],
    )


@app.route("/export.csv")
@login_required
def export_csv():
    output = io.StringIO()
    output.write("\ufeff")
    writer = csv.writer(output)
    writer.writerow(["ID", "Created", "Closed", "Status", "Priority", "Category", "Location", "Sender", "Subject"])
    for r in get_export_rows():
        writer.writerow([
            r["id"], r["created_at"], r["closed_at"] or "", r["status"],
            r["priority"], r["category"], r["location"], r["sender"], r["subject"],
        ])

    return Response(
        output.getvalue(),
        mimetype="text/csv; charset=utf-8",
        headers={"Content-Disposition": "attachment; filename=hotel_tickets.csv"},
    )


if __name__ == "__main__":
    init_db()
    port = int(os.getenv("PORT", "5000"))
    logger.info("Dashboard running on http://0.0.0.0:%s", port)
    serve(app, host="0.0.0.0", port=port, threads=8)