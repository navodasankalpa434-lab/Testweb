import os, sqlite3, uuid, secrets
from flask import (Flask, request, redirect, url_for, render_template_string,
                   session, g, flash, abort)

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY") or secrets.token_hex(32)
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "change-me-now")
DB_PATH = os.environ.get("DB_PATH", "giveaway.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS products (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT UNIQUE NOT NULL
);
CREATE TABLE IF NOT EXISTS keys (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    product_id INTEGER NOT NULL REFERENCES products(id) ON DELETE CASCADE,
    key_value TEXT NOT NULL,
    claimed INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS claims (
    device_id TEXT PRIMARY KEY,
    product_name TEXT NOT NULL,
    key_value TEXT NOT NULL,
    claimed_at TEXT DEFAULT CURRENT_TIMESTAMP
);
"""

def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(DB_PATH, isolation_level=None)  # manual transactions
        g.db.row_factory = sqlite3.Row
    return g.db

@app.teardown_appcontext
def close_db(_):
    db = g.pop("db", None)
    if db:
        db.close()

with sqlite3.connect(DB_PATH) as _init:
    _init.executescript(SCHEMA)

# ---------- device identification ----------
@app.before_request
def ensure_device():
    g.new_device = False
    device = request.cookies.get("device_id")
    if not device:
        device = str(uuid.uuid4())
        g.new_device = True
    g.device_id = device

@app.after_request
def save_device_cookie(resp):
    if g.get("new_device"):
        resp.set_cookie("device_id", g.device_id, max_age=10 * 365 * 24 * 3600,
                        httponly=True, samesite="Lax")
    return resp

# ---------- customer side ----------
@app.route("/")
def index():
    db = get_db()
    products = db.execute("""
        SELECT p.id, p.name,
               (SELECT COUNT(*) FROM keys k WHERE k.product_id = p.id AND k.claimed = 0) AS available
        FROM products p ORDER BY p.id
    """).fetchall()
    mine = db.execute("SELECT * FROM claims WHERE device_id = ?", (g.device_id,)).fetchone()
    return render_template_string(INDEX_HTML, products=products, mine=mine)

@app.post("/claim/<int:product_id>")
def claim(product_id):
    db = get_db()
    db.execute("BEGIN IMMEDIATE")  # lock so two requests can't take the same key
    try:
        if db.execute("SELECT 1 FROM claims WHERE device_id = ?", (g.device_id,)).fetchone():
            raise ValueError("This device has already received its key.")
        product = db.execute("SELECT name FROM products WHERE id = ?", (product_id,)).fetchone()
        if not product:
            raise ValueError("Product not found.")
        key = db.execute(
            "SELECT id, key_value FROM keys WHERE product_id = ? AND claimed = 0 ORDER BY id LIMIT 1",
            (product_id,)).fetchone()
        if not key:
            raise ValueError("Sorry, no keys left for this product.")
        db.execute("UPDATE keys SET claimed = 1 WHERE id = ?", (key["id"],))
        db.execute("INSERT INTO claims (device_id, product_name, key_value) VALUES (?, ?, ?)",
                   (g.device_id, product["name"], key["key_value"]))
        db.execute("COMMIT")
    except ValueError as e:
        db.execute("ROLLBACK")
        flash(str(e))
    except Exception:
        db.execute("ROLLBACK")
        flash("Something went wrong. Please try again.")
    return redirect(url_for("index"))

# ---------- admin side ----------
def admin_required(view):
    from functools import wraps
    @wraps(view)
    def wrapper(*args, **kwargs):
        if not session.get("admin"):
            return redirect(url_for("admin_login"))
        return view(*args, **kwargs)
    return wrapper

@app.route("/admin/login", methods=["GET", "POST"])
def admin_login():
    if request.method == "POST":
        if secrets.compare_digest(request.form.get("password", ""), ADMIN_PASSWORD):
            session["admin"] = True
            return redirect(url_for("admin_home"))
        flash("Wrong password.")
    return render_template_string(LOGIN_HTML)

@app.post("/admin/logout")
def admin_logout():
    session.clear()
    return redirect(url_for("index"))

@app.route("/admin")
@admin_required
def admin_home():
    db = get_db()
    products = db.execute("""
        SELECT p.id, p.name,
               SUM(CASE WHEN k.claimed = 0 THEN 1 ELSE 0 END) AS available,
               SUM(CASE WHEN k.claimed = 1 THEN 1 ELSE 0 END) AS given
        FROM products p LEFT JOIN keys k ON k.product_id = p.id
        GROUP BY p.id ORDER BY p.id
    """).fetchall()
    unclaimed = db.execute("""
        SELECT id, product_id, key_value FROM keys WHERE claimed = 0 ORDER BY id
    """).fetchall()
    claims = db.execute("SELECT * FROM claims ORDER BY claimed_at DESC").fetchall()
    return render_template_string(ADMIN_HTML, products=products, unclaimed=unclaimed, claims=claims)

@app.post("/admin/product/add")
@admin_required
def product_add():
    name = request.form.get("name", "").strip()
    if name:
        try:
            get_db().execute("INSERT INTO products (name) VALUES (?)", (name,))
            flash(f"Product '{name}' added.")
        except sqlite3.IntegrityError:
            flash("That product already exists.")
    return redirect(url_for("admin_home"))

@app.post("/admin/product/<int:product_id>/delete")
@admin_required
def product_delete(product_id):
    get_db().execute("DELETE FROM products WHERE id = ?", (product_id,))
    flash("Product deleted.")
    return redirect(url_for("admin_home"))

@app.post("/admin/product/<int:product_id>/keys")
@admin_required
def keys_add(product_id):
    lines = [l.strip() for l in request.form.get("keys", "").splitlines() if l.strip()]
    db = get_db()
    db.executemany("INSERT INTO keys (product_id, key_value) VALUES (?, ?)",
                   [(product_id, k) for k in lines])
    flash(f"Added {len(lines)} key(s).")
    return redirect(url_for("admin_home"))

@app.post("/admin/key/<int:key_id>/delete")
@admin_required
def key_delete(key_id):
    get_db().execute("DELETE FROM keys WHERE id = ? AND claimed = 0", (key_id,))
    flash("Key removed.")
    return redirect(url_for("admin_home"))

@app.post("/admin/claim/<device_id>/reset")
@admin_required
def claim_reset(device_id):
    get_db().execute("DELETE FROM claims WHERE device_id = ?", (device_id,))
    flash("Device reset. It can claim again.")
    return redirect(url_for("admin_home"))

@app.post("/admin/claims/reset-all")
@admin_required
def claims_reset_all():
    get_db().execute("DELETE FROM claims")
    flash("All devices reset.")
    return redirect(url_for("admin_home"))

# ---------- templates ----------
HEAD = """<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Key Giveaway</title>
<style>
body{font-family:system-ui,sans-serif;background:#f4f5f7;margin:0;padding:16px;color:#222}
.wrap{max-width:720px;margin:auto}
.card{background:#fff;border-radius:10px;padding:16px;margin:12px 0;box-shadow:0 1px 3px #0001}
button{background:#2563eb;color:#fff;border:0;border-radius:8px;padding:10px 16px;font-size:15px;cursor:pointer}
button:disabled{background:#9ca3af;cursor:not-allowed}
button.danger{background:#dc2626}
input,textarea{width:100%;box-sizing:border-box;padding:10px;border:1px solid #ccc;border-radius:8px;font-size:15px}
code{display:block;background:#111;color:#0f0;padding:10px;border-radius:6px;word-break:break-all;margin:8px 0}
.msg{background:#fef9c3;padding:10px;border-radius:8px;margin:8px 0}
.small{color:#666;font-size:13px}
table{width:100%;border-collapse:collapse;font-size:14px}
td,th{padding:6px;border-bottom:1px solid #eee;text-align:left;word-break:break-all}
.row{display:flex;gap:8px;align-items:center;flex-wrap:wrap}
</style></head><body><div class="wrap">"""
TAIL = "</div></body></html>"

INDEX_HTML = HEAD + """
<h1>Free Key Giveaway</h1>
{% for m in get_flashed_messages() %}<div class="msg">{{ m }}</div>{% endfor %}
{% if mine %}
  <div class="card">
    <h2>You already got your key</h2>
    <p>{{ mine.product_name }}</p>
    <code>{{ mine.key_value }}</code>
    <p class="small">Each device can only get one key.</p>
  </div>
{% else %}
  {% for p in products %}
  <div class="card">
    <h3>{{ p.name }}</h3>
    <p class="small">{{ p.available }} left</p>
    <form method="post" action="{{ url_for('claim', product_id=p.id) }}">
      <button {% if p.available == 0 %}disabled{% endif %}>Get free key</button>
    </form>
  </div>
  {% else %}
  <p>No products yet.</p>
  {% endfor %}
{% endif %}
<p class="small"><a href="{{ url_for('admin_home') }}">Admin</a></p>
""" + TAIL

LOGIN_HTML = HEAD + """
<h1>Admin login</h1>
{% for m in get_flashed_messages() %}<div class="msg">{{ m }}</div>{% endfor %}
<div class="card">
<form method="post">
  <input type="password" name="password" placeholder="Admin password" required>
  <p><button>Login</button></p>
</form>
</div>
""" + TAIL

ADMIN_HTML = HEAD + """
<div class="row" style="justify-content:space-between">
  <h1>Admin</h1>
  <form method="post" action="{{ url_for('admin_logout') }}"><button class="danger">Logout</button></form>
</div>
{% for m in get_flashed_messages() %}<div class="msg">{{ m }}</div>{% endfor %}

<div class="card">
  <h2>Add product</h2>
  <form method="post" action="{{ url_for('product_add') }}" class="row">
    <input name="name" placeholder="Product name" required style="flex:1">
    <button>Add</button>
  </form>
</div>

{% for p in products %}
<div class="card">
  <div class="row" style="justify-content:space-between">
    <h3 style="margin:0">{{ p.name }}</h3>
    <form method="post" action="{{ url_for('product_delete', product_id=p.id) }}"
          onsubmit="return confirm('Delete this product and all its keys?')">
      <button class="danger">Delete product</button>
    </form>
  </div>
  <p class="small">Available: {{ p.available or 0 }} &nbsp; Given: {{ p.given or 0 }}</p>
  <form method="post" action="{{ url_for('keys_add', product_id=p.id) }}">
    <textarea name="keys" rows="4" placeholder="One key per line"></textarea>
    <p><button>Add keys</button></p>
  </form>
  <table>
    {% for k in unclaimed if k.product_id == p.id %}
    <tr><td>{{ k.key_value }}</td>
        <td style="text-align:right">
          <form method="post" action="{{ url_for('key_delete', key_id=k.id) }}">
            <button class="danger">Remove</button></form>
        </td></tr>
    {% endfor %}
  </table>
</div>
{% else %}
<p>No products yet.</p>
{% endfor %}

<div class="card">
  <div class="row" style="justify-content:space-between">
    <h2 style="margin:0">Claimed devices</h2>
    <form method="post" action="{{ url_for('claims_reset_all') }}"
          onsubmit="return confirm('Reset ALL devices?')">
      <button class="danger">Reset all devices</button>
    </form>
  </div>
  <table>
    <tr><th>Device</th><th>Product</th><th>Key</th><th></th></tr>
    {% for c in claims %}
    <tr>
      <td class="small">{{ c.device_id[:8] }}…</td>
      <td>{{ c.product_name }}</td>
      <td>{{ c.key_value }}</td>
      <td>
        <form method="post" action="{{ url_for('claim_reset', device_id=c.device_id) }}">
          <button>Reset</button></form>
      </td>
    </tr>
    {% else %}
    <tr><td colspan="4">No claims yet.</td></tr>
    {% endfor %}
  </table>
</div>
<p class="small"><a href="{{ url_for('index') }}">Back to giveaway</a></p>
""" + TAIL

if __name__ == "__main__":
    app.run(debug=True)
