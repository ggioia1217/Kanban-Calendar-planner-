"""Tech Inventory - a small self-hosted inventory app for IT equipment and office supplies.

Run:  python app.py            (then open the address it prints, on your PC or phone)
"""
import csv
import datetime
import io
import json
import os
import secrets
import socket
import sqlite3
import uuid
from functools import wraps

import qrcode
from flask import (Flask, Response, abort, flash, g, jsonify, redirect,
                   render_template, request, send_from_directory, session,
                   url_for)

import identify

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.environ.get("INVENTORY_DATA", os.path.join(BASE, "data"))
DB_PATH = os.path.join(DATA, "inventory.db")
PHOTOS = os.path.join(DATA, "photos")
PORT = int(os.environ.get("PORT", "5000"))

COMPUTER_SPECS = [("cpu", "Processor (CPU)"), ("ram", "RAM"), ("storage", "Storage (size / type)"),
                  ("os", "Operating system"), ("graphics", "Graphics"), ("mac_address", "MAC address"),
                  ("drive_wiped", "Drive wiped (date / method)")]
CONNECTION = [("connection", "Connection (wired / wireless / Bluetooth)")]
CATEGORIES = {
    "Laptop": COMPUTER_SPECS,
    "Desktop": COMPUTER_SPECS,
    "Monitor": [("size", "Screen size"), ("resolution", "Resolution"), ("inputs", "Inputs (HDMI / DP / USB-C)")],
    "IP Phone": [("mac_address", "MAC address"), ("extension", "Extension"), ("ip_address", "IP address"),
                 ("firmware", "Firmware")],
    "Docking Station": [("connection", "Connection (USB-C / Thunderbolt)"), ("power", "Power (W)"),
                        ("compatible_with", "Compatible with")],
    "Keyboard": CONNECTION,
    "Mouse": CONNECTION,
    "Keyboard/Mouse Combo": CONNECTION + [("receiver", "Receiver ID")],
    "Printer": [("ip_address", "IP address"), ("mac_address", "MAC address"), ("ink_model", "Ink / toner model")],
    "Tablet": [("storage", "Storage"), ("os", "Operating system")],
    "Other": [],
}
ALL_SPEC_KEYS = sorted({k for fields in CATEGORIES.values() for k, _ in fields})
SPEC_LABELS = {k: lbl for fields in CATEGORIES.values() for k, lbl in fields}
STATUSES = ["In Stock", "Assigned", "In Repair", "Pending Decommission", "Decommissioned", "Lost/Stolen"]
SUPPLY_CATEGORIES = ["Printer Ink/Toner", "Office Supplies", "Cables & Adapters", "Spare Parts", "Other"]
ASSET_COLUMNS = ["tag", "category", "computer_name", "make", "model", "serial", "status", "location",
                 "purchase_date", "warranty_end", "notes"]

app = Flask(__name__)


# ---------------------------------------------------------------- database
SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS people (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL, email TEXT DEFAULT '', department TEXT DEFAULT '',
    active INTEGER DEFAULT 1, created_at TEXT);
CREATE TABLE IF NOT EXISTS assets (
    id INTEGER PRIMARY KEY, tag TEXT UNIQUE NOT NULL, category TEXT NOT NULL, computer_name TEXT DEFAULT '',
    make TEXT DEFAULT '', model TEXT DEFAULT '', serial TEXT DEFAULT '', status TEXT DEFAULT 'In Stock',
    person_id INTEGER REFERENCES people(id), location TEXT DEFAULT '', purchase_date TEXT DEFAULT '',
    warranty_end TEXT DEFAULT '', notes TEXT DEFAULT '', specs TEXT DEFAULT '{}', photo TEXT DEFAULT '',
    created_at TEXT, updated_at TEXT);
CREATE INDEX IF NOT EXISTS idx_assets_serial ON assets(serial);
CREATE TABLE IF NOT EXISTS history (
    id INTEGER PRIMARY KEY, asset_id INTEGER, action TEXT, person_id INTEGER, details TEXT DEFAULT '', ts TEXT);
CREATE TABLE IF NOT EXISTS supplies (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL, category TEXT DEFAULT 'Other', part_number TEXT DEFAULT '',
    compatible_with TEXT DEFAULT '', quantity INTEGER DEFAULT 0, reorder_level INTEGER DEFAULT 0,
    location TEXT DEFAULT '', notes TEXT DEFAULT '', updated_at TEXT);
CREATE TABLE IF NOT EXISTS supply_log (
    id INTEGER PRIMARY KEY, supply_id INTEGER, change INTEGER, new_qty INTEGER, reason TEXT DEFAULT '', ts TEXT);
"""


def now():
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M")


def db():
    if "db" not in g:
        g.db = sqlite3.connect(DB_PATH)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
    return g.db


@app.teardown_appcontext
def close_db(_exc):
    conn = g.pop("db", None)
    if conn is not None:
        conn.close()


def init_db():
    os.makedirs(PHOTOS, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.executescript(SCHEMA)
    defaults = {"tag_prefix": "IT-", "base_url": "", "api_token": secrets.token_urlsafe(24),
                "org_name": "Tech Inventory", "anthropic_api_key": "", "app_password": ""}
    for k, v in defaults.items():
        conn.execute("INSERT OR IGNORE INTO settings(key, value) VALUES (?, ?)", (k, v))
    conn.commit()
    conn.close()


def setting(key, default=""):
    row = db().execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row["value"] if row and row["value"] is not None else default


def set_setting(key, value):
    db().execute("INSERT INTO settings(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                 (key, value))


def log(asset_id, action, person_id=None, details=""):
    db().execute("INSERT INTO history(asset_id, action, person_id, details, ts) VALUES (?, ?, ?, ?, ?)",
                 (asset_id, action, person_id, details, now()))


def next_tag():
    prefix = setting("tag_prefix", "IT-")
    n = 1
    for row in db().execute("SELECT tag FROM assets WHERE tag LIKE ?", (prefix + "%",)):
        tail = row["tag"][len(prefix):]
        if tail.isdigit():
            n = max(n, int(tail) + 1)
    return f"{prefix}{n:05d}"


def get_asset(tag):
    row = db().execute("""SELECT a.*, p.name AS person_name FROM assets a
                          LEFT JOIN people p ON p.id = a.person_id WHERE a.tag = ?""", (tag,)).fetchone()
    if row is None:
        abort(404)
    return row


def specs_of(asset):
    try:
        return json.loads(asset["specs"] or "{}")
    except ValueError:
        return {}


def lan_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def qr_base():
    base = setting("base_url").strip().rstrip("/")
    return base or f"http://{lan_ip()}:{PORT}"


def asset_url(tag):
    return f"{qr_base()}/a/{tag}"


# ---------------------------------------------------------------- auth (optional shared password)
def app_password():
    return os.environ.get("APP_PASSWORD") or setting("app_password")


@app.before_request
def require_login():
    if request.endpoint in ("login", "static", "agent_checkin") or not app_password():
        return None
    if session.get("ok"):
        return None
    return redirect(url_for("login", next=request.full_path))


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        if secrets.compare_digest(request.form.get("password", ""), app_password() or ""):
            session["ok"] = True
            session.permanent = True
            nxt = request.args.get("next", "/")
            return redirect(nxt if nxt.startswith("/") else "/")
        flash("Wrong password")
    return render_template("login.html")


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.context_processor
def inject_globals():
    return {"org_name": setting("org_name", "Tech Inventory"), "STATUSES": STATUSES,
            "CATEGORIES": CATEGORIES, "SPEC_LABELS": SPEC_LABELS, "SUPPLY_CATEGORIES": SUPPLY_CATEGORIES,
            "logged_in": bool(app_password())}


# ---------------------------------------------------------------- dashboard & search
@app.route("/")
def dashboard():
    d = db()
    by_cat = d.execute("""SELECT category, COUNT(*) n,
                             SUM(status = 'Assigned') assigned, SUM(status = 'In Stock') stock
                          FROM assets WHERE status NOT IN ('Decommissioned') GROUP BY category ORDER BY category""").fetchall()
    by_status = d.execute("SELECT status, COUNT(*) n FROM assets GROUP BY status").fetchall()
    low = d.execute("SELECT * FROM supplies WHERE quantity <= reorder_level ORDER BY name").fetchall()
    recent = d.execute("""SELECT h.*, a.tag, a.category, a.make, a.model, p.name AS person_name FROM history h
                          LEFT JOIN assets a ON a.id = h.asset_id LEFT JOIN people p ON p.id = h.person_id
                          ORDER BY h.id DESC LIMIT 15""").fetchall()
    return render_template("dashboard.html", by_cat=by_cat, by_status=by_status, low=low, recent=recent)


@app.route("/find")
def find():
    """Look up something typed or scanned (tag, serial, computer name, or a full QR URL)."""
    q = (request.args.get("q") or "").strip()
    if "/a/" in q:
        q = q.rsplit("/a/", 1)[1].split("?")[0]
    if "/s/" in q:
        sid = q.rsplit("/s/", 1)[1].split("?")[0]
        if sid.isdigit():
            return redirect(url_for("supply_quick", sid=int(sid)))
    if not q:
        return redirect(url_for("scan"))
    row = db().execute("""SELECT tag FROM assets WHERE tag = ? COLLATE NOCASE OR serial = ? COLLATE NOCASE
                          OR computer_name = ? COLLATE NOCASE""", (q, q, q)).fetchone()
    if row:
        return redirect(url_for("asset_page", tag=row["tag"]))
    return redirect(url_for("assets", q=q))


@app.route("/scan")
def scan():
    return render_template("scan.html")


# ---------------------------------------------------------------- assets
@app.route("/assets")
def assets():
    q = (request.args.get("q") or "").strip()
    cat = request.args.get("category", "")
    status = request.args.get("status", "")
    sql = """SELECT a.*, p.name AS person_name FROM assets a LEFT JOIN people p ON p.id = a.person_id WHERE 1=1"""
    args = []
    if q:
        like = f"%{q}%"
        sql += """ AND (a.tag LIKE ? OR a.serial LIKE ? OR a.computer_name LIKE ? OR a.make LIKE ? OR a.model LIKE ?
                   OR a.notes LIKE ? OR p.name LIKE ? OR a.location LIKE ? OR a.specs LIKE ?)"""
        args += [like] * 9
    if cat:
        sql += " AND a.category = ?"
        args.append(cat)
    if status:
        sql += " AND a.status = ?"
        args.append(status)
    elif not request.args.get("all"):
        sql += " AND a.status != 'Decommissioned'"
    sql += " ORDER BY a.tag"
    rows = db().execute(sql, args).fetchall()
    return render_template("assets.html", rows=rows, q=q, cat=cat, status=status)


def form_to_asset(form):
    data = {c: (form.get(c) or "").strip() for c in ASSET_COLUMNS if c != "tag"}
    if data["category"] not in CATEGORIES:
        data["category"] = "Other"
    if data["status"] not in STATUSES:
        data["status"] = "In Stock"
    specs = {}
    for k in ALL_SPEC_KEYS:
        v = (form.get("spec_" + k) or "").strip()
        if v:
            specs[k] = v
    # free-form extra specs: "Label: value" per line
    for line in (form.get("extra_specs") or "").splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            if k.strip() and v.strip():
                specs[k.strip()] = v.strip()
    data["specs"] = json.dumps(specs)
    return data


@app.route("/assets/new", methods=["GET", "POST"])
def asset_new():
    if request.method == "POST":
        data = form_to_asset(request.form)
        d = db()
        if data["serial"]:
            dup = d.execute("SELECT tag FROM assets WHERE serial = ? COLLATE NOCASE", (data["serial"],)).fetchone()
            if dup and not request.form.get("allow_dup"):
                flash(f"Serial {data['serial']} already exists as {dup['tag']}. Opened that item instead.")
                return redirect(url_for("asset_page", tag=dup["tag"]))
        tag = (request.form.get("tag") or "").strip() or next_tag()
        if d.execute("SELECT 1 FROM assets WHERE tag = ?", (tag,)).fetchone():
            tag = next_tag()
        photo = os.path.basename(request.form.get("photo") or "")
        person_id = resolve_person(request.form)
        if person_id:
            data["status"] = "Assigned"
        d.execute(f"""INSERT INTO assets(tag, {', '.join(data)}, photo, person_id, created_at, updated_at)
                      VALUES (?, {', '.join('?' * len(data))}, ?, ?, ?, ?)""",
                  [tag, *data.values(), photo, person_id, now(), now()])
        aid = d.execute("SELECT id FROM assets WHERE tag = ?", (tag,)).fetchone()["id"]
        log(aid, "Created")
        if person_id:
            log(aid, "Assigned", person_id)
        d.commit()
        flash(f"Saved as {tag}. Print or save its QR label below.")
        return redirect(url_for("asset_page", tag=tag))
    blank = {c: "" for c in ASSET_COLUMNS}
    blank.update(category=request.args.get("category", "Laptop"), status="In Stock", tag="")
    return render_template("asset_form.html", a=blank, specs={}, new=True, people=active_people(),
                           ai_enabled=identify.available(ai_key()), next_tag=next_tag())


@app.route("/a/<tag>/edit", methods=["GET", "POST"])
def asset_edit(tag):
    a = get_asset(tag)
    if request.method == "POST":
        data = form_to_asset(request.form)
        if data["status"] != "Assigned" and a["person_id"]:
            data["status"] = "Assigned"  # unassign from the item page so history is recorded
        sets = ", ".join(f"{k} = ?" for k in data)
        photo = os.path.basename(request.form.get("photo") or "") or a["photo"]
        db().execute(f"UPDATE assets SET {sets}, photo = ?, updated_at = ? WHERE id = ?",
                     [*data.values(), photo, now(), a["id"]])
        log(a["id"], "Edited")
        db().commit()
        flash("Saved.")
        return redirect(url_for("asset_page", tag=tag))
    return render_template("asset_form.html", a=a, specs=specs_of(a), new=False, people=active_people(),
                           ai_enabled=identify.available(ai_key()), next_tag=tag)


@app.route("/a/<tag>")
def asset_page(tag):
    a = get_asset(tag)
    hist = db().execute("""SELECT h.*, p.name AS person_name FROM history h LEFT JOIN people p ON p.id = h.person_id
                           WHERE asset_id = ? ORDER BY h.id DESC LIMIT 50""", (a["id"],)).fetchall()
    return render_template("asset.html", a=a, specs=specs_of(a), hist=hist, people=active_people(),
                           qr_link=asset_url(tag))


def active_people():
    return db().execute("SELECT * FROM people WHERE active = 1 ORDER BY name").fetchall()


def resolve_person(form):
    """Return a person id from a picked id or a typed new name (creates the person)."""
    pid = (form.get("person_id") or "").strip()
    new_name = (form.get("new_person") or "").strip()
    if not new_name and not pid.isdigit():
        # name typed in the "existing person" box without picking from the list
        new_name = (form.get("typed_person") or "").split(" (")[0].strip()
    if new_name:
        existing = db().execute("SELECT id FROM people WHERE name = ? COLLATE NOCASE", (new_name,)).fetchone()
        if existing:
            return existing["id"]
        cur = db().execute("INSERT INTO people(name, email, department, created_at) VALUES (?, ?, ?, ?)",
                           (new_name, (form.get("new_email") or "").strip(), (form.get("new_dept") or "").strip(), now()))
        return cur.lastrowid
    return int(pid) if pid.isdigit() else None


@app.route("/a/<tag>/assign", methods=["POST"])
def asset_assign(tag):
    a = get_asset(tag)
    pid = resolve_person(request.form)
    if not pid:
        flash("Pick a person or type a new name.")
        return redirect(url_for("asset_page", tag=tag))
    if a["person_id"] and a["person_id"] != pid:
        log(a["id"], "Unassigned", a["person_id"], "reassigned")
    db().execute("UPDATE assets SET person_id = ?, status = 'Assigned', updated_at = ? WHERE id = ?", (pid, now(), a["id"]))
    log(a["id"], "Assigned", pid, request.form.get("note", ""))
    db().commit()
    name = db().execute("SELECT name FROM people WHERE id = ?", (pid,)).fetchone()["name"]
    flash(f"{tag} assigned to {name}.")
    return redirect(url_for("asset_page", tag=tag))


@app.route("/a/<tag>/unassign", methods=["POST"])
def asset_unassign(tag):
    a = get_asset(tag)
    new_status = request.form.get("status", "In Stock")
    if new_status not in STATUSES or new_status == "Assigned":
        new_status = "In Stock"
    db().execute("UPDATE assets SET person_id = NULL, status = ?, updated_at = ? WHERE id = ?", (new_status, now(), a["id"]))
    log(a["id"], "Unassigned", a["person_id"], f"now {new_status}. {request.form.get('note', '')}".strip())
    db().commit()
    flash(f"{tag} returned ({new_status}).")
    return redirect(url_for("asset_page", tag=tag))


@app.route("/a/<tag>/status", methods=["POST"])
def asset_status(tag):
    a = get_asset(tag)
    st = request.form.get("status")
    if st not in STATUSES:
        abort(400)
    person = a["person_id"] if st == "Assigned" else None
    db().execute("UPDATE assets SET status = ?, person_id = ?, updated_at = ? WHERE id = ?", (st, person, now(), a["id"]))
    if a["person_id"] and not person:
        log(a["id"], "Unassigned", a["person_id"])
    log(a["id"], f"Status: {st}", None, request.form.get("note", ""))
    db().commit()
    flash(f"{tag} marked {st}.")
    return redirect(url_for("asset_page", tag=tag))


@app.route("/a/<tag>/delete", methods=["POST"])
def asset_delete(tag):
    a = get_asset(tag)
    db().execute("DELETE FROM history WHERE asset_id = ?", (a["id"],))
    db().execute("DELETE FROM assets WHERE id = ?", (a["id"],))
    db().commit()
    flash(f"{tag} deleted.")
    return redirect(url_for("assets"))


@app.route("/qr/<tag>.png")
def qr_png(tag):
    get_asset(tag)
    return qr_response(asset_url(tag))


@app.route("/qr/supply/<int:sid>.png")
def qr_supply_png(sid):
    return qr_response(f"{qr_base()}/s/{sid}")


def qr_response(text):
    img = qrcode.make(text, box_size=10, border=2, error_correction=qrcode.constants.ERROR_CORRECT_M)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return Response(buf.getvalue(), mimetype="image/png")


@app.route("/labels")
def labels():
    ids = [int(x) for x in request.args.getlist("id") if x.isdigit()]
    d = db()
    if ids:
        rows = d.execute(f"""SELECT a.*, p.name AS person_name FROM assets a LEFT JOIN people p ON p.id = a.person_id
                             WHERE a.id IN ({','.join('?' * len(ids))}) ORDER BY a.tag""", ids).fetchall()
    else:
        rows = []
    sids = [int(x) for x in request.args.getlist("sid") if x.isdigit()]
    srows = d.execute(f"SELECT * FROM supplies WHERE id IN ({','.join('?' * len(sids))})", sids).fetchall() if sids else []
    return render_template("labels.html", rows=rows, srows=srows, size=request.args.get("size", "medium"))


@app.route("/photos/<path:name>")
def photo(name):
    return send_from_directory(PHOTOS, name)


# ---------------------------------------------------------------- AI label reading
def ai_key():
    return os.environ.get("ANTHROPIC_API_KEY") or setting("anthropic_api_key")


@app.route("/api/identify", methods=["POST"])
def api_identify():
    f = request.files.get("photo")
    if not f:
        return jsonify(error="No photo received"), 400
    raw = f.read()
    ext = os.path.splitext(f.filename or "")[1].lower()
    if ext not in (".jpg", ".jpeg", ".png", ".webp", ".gif"):
        ext = ".jpg"
    name = f"{datetime.date.today():%Y%m%d}-{uuid.uuid4().hex[:8]}{ext}"
    with open(os.path.join(PHOTOS, name), "wb") as out:
        out.write(raw)
    result = {"photo": name}
    if request.form.get("read") == "0":
        return jsonify(result)
    if not identify.available(ai_key()):
        result["error"] = ("Automatic label reading is off (no Anthropic API key set in Settings). "
                           "Barcodes found on the photo are still listed; type the rest.")
        return jsonify(result)
    try:
        result.update(identify.identify_label(raw, request.form.get("category", ""),
                                              request.form.get("barcodes", ""), ai_key()))
    except identify.IdentifyError as e:
        result["error"] = str(e)
    return jsonify(result)


# ---------------------------------------------------------------- Windows spec collector check-in
@app.route("/api/agent/checkin", methods=["POST"])
def agent_checkin():
    token = request.headers.get("X-Api-Token", "")
    if not secrets.compare_digest(token, setting("api_token")):
        return jsonify(error="bad token"), 403
    p = request.get_json(force=True, silent=True) or {}
    serial = (p.get("serial") or "").strip()
    if not serial:
        return jsonify(error="serial required"), 400
    cat = p.get("category") if p.get("category") in CATEGORIES else "Desktop"
    spec_in = {k: str(p[k]).strip() for k in ("cpu", "ram", "storage", "os", "graphics", "mac_address") if p.get(k)}
    d = db()
    a = d.execute("SELECT * FROM assets WHERE serial = ? COLLATE NOCASE", (serial,)).fetchone()
    if a:
        specs = specs_of(a)
        specs.update(spec_in)
        d.execute("""UPDATE assets SET computer_name = ?, make = COALESCE(NULLIF(?, ''), make),
                     model = COALESCE(NULLIF(?, ''), model), specs = ?, updated_at = ? WHERE id = ?""",
                  (p.get("computer_name") or a["computer_name"], p.get("make", ""), p.get("model", ""),
                   json.dumps(specs), now(), a["id"]))
        log(a["id"], "Specs updated by collector", None, f"logged-in user: {p.get('current_user', '')}")
        tag = a["tag"]
    else:
        tag = next_tag()
        d.execute("""INSERT INTO assets(tag, category, computer_name, make, model, serial, status, specs, notes,
                     created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, 'In Stock', ?, ?, ?, ?)""",
                  (tag, cat, p.get("computer_name", ""), p.get("make", ""), p.get("model", ""), serial,
                   json.dumps(spec_in), f"Added by spec collector. Logged-in user at scan: {p.get('current_user', '')}",
                   now(), now()))
        aid = d.execute("SELECT id FROM assets WHERE tag = ?", (tag,)).fetchone()["id"]
        log(aid, "Created by collector")
    d.commit()
    return jsonify(tag=tag, url=asset_url(tag))


# ---------------------------------------------------------------- people
@app.route("/people", methods=["GET", "POST"])
def people():
    if request.method == "POST":
        name = (request.form.get("name") or "").strip()
        if name:
            db().execute("INSERT INTO people(name, email, department, created_at) VALUES (?, ?, ?, ?)",
                         (name, request.form.get("email", "").strip(), request.form.get("department", "").strip(), now()))
            db().commit()
            flash(f"Added {name}.")
        return redirect(url_for("people"))
    rows = db().execute("""SELECT p.*, COUNT(a.id) n FROM people p LEFT JOIN assets a ON a.person_id = p.id
                           GROUP BY p.id ORDER BY p.active DESC, p.name""").fetchall()
    return render_template("people.html", rows=rows)


@app.route("/people/<int:pid>", methods=["GET", "POST"])
def person(pid):
    d = db()
    p = d.execute("SELECT * FROM people WHERE id = ?", (pid,)).fetchone() or abort(404)
    if request.method == "POST":
        d.execute("UPDATE people SET name = ?, email = ?, department = ?, active = ? WHERE id = ?",
                  (request.form.get("name", p["name"]).strip() or p["name"], request.form.get("email", "").strip(),
                   request.form.get("department", "").strip(), 1 if request.form.get("active") else 0, pid))
        d.commit()
        flash("Saved.")
        return redirect(url_for("person", pid=pid))
    items = d.execute("SELECT * FROM assets WHERE person_id = ? ORDER BY category, tag", (pid,)).fetchall()
    hist = d.execute("""SELECT h.*, a.tag, a.category, a.make, a.model FROM history h JOIN assets a ON a.id = h.asset_id
                        WHERE h.person_id = ? ORDER BY h.id DESC LIMIT 50""", (pid,)).fetchall()
    return render_template("person.html", p=p, items=items, hist=hist)


@app.route("/people/<int:pid>/return-all", methods=["POST"])
def person_return_all(pid):
    d = db()
    items = d.execute("SELECT id FROM assets WHERE person_id = ?", (pid,)).fetchall()
    for it in items:
        d.execute("UPDATE assets SET person_id = NULL, status = 'In Stock', updated_at = ? WHERE id = ?", (now(), it["id"]))
        log(it["id"], "Unassigned", pid, "returned all (offboarding)")
    d.commit()
    flash(f"{len(items)} item(s) returned to stock.")
    return redirect(url_for("person", pid=pid))


# ---------------------------------------------------------------- supplies
@app.route("/supplies", methods=["GET", "POST"])
def supplies():
    d = db()
    if request.method == "POST":
        name = (request.form.get("name") or "").strip()
        if name:
            f = request.form
            cur = d.execute("""INSERT INTO supplies(name, category, part_number, compatible_with, quantity, reorder_level,
                               location, notes, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                            (name, f.get("category", "Other"), f.get("part_number", "").strip(),
                             f.get("compatible_with", "").strip(), to_int(f.get("quantity")), to_int(f.get("reorder_level")),
                             f.get("location", "").strip(), f.get("notes", "").strip(), now()))
            d.execute("INSERT INTO supply_log(supply_id, change, new_qty, reason, ts) VALUES (?, ?, ?, 'initial count', ?)",
                      (cur.lastrowid, to_int(f.get("quantity")), to_int(f.get("quantity")), now()))
            d.commit()
            flash(f"Added {name}.")
        return redirect(url_for("supplies"))
    cat = request.args.get("category", "")
    sql, args = "SELECT * FROM supplies", []
    if cat:
        sql += " WHERE category = ?"
        args.append(cat)
    if request.args.get("low"):
        sql += (" AND" if cat else " WHERE") + " quantity <= reorder_level"
    rows = d.execute(sql + " ORDER BY category, name", args).fetchall()
    return render_template("supplies.html", rows=rows, cat=cat, low=request.args.get("low"))


def to_int(v, default=0):
    try:
        return int(str(v).strip())
    except (TypeError, ValueError):
        return default


def adjust_supply(sid, delta=None, set_to=None, reason=""):
    d = db()
    s = d.execute("SELECT * FROM supplies WHERE id = ?", (sid,)).fetchone() or abort(404)
    new = set_to if set_to is not None else max(0, s["quantity"] + delta)
    if new == s["quantity"]:
        return s, new
    d.execute("UPDATE supplies SET quantity = ?, updated_at = ? WHERE id = ?", (new, now(), sid))
    d.execute("INSERT INTO supply_log(supply_id, change, new_qty, reason, ts) VALUES (?, ?, ?, ?, ?)",
              (sid, new - s["quantity"], new, reason, now()))
    return s, new


@app.route("/supplies/<int:sid>/adjust", methods=["POST"])
def supply_adjust(sid):
    f = request.form
    if f.get("set") not in (None, ""):
        s, new = adjust_supply(sid, set_to=max(0, to_int(f.get("set"))), reason=f.get("reason") or "count")
    else:
        s, new = adjust_supply(sid, delta=to_int(f.get("delta")), reason=f.get("reason", ""))
    db().commit()
    flash(f"{s['name']}: {new}")
    back = f.get("back") or url_for("supplies")
    return redirect(back if back.startswith("/") else url_for("supplies"))


@app.route("/supplies/<int:sid>", methods=["GET", "POST"])
def supply_edit(sid):
    d = db()
    s = d.execute("SELECT * FROM supplies WHERE id = ?", (sid,)).fetchone() or abort(404)
    if request.method == "POST":
        f = request.form
        if f.get("delete"):
            d.execute("DELETE FROM supply_log WHERE supply_id = ?", (sid,))
            d.execute("DELETE FROM supplies WHERE id = ?", (sid,))
            d.commit()
            flash(f"Deleted {s['name']}.")
            return redirect(url_for("supplies"))
        d.execute("""UPDATE supplies SET name = ?, category = ?, part_number = ?, compatible_with = ?, reorder_level = ?,
                     location = ?, notes = ?, updated_at = ? WHERE id = ?""",
                  (f.get("name", s["name"]).strip() or s["name"], f.get("category", "Other"), f.get("part_number", "").strip(),
                   f.get("compatible_with", "").strip(), to_int(f.get("reorder_level")), f.get("location", "").strip(),
                   f.get("notes", "").strip(), now(), sid))
        d.commit()
        flash("Saved.")
        return redirect(url_for("supply_edit", sid=sid))
    hist = d.execute("SELECT * FROM supply_log WHERE supply_id = ? ORDER BY id DESC LIMIT 50", (sid,)).fetchall()
    return render_template("supply.html", s=s, hist=hist)


@app.route("/s/<int:sid>")
def supply_quick(sid):
    s = db().execute("SELECT * FROM supplies WHERE id = ?", (sid,)).fetchone() or abort(404)
    return render_template("supply_quick.html", s=s)


@app.route("/supplies/count", methods=["GET", "POST"])
def supply_count():
    d = db()
    if request.method == "POST":
        changed = 0
        for key, val in request.form.items():
            if key.startswith("qty_") and val.strip() != "":
                s, new = adjust_supply(int(key[4:]), set_to=max(0, to_int(val)), reason="stock count")
                changed += new != s["quantity"]
        d.commit()
        flash(f"Count saved. {changed} item(s) changed.")
        return redirect(url_for("supplies"))
    rows = d.execute("SELECT * FROM supplies ORDER BY location, category, name").fetchall()
    return render_template("supply_count.html", rows=rows)


# ---------------------------------------------------------------- import / export / settings
def csv_response(name, header, rows):
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(header)
    w.writerows(rows)
    return Response(buf.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": f"attachment; filename={name}"})


@app.route("/export/assets.csv")
def export_assets():
    rows = db().execute("""SELECT a.*, p.name AS person_name, p.email AS person_email FROM assets a
                           LEFT JOIN people p ON p.id = a.person_id ORDER BY a.tag""").fetchall()
    header = ASSET_COLUMNS + ["assigned_to", "assigned_email"] + ALL_SPEC_KEYS + ["other_specs", "qr_link"]
    out = []
    for r in rows:
        sp = specs_of(r)
        extra = "; ".join(f"{k}: {v}" for k, v in sp.items() if k not in ALL_SPEC_KEYS)
        out.append([r[c] for c in ASSET_COLUMNS] + [r["person_name"] or "", r["person_email"] or ""]
                   + [sp.get(k, "") for k in ALL_SPEC_KEYS] + [extra, asset_url(r["tag"])])
    return csv_response(f"assets-{datetime.date.today()}.csv", header, out)


@app.route("/export/supplies.csv")
def export_supplies():
    rows = db().execute("SELECT * FROM supplies ORDER BY category, name").fetchall()
    cols = ["name", "category", "part_number", "compatible_with", "quantity", "reorder_level", "location", "notes", "updated_at"]
    return csv_response(f"supplies-{datetime.date.today()}.csv", cols, [[r[c] for c in cols] for r in rows])


@app.route("/import", methods=["GET", "POST"])
def import_page():
    if request.method == "POST":
        f = request.files.get("file")
        kind = request.form.get("kind", "assets")
        if not f:
            flash("Choose a CSV file.")
            return redirect(url_for("import_page"))
        text = f.read().decode("utf-8-sig", errors="replace")
        reader = csv.DictReader(io.StringIO(text))
        reader.fieldnames = [h.strip().lower().replace(" ", "_") for h in (reader.fieldnames or [])]
        added = updated = 0
        d = db()
        for row in reader:
            row = {k: (v or "").strip() for k, v in row.items() if k}
            if kind == "supplies":
                if not row.get("name"):
                    continue
                d.execute("""INSERT INTO supplies(name, category, part_number, compatible_with, quantity, reorder_level,
                             location, notes, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                          (row["name"], row.get("category") or "Other", row.get("part_number", ""), row.get("compatible_with", ""),
                           to_int(row.get("quantity")), to_int(row.get("reorder_level")), row.get("location", ""),
                           row.get("notes", ""), now()))
                added += 1
                continue
            a_new, a_upd = import_asset_row(d, row)
            added += a_new
            updated += a_upd
        d.commit()
        flash(f"Import done: {added} added, {updated} updated.")
        return redirect(url_for("assets") if kind == "assets" else url_for("supplies"))
    return render_template("import.html", cols=ASSET_COLUMNS + ["assigned_to"] + ALL_SPEC_KEYS)


def import_asset_row(d, row):
    data = {c: row.get(c, "") for c in ASSET_COLUMNS}
    if not (data["serial"] or data["tag"] or data["model"]):
        return 0, 0
    data["category"] = data["category"] if data["category"] in CATEGORIES else "Other"
    data["status"] = data["status"] if data["status"] in STATUSES else "In Stock"
    specs = {k: row[k] for k in ALL_SPEC_KEYS if row.get(k)}
    pid = None
    if row.get("assigned_to"):
        pid = resolve_person({"new_person": row["assigned_to"], "new_email": row.get("assigned_email", "")})
        data["status"] = "Assigned"
    existing = None
    if data["tag"]:
        existing = d.execute("SELECT * FROM assets WHERE tag = ?", (data["tag"],)).fetchone()
    if not existing and data["serial"]:
        existing = d.execute("SELECT * FROM assets WHERE serial = ? COLLATE NOCASE", (data["serial"],)).fetchone()
    if existing:
        merged_specs = specs_of(existing)
        merged_specs.update(specs)
        upd = {k: v for k, v in data.items() if v and k != "tag"}
        sets = ", ".join(f"{k} = ?" for k in upd)
        d.execute(f"UPDATE assets SET {sets + ', ' if sets else ''}specs = ?, person_id = COALESCE(?, person_id), "
                  f"updated_at = ? WHERE id = ?", [*upd.values(), json.dumps(merged_specs), pid, now(), existing["id"]])
        log(existing["id"], "Updated by import", pid)
        return 0, 1
    data["tag"] = data["tag"] or next_tag()
    cols = list(data)
    d.execute(f"""INSERT INTO assets({', '.join(cols)}, specs, person_id, created_at, updated_at)
                  VALUES ({', '.join('?' * len(cols))}, ?, ?, ?, ?)""",
              [*data.values(), json.dumps(specs), pid, now(), now()])
    aid = d.execute("SELECT id FROM assets WHERE tag = ?", (data["tag"],)).fetchone()["id"]
    log(aid, "Created by import", pid)
    return 1, 0


@app.route("/settings", methods=["GET", "POST"])
def settings_page():
    if request.method == "POST":
        f = request.form
        for k in ("org_name", "tag_prefix", "base_url"):
            set_setting(k, f.get(k, "").strip())
        if f.get("anthropic_api_key", "").strip():
            set_setting("anthropic_api_key", f["anthropic_api_key"].strip())
        if f.get("clear_key"):
            set_setting("anthropic_api_key", "")
        if f.get("app_password_new") is not None and f.get("set_password"):
            set_setting("app_password", f.get("app_password_new", ""))
            session["ok"] = True
        if f.get("new_token"):
            set_setting("api_token", secrets.token_urlsafe(24))
        db().commit()
        flash("Settings saved.")
        return redirect(url_for("settings_page"))
    return render_template("settings.html", s={k: setting(k) for k in ("org_name", "tag_prefix", "base_url", "api_token")},
                           detected=f"http://{lan_ip()}:{PORT}", qr_base=qr_base(),
                           key_set=bool(ai_key()), key_from_env=bool(os.environ.get("ANTHROPIC_API_KEY")),
                           pw_env=bool(os.environ.get("APP_PASSWORD")), pw_set=bool(app_password()))


@app.route("/collector/collect_specs.ps1")
def collector_script():
    with open(os.path.join(BASE, "collect_specs.ps1"), encoding="utf-8") as f:
        script = f.read()
    script = script.replace("__SERVER__", qr_base()).replace("__TOKEN__", setting("api_token"))
    return Response(script, mimetype="text/plain",
                    headers={"Content-Disposition": "attachment; filename=collect_specs.ps1"})


def secret_key():
    path = os.path.join(DATA, ".secret_key")
    if not os.path.exists(path):
        with open(path, "w") as f:
            f.write(secrets.token_hex(32))
    with open(path) as f:
        return f.read().strip()


os.makedirs(DATA, exist_ok=True)
init_db()
app.secret_key = secret_key()
app.permanent_session_lifetime = datetime.timedelta(days=30)

if __name__ == "__main__":
    print("\n  Tech Inventory is running.")
    print(f"  On this PC:      http://localhost:{PORT}")
    print(f"  On your phone:   http://{lan_ip()}:{PORT}   (same Wi-Fi / network)\n")
    try:
        from waitress import serve  # sturdier server, works on Windows
        serve(app, host="0.0.0.0", port=PORT)
    except ImportError:
        app.run(host="0.0.0.0", port=PORT)
