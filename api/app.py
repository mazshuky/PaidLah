"""PaidLah — paid event sign-up management for Malaysian university clubs.

Flask + SQLite (local) or Turso/libSQL (hosted, serverless-persistent).
Server-rendered, mobile-first, bilingual (EN/MS).
"""
from __future__ import annotations

import csv
import io
import os
import re
import secrets
import sqlite3
from datetime import date, datetime
from functools import wraps
from io import BytesIO

from flask import (Flask, abort, flash, g, redirect, render_template, request,
                   send_file, session, url_for)

import ocr
from translations import t

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("PAIDLAH_DB") or os.path.join(BASE_DIR, "paidlah.db")
UPLOAD_DIR = os.environ.get("PAIDLAH_UPLOADS") or os.path.join(BASE_DIR, "uploads")
MAX_UPLOAD_BYTES = int(os.environ.get("PAIDLAH_MAX_UPLOAD") or 8 * 1024 * 1024)  # 8 MB

# hosted database (Turso/libSQL over HTTPS) — set both to switch off local SQLite
TURSO_URL = os.environ.get("TURSO_DATABASE_URL")
TURSO_TOKEN = os.environ.get("TURSO_AUTH_TOKEN")
DB_IS_REMOTE = bool(TURSO_URL and TURSO_TOKEN)

app = Flask(__name__)


def _secret_key() -> str:
    """Stable session secret: PAIDLAH_SECRET env var (set on Vercel), else a
    key persisted to disk so restarts/cold-starts keep committee sessions
    logged in instead of demanding the passcode again."""
    env = os.environ.get("PAIDLAH_SECRET")
    if env:
        return env
    import tempfile
    key_path = os.path.join(tempfile.gettempdir(), "paidlah_secret_key")
    try:
        if os.path.exists(key_path):
            with open(key_path, "r", encoding="utf-8") as f:
                key = f.read().strip()
            if key:
                return key
        key = secrets.token_hex(32)
        with open(key_path, "w", encoding="utf-8") as f:
            f.write(key)
        return key
    except OSError:
        return secrets.token_hex(32)  # unwritable /tmp — session resets only


app.secret_key = _secret_key()
app.config["MAX_CONTENT_LENGTH"] = MAX_UPLOAD_BYTES + 1024 * 1024

ALLOWED_IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp"}


# --- database ---------------------------------------------------------------

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code TEXT UNIQUE NOT NULL,
    name TEXT NOT NULL,
    date TEXT,
    time TEXT,
    venue TEXT,
    fee REAL NOT NULL DEFAULT 0,
    passcode TEXT NOT NULL,
    qr_path TEXT,
    expected_recipient TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS signups (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id INTEGER NOT NULL REFERENCES events(id),
    name TEXT NOT NULL,
    matric TEXT NOT NULL,
    phone TEXT NOT NULL,
    receipt_path TEXT,
    receipt_hash TEXT,
    receipt_phash TEXT,
    ocr_amount REAL,
    ocr_reference TEXT,
    ocr_datetime TEXT,
    ocr_recipient TEXT,
    ocr_account TEXT,
    ocr_format TEXT,
    ocr_raw_text TEXT,
    status TEXT NOT NULL DEFAULT 'pending',
    note TEXT,
    refund_amount REAL,
    refunded_at TEXT,
    created_at TEXT NOT NULL,
    token TEXT,
    UNIQUE(event_id, matric)
);
CREATE INDEX IF NOT EXISTS idx_signups_event ON signups(event_id);
CREATE INDEX IF NOT EXISTS idx_signups_ref ON signups(event_id, ocr_reference);
CREATE INDEX IF NOT EXISTS idx_signups_phash ON signups(event_id, receipt_phash);
CREATE TABLE IF NOT EXISTS receipt_blobs (
    fname TEXT PRIMARY KEY,
    data BLOB NOT NULL,
    created_at TEXT NOT NULL
);
"""

# migrations for databases created before these columns existed
_MIGRATIONS = [
    ("events", "expected_recipient", "ALTER TABLE events ADD COLUMN expected_recipient TEXT"),
    ("events", "time", "ALTER TABLE events ADD COLUMN time TEXT"),
    ("events", "venue", "ALTER TABLE events ADD COLUMN venue TEXT"),
    ("signups", "receipt_phash", "ALTER TABLE signups ADD COLUMN receipt_phash TEXT"),
    ("signups", "ocr_account", "ALTER TABLE signups ADD COLUMN ocr_account TEXT"),
    ("signups", "ocr_format", "ALTER TABLE signups ADD COLUMN ocr_format TEXT"),
    ("signups", "refund_amount", "ALTER TABLE signups ADD COLUMN refund_amount REAL"),
    ("signups", "refunded_at", "ALTER TABLE signups ADD COLUMN refunded_at TEXT"),
]


class _DictCursorRow:
    """sqlite3.Row-alike built from a tuple + column names, so the app's
    row["key"] pattern works identically on the turso driver. (Plain class —
    subclassing sqlite3.Row breaks: its C constructor needs a real cursor.)"""

    def __init__(self, columns, values):
        self._columns = list(columns)
        self._values = tuple(values)

    def keys(self):
        return self._columns

    def __getitem__(self, key):
        if isinstance(key, str):
            return self._values[self._columns.index(key)]
        return self._values[key]

    def __len__(self):
        return len(self._values)

    def __iter__(self):
        return iter(self._values)

    def __repr__(self):
        return repr(self._values)


class _DictCursor:
    """Wraps a DB-API cursor so fetchone/fetchall return _DictCursorRow."""

    def __init__(self, cur):
        self._cur = cur

    def _wrap(self, row):
        if row is None:
            return None
        cols = [d[0] for d in (self._cur.description or [])]
        return _DictCursorRow(cols, row)

    def execute(self, sql, params=()):
        self._cur.execute(sql, params)
        return self

    def executemany(self, sql, seq):
        self._cur.executemany(sql, seq)
        return self

    @property
    def lastrowid(self):
        return self._cur.lastrowid

    @property
    def rowcount(self):
        return self._cur.rowcount

    @property
    def description(self):
        return self._cur.description

    def fetchone(self):
        return self._wrap(self._cur.fetchone())

    def fetchall(self):
        return [self._wrap(r) for r in self._cur.fetchall()]

    def __iter__(self):
        while True:
            row = self.fetchone()
            if row is None:
                return
            yield row


class _TursoConnection:
    """Wraps a turso connection: execute() returns a _DictCursor so the
    whole app can keep using row["name"]; commit/rollback/close pass
    through. Holds the connection open (HTTP session) across requests."""

    def __init__(self, conn):
        self._conn = conn
        self._app_persistent = True

    def execute(self, sql, params=()):
        try:
            return _DictCursor(self._conn.cursor()).execute(sql, params or ())
        except Exception as e:
            # Hrana stream expired mid-request: reconnect once and retry
            if "stream not found" not in str(e).lower():
                raise
            import turso_serverless as ts
            self._conn = ts.connect(TURSO_URL, auth_token=TURSO_TOKEN)
            return _DictCursor(self._conn.cursor()).execute(sql, params or ())

    def executescript(self, script):
        for stmt in [s.strip() for s in script.split(";") if s.strip()]:
            self._conn.cursor().execute(stmt)
        return self

    def commit(self):
        self._conn.commit()

    def rollback(self):
        try:
            self._conn.rollback()
        except Exception:
            pass

    def close(self):
        try:
            self._conn.close()
        except Exception:
            pass


# one shared remote connection per process (HTTP session reuse). The Hrana
# stream underneath can expire while a serverless instance idles — detected
# and reconnected lazily by get_db().
_remote_conn = None


def _new_remote_conn():
    import turso_serverless as ts
    conn = _TursoConnection(ts.connect(TURSO_URL, auth_token=TURSO_TOKEN))
    _init_schema(conn)
    return conn


def _remote_conn_is_dead(db) -> bool:
    """True when the underlying Hrana stream has expired (serverless idle
    recycling). Probed with a trivial query."""
    try:
        db.execute("SELECT 1").fetchone()
        return False
    except Exception:
        return True


def get_db():
    """Connection factory: local SQLite by default, Turso/libSQL when
    TURSO_DATABASE_URL + TURSO_AUTH_TOKEN are set. Both expose the same
    execute/commit/rollback surface used by the app."""
    if "db" not in g:
        if DB_IS_REMOTE:
            global _remote_conn
            if _remote_conn is None or _remote_conn_is_dead(_remote_conn):
                try:
                    _remote_conn.close()
                except Exception:
                    pass
                _remote_conn = _new_remote_conn()
            g.db = _remote_conn
        else:
            g.db = sqlite3.connect(DB_PATH)
            g.db.row_factory = sqlite3.Row
            _init_schema(g.db)
    return g.db


def _table_columns(db, table: str) -> set:
    """Column names for a table, portable across sqlite3 and libsql."""
    try:
        rows = db.execute(f"PRAGMA table_info({table})").fetchall()
    except Exception:
        rows = []
    cols = set()
    for r in rows:
        # sqlite3.Row (name key) and turso Row (indexable) both work:
        try:
            cols.add(r["name"])
        except (IndexError, KeyError, TypeError):
            cols.add(r[1])
    return cols


def _init_schema(db):
    """Create tables (if missing) and apply column migrations once."""
    for stmt in [s.strip() for s in SCHEMA.split(";") if s.strip()]:
        db.execute(stmt)
    for table, column, ddl in _MIGRATIONS:
        if column not in _table_columns(db, table):
            db.execute(ddl)
    db.commit()


@app.teardown_appcontext
def close_db(_exc):
    db = g.pop("db", None)
    if db is not None and not getattr(db, "_app_persistent", False):
        try:
            db.close()
        except Exception:
            pass


# --- helpers ----------------------------------------------------------------

def now_iso() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def gen_code() -> str:
    import string
    # unambiguous alphabet (no 0/O/1/I/l)
    alphabet = "23456789abcdefghjkmnpqrstuvwxyz"
    return "".join(secrets.choice(alphabet) for _ in range(8))


def gen_passcode() -> str:
    return str(secrets.randbelow(9000) + 1000)


def fmt_rm(amount: float | None) -> str:
    if amount is None:
        return "—"
    return f"RM {amount:,.2f}"


def save_image(data: bytes, prefix: str) -> str:
    """Persist an image; returns the logical filename. Local mode writes to
    UPLOAD_DIR; remote (Turso) mode stores the bytes in receipt_blobs so
    images survive cold-starts alongside the metadata."""
    from PIL import Image
    img = Image.open(io.BytesIO(data))
    # downscale huge screenshots, keep quality for readability
    if img.width > 1600:
        ratio = 1600 / img.width
        img = img.resize((1600, int(img.height * ratio)))
    img = img.convert("RGB")
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=85)
    jpeg = buf.getvalue()

    fname = f"{prefix}_{secrets.token_hex(6)}.jpg"
    if DB_IS_REMOTE:
        db = get_db()
        db.execute("INSERT INTO receipt_blobs (fname, data, created_at) VALUES (?,?,?)",
                   (fname, jpeg, now_iso()))
        db.commit()
    else:
        os.makedirs(UPLOAD_DIR, exist_ok=True)
        with open(os.path.join(UPLOAD_DIR, fname), "wb") as f:
            f.write(jpeg)
    return fname




def delete_image(fname):
    """Remove an image from the active store (file or blob); best effort."""
    if not fname:
        return
    if DB_IS_REMOTE:
        db = get_db()
        db.execute("DELETE FROM receipt_blobs WHERE fname = ?", (fname,))
        db.commit()
    else:
        try:
            os.remove(os.path.join(UPLOAD_DIR, fname))
        except OSError:
            pass



def get_event_or_404(code: str):
    db = get_db()
    ev = db.execute("SELECT * FROM events WHERE code = ?", (code,)).fetchone()
    if not ev:
        abort(404)
    return ev


def lang_of() -> str:
    try:
        return session.get("lang", "en")
    except RuntimeError:  # outside request context (tests, scripts)
        return "en"


@app.template_filter("rm")
def rm_filter(v):
    return fmt_rm(v)


@app.template_filter("dmy")
def dmy_filter(s):
    if not s:
        return "—"
    try:
        return datetime.strptime(str(s)[:10], "%Y-%m-%d").strftime("%d %b %Y")
    except ValueError:
        return s


@app.template_filter("time_hm")
def time_hm_filter(s):
    """'21:04' / '9:30:00' → '9:04 PM'-style 12h display, Malay-safe."""
    if not s:
        return ""
    m = re.match(r"^(\d{1,2}):(\d{2})", str(s))
    if not m:
        return str(s)
    hh, mm = int(m.group(1)), m.group(2)
    suffix = ""
    if lang_of() == "en":
        suffix = " AM" if hh < 12 else " PM"
        hh = hh % 12 or 12
        return f"{hh}:{mm}{suffix}"
    return f"{hh:02d}:{mm}"


@app.context_processor
def inject_globals():
    return {"t": t, "lang": lang_of(), "fmt_rm": fmt_rm, "app_name": "PaidLah"}


def toggle_lang_url():
    target = "ms" if lang_of() == "en" else "en"
    args = dict(request.args)
    args["lang"] = target
    return request.path + "?" + "&".join(f"{k}={v}" for k, v in args.items())


app.jinja_env.globals["toggle_lang_url"] = toggle_lang_url


@app.before_request
def persist_lang():
    lang = request.args.get("lang")
    if lang in ("en", "ms"):
        session["lang"] = lang


def flash_t(key, category="info", **fmt):
    flash(t(key, lang_of(), **fmt), category)


# --- matching engine ---------------------------------------------------------

# dHash distance below which two receipts count as "the same screenshot"
# (16x16 dHash → max distance 256; re-encodes of the same image score < 10,
# genuinely different receipts score far higher — calibrated empirically).
_SIMILAR_HASH_MAX = 10
# a receipt dated this many days before sign-up looks reused/stale
_STALE_DAYS = 90


def _norm_name(s: str) -> str:
    return re.sub(r"[^a-z0-9 ]", "", (s or "").lower()).strip()


def _name_similarity(a: str, b: str) -> float:
    """Token-overlap similarity in [0,1] between two names, OCR-tolerant."""
    from difflib import SequenceMatcher
    na, nb = _norm_name(a), _norm_name(b)
    if not na or not nb:
        return 0.0
    ta, tb = set(na.split()), set(nb.split())
    if not ta or not tb:
        return 0.0
    overlap = len(ta & tb)
    if overlap:
        return overlap / max(len(ta), len(tb))
    # no shared word: fall back to best pairwise token ratio
    return max((SequenceMatcher(None, x, y).ratio()
                for x in ta for y in tb), default=0.0)


def classify_signup(db: sqlite3.Connection, signup: sqlite3.Row, event: sqlite3.Row) -> tuple[str, str | None]:
    """Return (status, note) for a signup based on its receipt OCR data.
    Only recomputes 'pending'/'mismatch'; committee decisions stick.

    Statuses: pending | paid | partial | overpaid | mismatch | refunded
              | approved | rejected (committee decisions stick)"""
    if signup["status"] in ("approved", "rejected", "refunded"):
        return signup["status"], signup["note"]

    if not signup["receipt_path"]:
        return "pending", None

    reasons = []

    # --- fraud checks ---------------------------------------------------------

    # 1. exact duplicate image (same file bytes)
    if signup["receipt_hash"]:
        dup_img = db.execute(
            "SELECT name FROM signups WHERE event_id = ? AND receipt_hash = ? "
            "AND id != ? AND id < ? ORDER BY id LIMIT 1",
            (event["id"], signup["receipt_hash"], signup["id"], signup["id"])).fetchone()
        if dup_img:
            reasons.append(t("duplicate_image", lang_of(), name=dup_img["name"]))

    # 2. edited / re-used screenshot: perceptual hash close to an EARLIER
    #    receipt that is NOT byte-identical AND carries the same (or missing)
    #    reference number — same-bank receipts share layouts, so layout alone
    #    is not proof; matching refs mean it's the same underlying transfer.
    #    Only earlier sign-ups are compared so the original owner is protected.
    if signup["receipt_phash"]:
        others = db.execute(
            "SELECT name, receipt_phash, receipt_hash, ocr_reference FROM signups "
            "WHERE event_id = ? AND receipt_phash IS NOT NULL AND id != ? AND id < ?",
            (event["id"], signup["id"], signup["id"])).fetchall()
        my_ref = signup["ocr_reference"]
        for o in others:
            # skip the exact-duplicate pair; check #1 already reports it
            if signup["receipt_hash"] and o["receipt_hash"] == signup["receipt_hash"]:
                continue
            # different reference numbers = genuinely different transactions
            if my_ref and o["ocr_reference"] and my_ref != o["ocr_reference"]:
                continue
            dist = ocr.phash_distance(signup["receipt_phash"], o["receipt_phash"])
            if dist is not None and dist <= _SIMILAR_HASH_MAX:
                reasons.append(t("edited_receipt", lang_of(), name=o["name"]))
                break

    # 3. duplicate reference number
    if signup["ocr_reference"]:
        dup_ref = db.execute(
            "SELECT name FROM signups WHERE event_id = ? AND ocr_reference = ? "
            "AND id != ? AND id < ? ORDER BY id LIMIT 1",
            (event["id"], signup["ocr_reference"], signup["id"], signup["id"])).fetchone()
        if dup_ref:
            reasons.append(t("duplicate_ref", lang_of(), name=dup_ref["name"]))

    # 4. wrong recipient / account
    expected_name = (event["expected_recipient"] or "").strip()
    if expected_name:
        acc_expected = re.search(r"\d{10,16}", expected_name)
        if signup["ocr_recipient"]:
            # name is the primary signal when present (account entries often
            # name the bank, not the club)
            if _name_similarity(signup["ocr_recipient"], expected_name) < 0.5:
                reasons.append(t("wrong_recipient", lang_of(),
                                 got=signup["ocr_recipient"], want=expected_name))
        elif signup["ocr_account"] and acc_expected:
            # no name; compare account numbers digit-wise
            want_acc = acc_expected.group(0)
            got_acc = signup["ocr_account"]
            if want_acc not in got_acc and got_acc not in want_acc:
                reasons.append(t("wrong_account", lang_of(),
                                 got=got_acc, want=want_acc))
        # OCR found neither name nor account → can't verify, don't flag

    # 5. stale receipt date (paid long before the event was even created)
    if signup["ocr_datetime"]:
        try:
            paid = datetime.strptime(str(signup["ocr_datetime"])[:10], "%Y-%m-%d")
            created = datetime.strptime(str(event["created_at"])[:10], "%Y-%m-%d")
            if (created - paid).days > _STALE_DAYS:
                reasons.append(t("stale_receipt", lang_of(), when=str(signup["ocr_datetime"])[:10]))
        except ValueError:
            pass

    # --- amount checks --------------------------------------------------------

    amount = signup["ocr_amount"]
    fee = event["fee"]
    if amount is not None and fee > 0:
        diff = round(amount - fee, 2)
        if abs(diff) < 0.005:
            pass  # exact match
        elif diff < 0:
            return "partial", t("partial_payment", lang_of(),
                                got=f"{amount:.2f}", want=f"{fee:.2f}",
                                short=f"{fee - amount:.2f}")
        else:
            return "overpaid", t("overpaid", lang_of(),
                                 got=f"{amount:.2f}", want=f"{fee:.2f}",
                                 extra=f"{amount - fee:.2f}")

    if reasons:
        return "mismatch", "; ".join(reasons)
    if amount is not None:
        return "paid", None
    # receipt exists but OCR couldn't get a reliable amount → needs human eyes
    return "mismatch", t("unreadable", lang_of())


def refresh_signup(db, signup_id, event):
    row = db.execute("SELECT * FROM signups WHERE id = ?", (signup_id,)).fetchone()
    status, note = classify_signup(db, row, event)
    if status != row["status"] or note != row["note"]:
        db.execute("UPDATE signups SET status = ?, note = ? WHERE id = ?",
                   (status, note, signup_id))
        db.commit()


def committee_required(f):
    @wraps(f)
    def wrapper(code, *args, **kwargs):
        ev = get_event_or_404(code)
        if not session.get(f"auth_{ev['code']}"):
            return redirect(url_for("event_passcode", code=code))
        return f(ev, *args, **kwargs)
    return wrapper


# --- routes: home / create ---------------------------------------------------

@app.route("/")
def home():
    db = get_db()
    events = db.execute("SELECT * FROM events ORDER BY created_at DESC").fetchall()
    authed = {}
    for ev in events:
        authed[ev["code"]] = bool(session.get(f"auth_{ev['code']}"))
    return render_template("home.html", events=events, authed=authed)


@app.route("/create", methods=["GET", "POST"])
def create():
    if request.method == "POST":
        name = (request.form.get("name") or "").strip()
        ev_date = (request.form.get("date") or "").strip()
        try:
            fee = round(float(request.form.get("fee") or 0), 2)
        except ValueError:
            fee = 0.0
        passcode = (request.form.get("passcode") or "").strip()
        expected_recipient = (request.form.get("expected_recipient") or "").strip()
        ev_time = (request.form.get("time") or "").strip()      # HH:MM
        venue = (request.form.get("venue") or "").strip()[:200]
        # normalize time: accept H:MM, strip seconds if a browser sends them
        if ev_time:
            m = re.match(r"^(\d{1,2}):(\d{2})(?::\d{2})?$", ev_time)
            if m:
                ev_time = f"{int(m.group(1)):02d}:{m.group(2)}"
            else:
                ev_time = ""
        if not name:
            flash_t("event_not_found", "error")
            return redirect(url_for("create"))
        if not (passcode.isdigit() and len(passcode) == 4):
            flash("Passcode must be exactly 4 digits.", "error")
            return redirect(url_for("create"))

        qr_path = None
        qr = request.files.get("qr")
        if qr and qr.filename:
            data = qr.read()
            try:
                qr_path = save_image(data, "qr")
            except Exception:
                flash("Could not read that QR image.", "error")
                return redirect(url_for("create"))

        db = get_db()
        code = gen_code()
        while db.execute("SELECT 1 FROM events WHERE code = ?", (code,)).fetchone():
            code = gen_code()
        db.execute(
            "INSERT INTO events (code, name, date, time, venue, fee, passcode, qr_path, "
            "expected_recipient, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (code, name, ev_date or None, ev_time or None, venue or None, fee,
             passcode, qr_path, expected_recipient or None, now_iso()))
        db.commit()
        session[f"auth_{code}"] = True  # creator is committee
        return redirect(url_for("dashboard", code=code))
    return render_template("create.html")


# --- routes: passcode / dashboard ---------------------------------------------

@app.route("/e/<code>", methods=["GET", "POST"])
def event_passcode(code):
    ev = get_event_or_404(code)
    if session.get(f"auth_{ev['code']}"):
        return redirect(url_for("dashboard", code=code))
    if request.method == "POST":
        pc = (request.form.get("passcode") or "").strip()
        if secrets.compare_digest(pc, ev["passcode"]):
            session[f"auth_{ev['code']}"] = True
            return redirect(url_for("dashboard", code=code))
        flash_t("wrong_passcode", "error")
        return redirect(url_for("event_passcode", code=code))
    return render_template("passcode.html", ev=ev)


@app.route("/e/<code>/dashboard")
@committee_required
def dashboard(ev):
    db = get_db()
    signups = db.execute(
        "SELECT * FROM signups WHERE event_id = ? ORDER BY id DESC", (ev["id"],)).fetchall()
    # re-run auto-matching for anything the committee hasn't decided on
    for s in signups:
        status, note = classify_signup(db, s, ev)
        if status != s["status"] or note != s["note"]:
            db.execute("UPDATE signups SET status=?, note=? WHERE id=?", (status, note, s["id"]))
    db.commit()
    signups = db.execute(
        "SELECT * FROM signups WHERE event_id = ? ORDER BY id DESC", (ev["id"],)).fetchall()
    stats = {
        "total": len(signups),
        "paid": sum(1 for s in signups if s["status"] in ("paid", "approved")),
        "pending": sum(1 for s in signups if s["status"] == "pending"),
        "partial": sum(1 for s in signups if s["status"] == "partial"),
        "overpaid": sum(1 for s in signups if s["status"] == "overpaid"),
        "mismatch": sum(1 for s in signups if s["status"] == "mismatch"),
        "rejected": sum(1 for s in signups if s["status"] == "rejected"),
        "refunded": sum(1 for s in signups if s["status"] == "refunded"),
        "collected": sum((s["ocr_amount"] if s["ocr_amount"] is not None else ev["fee"])
                         for s in signups if s["status"] in ("paid", "approved")),
        "refunded_total": sum(s["refund_amount"] or 0 for s in signups
                              if s["status"] == "refunded"),
    }
    filter_status = request.args.get("status")
    if filter_status in ("pending", "mismatch", "paid", "approved", "rejected",
                         "partial", "overpaid", "refunded"):
        signups = [s for s in signups if s["status"] == filter_status]
    base = request.host_url.rstrip("/") + url_for("signup", code=ev["code"])
    qr_svg = None
    try:
        import segno
        import base64
        buf = BytesIO()
        segno.make(base, error="m").save(buf, kind="svg", scale=6, border=2)
        qr_svg = base64.b64encode(buf.getvalue()).decode()
    except Exception:
        pass
    return render_template("dashboard.html", ev=ev, signups=signups, stats=stats,
                           filter_status=filter_status, base_url=base, qr_svg=qr_svg)


@app.route("/e/<code>/receipt/<int:sid>")
@committee_required
def receipt_view(ev, sid):
    db = get_db()
    s = db.execute("SELECT * FROM signups WHERE id = ? AND event_id = ?",
                   (sid, ev["id"])).fetchone()
    if not s:
        abort(404)
    return render_template("receipt.html", ev=ev, s=s)


@app.route("/e/<code>/decide/<int:sid>/<action>")
@committee_required
def decide(ev, sid, action):
    if action not in ("approve", "reject", "refund"):
        abort(400)
    db = get_db()
    if action == "refund":
        s = db.execute("SELECT * FROM signups WHERE id = ? AND event_id = ?",
                       (sid, ev["id"])).fetchone()
        if not s:
            abort(404)
        if s["status"] != "refunded":
            db.execute(
                "UPDATE signups SET status = 'refunded', "
                "refund_amount = COALESCE(?, ocr_amount, ?), refunded_at = ? "
                "WHERE id = ? AND event_id = ?",
                (s["ocr_amount"], ev["fee"], now_iso(), sid, ev["id"]))
            db.commit()
        flash(t("refunded_flash", lang_of(), name=s["name"]), "success")
    else:
        status = "approved" if action == "approve" else "rejected"
        db.execute("UPDATE signups SET status = ?, note = NULL WHERE id = ? AND event_id = ?",
                   (status, sid, ev["id"]))
        db.commit()
        flash(f"{t('approved' if status == 'approved' else 'rejected', lang_of())}.", "success")
    return redirect(request.referrer or url_for("dashboard", code=ev["code"]))


@app.route("/e/<code>/reset/<int:sid>")
@committee_required
def reset_decision(ev, sid):
    db = get_db()
    db.execute(
        "UPDATE signups SET status = 'pending', note = NULL, refund_amount = NULL, "
        "refunded_at = NULL WHERE id = ? AND event_id = ?",
        (sid, ev["id"]))
    db.commit()
    refresh_signup(db, sid, ev)
    return redirect(request.referrer or url_for("dashboard", code=ev["code"]))


@app.route("/e/<code>/export.csv")
@committee_required
def export_csv(ev):
    db = get_db()
    signups = db.execute(
        "SELECT * FROM signups WHERE event_id = ? ORDER BY id", (ev["id"],)).fetchall()
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow([f"# event: {ev['name']}",
                f"date: {ev['date'] or ''}",
                f"time: {ev['time'] or ''}",
                f"venue: {ev['venue'] or ''}",
                f"fee: {ev['fee']:.2f}"])
    w.writerow(["name", "matric", "phone", "status", "amount_read", "reference",
                "receipt_time", "receipt_format", "recipient_read", "account_read",
                "refund_amount", "note", "signed_up_at"])
    for s in signups:
        w.writerow([s["name"], s["matric"], s["phone"], s["status"],
                    f"{s['ocr_amount']:.2f}" if s["ocr_amount"] is not None else "",
                    s["ocr_reference"] or "", s["ocr_datetime"] or "",
                    s["ocr_format"] or "", s["ocr_recipient"] or "",
                    s["ocr_account"] or "",
                    f"{s['refund_amount']:.2f}" if s["refund_amount"] is not None else "",
                    s["note"] or "", s["created_at"]])
    data = out.getvalue().encode("utf-8-sig")  # BOM so Excel opens UTF-8 properly
    return send_file(io.BytesIO(data), as_attachment=True, download_name=f"paidlah_{ev['code']}.csv",
                     mimetype="text/csv")


@app.route("/e/<code>/report")
@committee_required
def report(ev):
    """Auto-generated financial report: summary figures, status breakdown,
    and a per-person ledger. Printable to PDF straight from the browser."""
    db = get_db()
    signups = db.execute(
        "SELECT * FROM signups WHERE event_id = ? ORDER BY id", (ev["id"],)).fetchall()
    # re-classify so the report reflects current auto-matching
    for s in signups:
        status, note = classify_signup(db, s, ev)
        if status != s["status"] or note != s["note"]:
            db.execute("UPDATE signups SET status=?, note=? WHERE id=?", (status, note, s["id"]))
    db.commit()
    signups = db.execute(
        "SELECT * FROM signups WHERE event_id = ? ORDER BY id", (ev["id"],)).fetchall()

    fee = ev["fee"] or 0
    confirmed = [s for s in signups if s["status"] in ("paid", "approved")]
    refunded = [s for s in signups if s["status"] == "refunded"]
    partials = [s for s in signups if s["status"] == "partial"]
    pending = [s for s in signups if s["status"] == "pending"]
    issues = [s for s in signups if s["status"] in ("mismatch", "rejected")]

    def amt(s):
        return s["ocr_amount"] if s["ocr_amount"] is not None else fee

    total_collected = sum(amt(s) for s in confirmed)
    total_refunded = sum(s["refund_amount"] or amt(s) for s in refunded)
    # money received but not counted as confirmed income (overpayments,
    # rejected / mismatched transfers still sitting in the account)
    outstanding = sum(amt(s) for s in partials) + sum(amt(s) for s in issues)
    net = total_collected - total_refunded
    expected = fee * len(signups)
    by_format = {}
    for s in signups:
        if s["receipt_path"] and s["ocr_format"]:
            by_format[s["ocr_format"]] = by_format.get(s["ocr_format"], 0) + 1

    summary = {
        "total_signups": len(signups),
        "confirmed": len(confirmed),
        "partial": len(partials),
        "pending": len(pending),
        "issues": len(issues),
        "refunded": len(refunded),
        "fee": fee,
        "expected": expected,
        "total_collected": total_collected,
        "total_refunded": total_refunded,
        "outstanding": outstanding,
        "net": net,
    }
    return render_template("report.html", ev=ev, signups=signups, summary=summary,
                           by_format=by_format, generated_at=now_iso())


@app.route("/e/<code>/settings", methods=["GET", "POST"])
@committee_required
def settings(ev):
    db = get_db()
    if request.method == "POST":
        action = request.form.get("action")
        if action == "rename":
            db.execute("UPDATE events SET name = ? WHERE id = ?",
                       ((request.form.get("name") or "").strip() or ev["name"], ev["id"]))
        elif action == "delete":
            # typed confirmation: the event code (case-insensitive) or DELETE
            confirm = (request.form.get("confirm") or "").strip().upper()
            if confirm not in (ev["code"].upper(), "DELETE"):
                flash_t("delete_confirm_mismatch", "error")
                return redirect(url_for("settings", code=ev["code"]))
            for s in db.execute("SELECT receipt_path FROM signups WHERE event_id = ?",
                                (ev["id"],)).fetchall():
                if s["receipt_path"]:
                    delete_image(s["receipt_path"])
            db.execute("DELETE FROM signups WHERE event_id = ?", (ev["id"],))
            db.execute("DELETE FROM events WHERE id = ?", (ev["id"],))
            if ev["qr_path"]:
                delete_image(ev["qr_path"])
            db.commit()
            session.pop(f"auth_{ev['code']}", None)
            flash_t("event_deleted", "success")
            return redirect(url_for("home"))
        db.commit()
        return redirect(url_for("settings", code=ev["code"]))
    signup_count = db.execute("SELECT COUNT(*) FROM signups WHERE event_id = ?",
                              (ev["id"],)).fetchone()[0]
    return render_template("settings.html", ev=ev, signup_count=signup_count)


# --- routes: member sign-up ---------------------------------------------------

@app.route("/s/<code>", methods=["GET", "POST"])
def signup(code):
    ev = get_event_or_404(code)
    db = get_db()
    if request.method == "POST":
        name = (request.form.get("name") or "").strip()
        matric = (request.form.get("matric") or "").strip()
        phone = (request.form.get("phone") or "").strip()
        if not (name and matric and phone):
            flash("Please fill in all fields. / Sila lengkapkan semua medan.", "error")
            return redirect(url_for("signup", code=code))
        if db.execute("SELECT 1 FROM signups WHERE event_id = ? AND matric = ?",
                      (ev["id"], matric)).fetchone():
            flash_t("signup_exists", "error")
            return redirect(url_for("signup", code=code))
        token = secrets.token_urlsafe(10)
        receipt = request.files.get("receipt")
        receipt_path = None
        ocr_data = {}
        if receipt and receipt.filename:
            data = receipt.read()
            if len(data) > MAX_UPLOAD_BYTES:
                flash("Receipt image too large (max 8 MB).", "error")
                return redirect(url_for("signup", code=code))
            try:
                receipt_path = save_image(data, "rc")
                ocr_data = ocr.process_receipt(data)
            except Exception:
                flash("Could not read that image. Try a screenshot (JPG/PNG).", "error")
                return redirect(url_for("signup", code=code))
        cur = db.execute(
            "INSERT INTO signups (event_id, name, matric, phone, receipt_path, receipt_hash, "
            "receipt_phash, ocr_amount, ocr_reference, ocr_datetime, ocr_recipient, "
            "ocr_account, ocr_format, ocr_raw_text, status, note, created_at, token) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (ev["id"], name, matric, phone, receipt_path, ocr_data.get("hash"),
             ocr_data.get("phash"), ocr_data.get("amount"), ocr_data.get("reference"),
             ocr_data.get("datetime"), ocr_data.get("recipient"),
             ocr_data.get("account"), ocr_data.get("format"),
             ocr_data.get("raw_text"), "pending", None, now_iso(), token))
        db.commit()
        refresh_signup(db, cur.lastrowid, ev)
        return redirect(url_for("status", code=code, token=token))
    return render_template("signup.html", ev=ev)


# statuses a member may fix by uploading a new (correct/full) receipt
_REUPLOADABLE = ("pending", "partial", "mismatch", "overpaid")


@app.route("/s/<code>/status/<token>", methods=["GET", "POST"])
def status(code, token):
    ev = get_event_or_404(code)
    db = get_db()
    s = db.execute("SELECT * FROM signups WHERE event_id = ? AND token = ?",
                   (ev["id"], token)).fetchone()
    if not s:
        abort(404)
    if request.method == "POST" and s["status"] in _REUPLOADABLE:
        receipt = request.files.get("receipt")
        if receipt and receipt.filename:
            data = receipt.read()
            if len(data) > MAX_UPLOAD_BYTES:
                flash("Receipt image too large (max 8 MB).", "error")
                return redirect(url_for("status", code=code, token=token))
            try:
                receipt_path = save_image(data, "rc")
                ocr_data = ocr.process_receipt(data)
                if s["receipt_path"]:
                    delete_image(s["receipt_path"])
                db.execute(
                    "UPDATE signups SET receipt_path=?, receipt_hash=?, receipt_phash=?, "
                    "ocr_amount=?, ocr_reference=?, ocr_datetime=?, ocr_recipient=?, "
                    "ocr_account=?, ocr_format=?, ocr_raw_text=?, status='pending', "
                    "note=NULL WHERE id=?",
                    (receipt_path, ocr_data.get("hash"), ocr_data.get("phash"),
                     ocr_data.get("amount"), ocr_data.get("reference"),
                     ocr_data.get("datetime"), ocr_data.get("recipient"),
                     ocr_data.get("account"), ocr_data.get("format"),
                     ocr_data.get("raw_text"), s["id"]))
                db.commit()
                refresh_signup(db, s["id"], ev)
            except Exception:
                flash("Could not read that image. Try a screenshot (JPG/PNG).", "error")
                return redirect(url_for("status", code=code, token=token))
        return redirect(url_for("status", code=code, token=token))
    refresh_signup(db, s["id"], ev)
    s = db.execute("SELECT * FROM signups WHERE id = ?", (s["id"],)).fetchone()
    return render_template("status.html", ev=ev, s=s)


@app.route("/uploads/<path:fname>")
def uploads(fname):
    # block traversal; only plain names from our own save_image()
    safe = os.path.normpath(fname)
    if safe.startswith("..") or os.path.isabs(safe) or "/" in safe or "\\" in safe:
        abort(400)
    if DB_IS_REMOTE:
        row = get_db().execute("SELECT data FROM receipt_blobs WHERE fname = ?",
                               (safe,)).fetchone()
        if row:
            return send_file(io.BytesIO(bytes(row["data"])), mimetype="image/jpeg")
        abort(404)
    return send_file(os.path.join(UPLOAD_DIR, safe), mimetype="image/jpeg")


@app.errorhandler(404)
def not_found(_e):
    # a committee member hitting a deleted event's URL still carries a stale
    # auth flag for that code — drop it so the session stays clean
    m = re.search(r"^/e/([a-z0-9]+)/", request.path or "")
    if m:
        session.pop(f"auth_{m.group(1)}", None)
    # dead event links auto-redirect home after a beat instead of dead-ending
    if request.path and re.match(r"^/(e|s)/[a-z0-9]+", request.path):
        return render_template("error.html", code=404, redirect_home=True), 404
    return render_template("error.html", code=404), 404


if __name__ == "__main__":
    os.makedirs(UPLOAD_DIR, exist_ok=True)
    print(f" * PaidLah running on http://127.0.0.1:5000")
    app.run(debug=True, port=int(os.environ.get("PORT", 5000)))
