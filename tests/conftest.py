"""Shared test setup. pytest loads this before any test file.

The app reads the owner account from OWNER_EMAIL and OWNER_PASSWORD, so the
tests set a local test owner here (these values exist only in the tests).
Most tests switch the CSRF check off to keep them short; test_security.py
switches it back on and tests it properly.
"""

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))

os.environ.setdefault("OWNER_EMAIL", "owner@stockwise.test")
os.environ.setdefault("OWNER_PASSWORD", "owner-pass-123")
os.environ.pop("MONGODB_URI", None)  # tests never touch a real database

import app as app_module  # noqa: E402

app_module.app.config["CSRF_CHECK"] = False
