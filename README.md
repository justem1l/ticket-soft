# Hotel IT Ticket System

A simple local ticketing app for hotel IT teams. Instead of digging through a messy inbox to figure out who needs help, this grabs incoming support emails, puts them on a clean web dashboard, and sends back an automatic reply telling the sender their spot in the queue.

Everything runs locally with Python and SQLite—no paid helpdesk tools and no third-party APIs.

## How it works

1. Someone sends an email to your IT inbox.
2. `worker.py` checks Microsoft 365 every 30 seconds via IMAP, saves the email to SQLite, and ignores automated/no-reply messages so it never gets stuck in a reply loop.
3. It replies in the same email thread with the ticket ID and live queue number (e.g., *"Your ticket is under review. Your order number is 5..."*).
4. The ticket pops up on the dashboard (`app.py`), organized into three sections:
   - **Open** – new tickets waiting to be looked at
   - **In Progress** – stuff currently being worked on
   - **Closed** – done (closing a ticket automatically lowers the queue count for the next person)

## Built with

- Python & Flask (web dashboard)
- SQLite (local database)
- `imaplib`, `smtplib`, and `msal` (Microsoft 365 OAuth2 login)

## Setup

### 1. Create a venv & install packages

In powershell:
python -m venv venv
.\venv\Scripts\Activate.ps1
pip install flask msal python-dotenv

### 2. Microsoft 365 setup

Microsoft disabled plain password login for IMAP/SMTP, so you need a quick internal app registration in Microsoft Entra (entra.microsoft.com):

Register a new single-tenant app.

Under Authentication, turn on Allow public client flows.

Under API permissions, add these delegated permissions: IMAP.AccessAsUser.All, SMTP.Send, and offline_access (and grant admin consent if your tenant requires it).

In the Microsoft 365 admin center, double-check that IMAP and Authenticated SMTP are enabled for the IT mailbox.

### 3. Create a .env file
Drop a .env file in the root folder with your details:

TENANT_ID=your-tenant-id
CLIENT_ID=your-client-id
EMAIL_USER=it@yourhotel.com


And you are ready to go!
