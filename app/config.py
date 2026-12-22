import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent

LOW_CONFIDENCE = 0.70
# Document AI Extract, basic mode, pay-as-you-go list price (docs, Dec 2026).
# Verify at https://docs.sarvam.ai/doc-ai/extract/overview before trusting spend.
EXTRACT_INR_PER_PAGE = 1.0
MAX_FILES = 3
MAX_PAGES_PER_FILE = 10
MAX_FILE_BYTES = 25 * 1024 * 1024
ALLOWED_EXTENSIONS = {".pdf", ".jpg", ".jpeg", ".png"}
EXTRACT_TIMEOUT_S = 180
EXTRACT_POLL_INTERVAL_S = 3
ANALYSIS_MODEL = "sarvam-105b"
VOICE_MODEL = "sarvam-105b-conversations"
TTS_MODEL = "bulbul:v4-flash"
TTS_LANGUAGE = "hi-IN"
TTS_SPEAKER = "aparna_hi_customer"
STT_MODEL = "saaras:v4"
STT_MODE = "codemix"


def load_env(env_file=None):
    """Load .env into os.environ without overriding real env vars (stdlib only).

    Reuses the pattern from the root main.py smoke test. Never prints values.
    """
    path = Path(env_file) if env_file else BASE_DIR / ".env"
    if path.exists():
        for raw in path.read_text().splitlines():
            line = raw.strip()
            if line and not line.startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                os.environ.setdefault(
                    key.strip(), value.strip().strip('"').strip("'")
                )
    return path


def get_db_path():
    override = os.environ.get("FINPRINT_DB_PATH")
    if override:
        return Path(override)
    return BASE_DIR / "outputs" / "fineprint.db"


def get_outputs_dir():
    return BASE_DIR / "outputs"


def sarvam_key_present():
    return bool(os.environ.get("SARVAM_API_KEY")) and os.environ.get("SARVAM_API_KEY") != "xxxx"
