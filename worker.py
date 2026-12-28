import atexit
import base64
import email
from email import policy
from email.message import EmailMessage
from email.utils import parseaddr
import imaplib
import os
import smtplib
import time

from dotenv import load_dotenv
import msal

from db import create_ticket, init_db

load_dotenv()

TENANT_ID = os.getenv("TENANT_ID")
CLIENT_ID = os.getenv("CLIENT_ID")
EMAIL_USER = os.getenv("EMAIL_USER")
IMAP_HOST = "outlook.office365.com"
SMTP_HOST = "smtp.office365.com"
SMTP_PORT = 587
POLL_SECONDS = 30
TOKEN_CACHE_PATH = "token_cache.bin"
SCOPES = [
    "https://outlook.office.com/IMAP.AccessAsUser.All",
    "https://outlook.office.com/SMTP.Send",
]

cache = msal.SerializableTokenCache()
if os.path.exists(TOKEN_CACHE_PATH):
    with open(TOKEN_CACHE_PATH, "r", encoding="utf-8") as f:
        cache.deserialize(f.read())


def save_cache():
    if cache.has_state_changed:
        with open(TOKEN_CACHE_PATH, "w", encoding="utf-8") as f:
            f.write(cache.serialize())


atexit.register(save_cache)

msal_app = msal.PublicClientApplication(
    CLIENT_ID,
    authority=f"https://login.microsoftonline.com/{TENANT_ID}",   #PPM Info
    token_cache=cache,
)


def get_access_token():
    accounts = msal_app.get_accounts(username=EMAIL_USER) or msal_app.get_accounts()
    result = None
    if accounts:
        result = msal_app.acquire_token_silent(SCOPES, account=accounts[0])

    if not result:
        flow = msal_app.initiate_device_flow(scopes=SCOPES)
        if "user_code" not in flow:
            raise RuntimeError(flow.get("error_description", "Device flow failed"))
        print(flow["message"], flush=True)
        result = msal_app.acquire_token_by_device_flow(flow)

    if "access_token" not in result:
        raise RuntimeError(result.get("error_description", "Token acquisition failed"))

    save_cache()
    return result["access_token"]


def build_xoauth2(user, token):
    return f"user={user}\x01auth=Bearer {token}\x01\x01"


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


def extract_body(msg):
    body_part = msg.get_body(preferencelist=("plain", "html"))
    if body_part:
        return body_part.get_content().strip()
    return ""


def send_reply(token, to_addr, orig_subject, orig_msg_id, ticket_id, queue_pos):
    reply = EmailMessage()
    subject = orig_subject if orig_subject.lower().startswith("re:") else f"Re: {orig_subject}"
    reply["Subject"] = f"{subject} [Ticket #{ticket_id}]"
    reply["From"] = EMAIL_USER
    reply["To"] = to_addr
    reply["Auto-Submitted"] = "auto-replied"
    if orig_msg_id:
        reply["In-Reply-To"] = orig_msg_id
        reply["References"] = orig_msg_id

    reply.set_content(
        f"Your ticket is under review.\n"
        f"Your order number is {queue_pos} in the current queue (Ticket #{ticket_id}).\n"
    )

    auth_b64 = base64.b64encode(build_xoauth2(EMAIL_USER, token).encode("utf-8")).decode("utf-8")
    with smtplib.SMTP(SMTP_HOST, SMTP_PORT) as smtp:
        smtp.ehlo()
        smtp.starttls()
        smtp.ehlo()
        code, resp = smtp.docmd("AUTH", f"XOAUTH2 {auth_b64}")
        if code != 235:
            raise RuntimeError(f"SMTP auth failed: {code} {resp}")
        smtp.send_message(reply)


def check_inbox():
    token = get_access_token()
    xoauth2_bytes = build_xoauth2(EMAIL_USER, token).encode("utf-8")

    with imaplib.IMAP4_SSL(IMAP_HOST, 993) as mail:
        mail.authenticate("XOAUTH2", lambda _: xoauth2_bytes)
        mail.select("INBOX")
        _, data = mail.search(None, "UNSEEN")

        for num in data[0].split():
            _, msg_data = mail.fetch(num, "(RFC822)")
            msg = email.message_from_bytes(msg_data[0][1], policy=policy.default)

            _, sender_email = parseaddr(msg.get("From", ""))
            if is_auto_reply(msg, sender_email):
                continue

            subject = msg.get("Subject") or "(No Subject)"
            msg_id = msg.get("Message-ID") or f"{sender_email}:{subject}:{msg.get('Date', '')}"
            body = extract_body(msg)

            ticket_id, queue_pos = create_ticket(msg_id, sender_email, subject, body)
            if ticket_id:
                send_reply(token, sender_email, subject, msg.get("Message-ID"), ticket_id, queue_pos)
                print(f"Ticket #{ticket_id} (queue {queue_pos}) from {sender_email}")


if __name__ == "__main__":
    init_db()
    get_access_token()
    print("Mail worker running...")
    while True:
        try:
            check_inbox()
        except Exception as e:
            print(f"Error: {e}")
        time.sleep(POLL_SECONDS)