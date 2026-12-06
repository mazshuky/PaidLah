"""Vercel serverless entry point for PaidLah.

Bridges Vercel's Python functions to the Flask app. The whole app lives
inside api/ so includeFiles (resolved relative to this file) bundles
templates, static assets, and the OCR models with the function.

Uploads and the SQLite database live in /tmp (the only writable path on
serverless); they are ephemeral — data resets when the function
cold-starts. For persistent data, host on a long-running server or swap
in a hosted DB.
"""
import sys
import os
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

# writable scratch space on Vercel
TMP = tempfile.gettempdir()
os.environ.setdefault("PAIDLAH_DB", os.path.join(TMP, "paidlah.db"))
os.environ.setdefault("PAIDLAH_UPLOADS", os.path.join(TMP, "paidlah_uploads"))

import app as app_module  # noqa: E402

# Vercel Python runtime looks for a top-level WSGI callable named "app"
app = app_module.app

# Vercel caps request bodies at 4.5 MB; keep ours below it so we fail
# with our own message instead of a platform error.
app.config["MAX_CONTENT_LENGTH"] = 4 * 1024 * 1024
app_module.MAX_UPLOAD_BYTES = 4 * 1024 * 1024
os.makedirs(app_module.UPLOAD_DIR, exist_ok=True)
