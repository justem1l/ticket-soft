import email
from email import policy
from email.utils import parseaddr
import html
import imaplib
import logging
from logging.handlers import RotatingFileHandler
import os
import re
import time
import uuid

from werkzeug.utils import secure_filename

from db import (
    add_attachment,
    add_message,
    create_ticket,
    find_ticket_for_reply,
    init_db,
    message_exists,
)
from mailer import EMAIL_USER, IMAP_HOST, build_xoauth2, get_access_token, send_email

POLL_SECONDS = 30
UPLOAD_DIR = "uploads"
LOG_DIR = "logs"

os.makedirs(UPLOAD_DIR, exist_ok=True)
os.makedirs(LOG_DIR, exist_ok=True)

logger = logging.getLogger("ticket_worker")
logger.setLevel(logging.INFO)
fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")

file_handler = RotatingFileHandler(os.path.join(LOG_DIR, "worker.log"), maxBytes=5_000_000, backupCount=3, encoding="utf-8")
file_handler.setFormatter(fmt)
console_handler = logging.StreamHandler()
console_handler.setFormatter(fmt)
logger.addHandler(file_handler)
logger.addHandler(console_handler)


def is_auto_reply(msg, sender_email):
    addr = sender_email.lower()
    if not addr or addr == EMAIL_USER.lower():
        return True
    if any(x in addr for x in ("mailer-daemon", "postmaster", "noreply", "no-reply")):
        return True
    if msg.get("Auto-Submitted", "no").lower() != "no":
        return True
    if msg.get("Precedence", "").lower() in ("bulk", "auto_reply", "junk"):
        return True
    return False


def strip_html(raw_html):
    text = re.sub(r"(?is)<(script|style).*?>.*?</\1>", "", raw_html)
    text = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</li>", "\n", text)
    text = re.sub(r"<[^>]+>", "", text)
    text = html.unescape(text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def extract_body(msg):
    plain = msg.get_body(preferencelist=("plain",))
    if plain:
        return plain.get_content().strip()
    html_part = msg.get_body(preferencelist=("html",))
    if html_part:
        return strip_html(html_part.get_content())
    return ""


def save_attachments(msg, ticket_id, msg_row_id):
    for part in msg.iter_attachments():
        orig_name = part.get_filename()
        if not orig_name:
            continue
        payload = part.get_payload(decode=True)
        if not payload:
            continue

        safe_name = secure_filename(orig_name) or "attachment"
        stored_name = f"{ticket_id}_{uuid.uuid4().hex[:10]}_{safe_name}"
        with open(os.path.join(UPLOAD_DIR, stored_name), "wb") as f:
            f.write(payload)

        add_attachment(ticket_id, msg_row_id, orig_name, stored_name, part.get_content_type())


def process_email(msg):
    _, sender_email = parseaddr(msg.get("From", ""))
    if is_auto_reply(msg, sender_email):
        return

    subject = (msg.get("Subject") or "(No Subject)").strip()
    msg_id = (msg.get("Message-ID") or f"fallback:{sender_email}:{subject}:{msg.get('Date', '')}").strip()
    if message_exists(msg_id):
        return

    body = extract_body(msg) or "(Empty message)"
    existing_ticket_id = find_ticket_for_reply(
        subject,
        in_reply_to=msg.get("In-Reply-To", ""),
        references=msg.get("References", ""),
    )

    if existing_ticket_id:
        msg_row_id = add_message(
            existing_ticket_id,
            sender_email,
            body,
            direction="in",
            message_id=msg_id,
            reopen_if_closed=True,
        )
        if msg_row_id:
            save_attachments(msg, existing_ticket_id, msg_row_id)
            logger.info("Appended reply from %s to Ticket #%s", sender_email, existing_ticket_id)
        return

    ticket_id, queue_pos, msg_row_id = create_ticket(sender_email, subject, body, message_id=msg_id)
    if not ticket_id:
        return

    save_attachments(msg, ticket_id, msg_row_id)

    reply_text = (
        f"Your ticket is under review.\n"
        f"Your order number is {queue_pos} in the current queue (Ticket #{ticket_id}).\n\n"
        f"Please reply to this email if you need to add more details or screenshots."
    )
    reply_msg_id = send_email(
        to_addr=sender_email,
        subject=subject,
        body=reply_text,
        ticket_id=ticket_id,
        in_reply_to=msg.get("Message-ID"),
        is_auto=True,
        allow_interactive=True,
    )
    add_message(ticket_id, EMAIL_USER, reply_text, direction="out", message_id=reply_msg_id)
    logger.info("Created Ticket #%s (queue %s) from %s", ticket_id, queue_pos, sender_email)


def check_inbox():
    token = get_access_token(allow_interactive=True)
    xoauth2_bytes = build_xoauth2(EMAIL_USER, token).encode("utf-8")

    with imaplib.IMAP4_SSL(IMAP_HOST, 993) as mail:
        mail.authenticate("XOAUTH2", lambda _: xoauth2_bytes)
        mail.select("INBOX")
        _, data = mail.search(None, "UNSEEN")

        for num in data[0].split():
            _, msg_data = mail.fetch(num, "(BODY.PEEK[])")
            raw_bytes = msg_data[0][1]
            msg = email.message_from_bytes(raw_bytes, policy=policy.default)
            process_email(msg)
            mail.store(num, "+FLAGS", "\\Seen")


if __name__ == "__main__":
    init_db()
    get_access_token(allow_interactive=True)
    logger.info("Mail worker started (polling every %ss)", POLL_SECONDS)
    while True:
        try:
            check_inbox()
        except Exception as exc:
            logger.exception("Polling error: %s", exc)
        time.sleep(POLL_SECONDS)