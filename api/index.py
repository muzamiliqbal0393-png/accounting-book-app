"""Vercel Python entrypoint for the existing Flask application."""
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import app, init_platform_db, USE_POSTGRES  # noqa: E402

if not USE_POSTGRES:
    raise RuntimeError('Vercel deployment requires DATABASE_URL pointing to Neon PostgreSQL; SQLite is local-only.')

# Global identity registry is shared; each tenant's ledger gets a private schema on signup.
init_platform_db()
