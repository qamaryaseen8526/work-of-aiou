import os
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
FRONTEND_ROOT = PROJECT_ROOT / "frontend"
BACKUP_DIRECTORY = PROJECT_ROOT / "backups"
EXPORT_DIRECTORY = PROJECT_ROOT / "exports"
IMPORT_DIRECTORY = PROJECT_ROOT / "imports"
SESSION_IDLE_TIMEOUT_SECONDS = 300
MAX_CONTENT_LENGTH_BYTES = (
    4 * 1024 * 1024 if os.getenv("VERCEL") == "1" else 12 * 1024 * 1024
)
