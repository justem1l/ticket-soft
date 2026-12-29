import base64
from email.message import EmailMessage
from email.utils import make_msgid
import os
import smtplib

from dotenv import load_dotenv
import msal

load_dotenv()

TENANT_ID = os.getenv("TENANT_ID", "")
CLIENT_ID = os.getenv("CLIENT_ID", "")
EMAIL_USER = os.getenv("EMAIL_USER", "")
IMAP_HOST = "outlook.office365.com"
SMTP_HOST = "smtp.office365.com"
SMTP_PORT = 587
TOKEN_CACHE_PATH = "token_cache.bin"
SCOPES = [
    "https://outlook.office.com/IMAP.AccessAsUser.All",
    "https://outlook.office.com/SMTP.Send",
]


def build_xoauth2(user, token):
    return f"user={user}\x01auth=Bearer {token}\x01\x01"


def _load_cache():
    cache = msal.SerializableTokenCache()
    if os.path.exists(TOKEN_CACHE_PATH):
        with open(TOKEN_CACHE_PATH, "r", encoding="utf-8") as f:
            cache.deserialize(f.read())
    return cache


def _save_cache(cache):
    if cache.has_state_changed:
        tmp_path = f"{TOKEN_CACHE_PATH}.tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            f.write(cache.serialize())
        os.replace(tmp_path, TOKEN_CACHE_PATH)


def get_access_token(allow_interactive=False):
    if not TENANT_ID or not CLIENT_ID or not EMAIL_USER:
        raise RuntimeError("Missing TENANT_ID, CLIENT_ID, or EMAIL_USER in .env")

    cache = _load_cache()
    app = msal.PublicClientApplication(
        CLIENT_ID,
        authority=f"https://login.microsoftonline.com/{TENANT_ID}",
        token_cache=cache,
    )

    accounts = app.get_accounts(username=EMAIL_USER) or app.get_accounts()
    result = app.acquire_token_silent(SCOPES, account=accounts[0]) if accounts else None

    if not result:
        if not allow_interactive:
            raise RuntimeError("Mailbox not signed in yet. Start worker.py and complete the Microsoft login once.")
        flow = app.initiate_device_flow(scopes=SCOPES)
        if "user_code" not in flow:
            raise RuntimeError(flow.get("error_description", "Device flow failed"))
        print(flow["message"], flush=True)
        result = app.acquire_token_by_device_flow(flow)

    if "access_token" not in result:
        raise RuntimeError(result.get("error_description", "Token acquisition failed"))

    _save_cache(cache)
    return result["access_token"]


def send_email(to_addr, subject, body, ticket_id=None, in_reply_to=None, is_auto=False, allow_interactive=False):
    token = get_access_token(allow_interactive=allow_interactive)

    msg = EmailMessage()
    clean_subject = subject or "(No Subject)"
    if ticket_id and f"[Ticket #{ticket_id}]".lower() not in clean_subject.lower():
        clean_subject = f"{clean_subject} [Ticket #{ticket_id}]"
    if not clean_subject.lower().startswith("re:"):
        clean_subject = f"Re: {clean_subject}"

    msg_id = make_msgid()
    msg["Message-ID"] = msg_id
    msg["Subject"] = clean_subject
    msg["From"] = EMAIL_USER
    msg["To"] = to_addr
    if is_auto:
        msg["Auto-Submitted"] = "auto-replied"
    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
        msg["References"] = in_reply_to

    msg.set_content(body)

    auth_b64 = base64.b64encode(build_xoauth2(EMAIL_USER, token).encode("utf-8")).decode("utf-8")
    with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=30) as smtp:
        smtp.ehlo()
        smtp.starttls()
        smtp.ehlo()
        code, resp = smtp.docmd("AUTH", f"XOAUTH2 {auth_b64}")
        if code != 235:
            raise RuntimeError(f"SMTP auth failed: {code} {resp}")
        smtp.send_message(msg)

    return msg_id