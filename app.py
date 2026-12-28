from flask import Flask, redirect, render_template_string, request, url_for
from db import get_conn, init_db

app = Flask(__name__)

TEMPLATE = """
<!doctype html>
<html>
<head>
  <meta charset="utf-8">
  <meta http-equiv="refresh" content="30">
  <title>Hotel Ticket Dashboard</title>
  <style>
    body { font-family: system-ui, sans-serif; max-width: 1000px; margin: 2rem auto; padding: 0 1rem; color: #222; }
    nav a { margin-right: 1rem; text-decoration: none; color: #0b57d0; font-weight: 600; }
    table { width: 100%; border-collapse: collapse; margin-top: 1rem; }
    th, td { text-align: left; padding: 10px; border-bottom: 1px solid #ddd; vertical-align: top; }
    .badge { padding: 3px 8px; border-radius: 4px; font-size: 0.85rem; }
    .open { background: #fde8e8; color: #9b1c1c; }
    .in_progress { background: #fef3c7; color: #92400e; }
    .closed { background: #def7ec; color: #03543f; }
    .body-preview { color: #555; font-size: 0.9rem; white-space: pre-wrap; max-width: 380px; }
  </style>
</head>
<body>
  <h2>Hotel Tickets ({{ status_filter }})</h2>
  <nav>
    <a href="/?status=open">Open</a>
    <a href="/?status=in_progress">In Progress</a>
    <a href="/?status=closed">Closed</a>
    <a href="/?status=all">All</a>
  </nav>
  <table>
    <tr>
      <th>#</th>
      <th>Created</th>
      <th>From</th>
      <th>Subject &amp; Message</th>
      <th>Status</th>
      <th>Action</th>
    </tr>
    {% for t in tickets %}
    <tr>
      <td><strong>#{{ t.id }}</strong></td>
      <td>{{ t.created_at }}</td>
      <td>{{ t.sender }}</td>
      <td>
        <strong>{{ t.subject }}</strong>
        <div class="body-preview">{{ t.body[:300] }}</div>
      </td>
      <td><span class="badge {{ t.status }}">{{ t.status }}</span></td>
      <td>
        <form method="post" action="/ticket/{{ t.id }}/status">
          <select name="status" onchange="this.form.submit()">
            {% for s in ['open', 'in_progress', 'closed'] %}
            <option value="{{ s }}" {% if t.status == s %}selected{% endif %}>{{ s }}</option>
            {% endfor %}
          </select>
        </form>
      </td>
    </tr>
    {% endfor %}
  </table>
</body>
</html>
"""


@app.route("/")
def index():
    status = request.args.get("status", "open")
    with get_conn() as conn:
        if status == "all":
            tickets = conn.execute("SELECT * FROM tickets ORDER BY id DESC").fetchall()
        else:
            tickets = conn.execute(
                "SELECT * FROM tickets WHERE status = ? ORDER BY id DESC", (status,)
            ).fetchall()
    return render_template_string(TEMPLATE, tickets=tickets, status_filter=status)


@app.route("/ticket/<int:ticket_id>/status", methods=["POST"])
def update_status(ticket_id):
    new_status = request.form.get("status")
    if new_status in ("open", "in_progress", "closed"):
        with get_conn() as conn:
            conn.execute("UPDATE tickets SET status = ? WHERE id = ?", (new_status, ticket_id))
    return redirect(request.referrer or url_for("index"))


if __name__ == "__main__":
    init_db()
    app.run(host="0.0.0.0", port=5000)