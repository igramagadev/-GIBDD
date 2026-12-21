import logging
import os
import re
import sys
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path

LOG_DIR = Path(os.getenv("LOG_DIR", "data/logs"))
LOG_FILE = LOG_DIR / "bot.log"

LOG_MAX_BYTES = 5_000_000
LOG_BACKUP_COUNT = 5

class SafeFormatter(logging.Formatter):
    converter = time.gmtime

    def format(self, record):
        text = super().format(record)
        token = os.getenv("DISCORD_BOT_TOKEN")
        if token:
            text = text.replace(token, "[secret]")
        text = re.sub(r"https?://\S+", "[url]", text)
        return text.replace("\r", r"\r").replace("\n", r"\n")


def setup_logging(level: int = logging.INFO) -> None:
    LOG_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)

    formatter = SafeFormatter(
        "[%(asctime)s] %(levelname)s %(name)s: %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%SZ",
    )

    root = logging.getLogger()
    root.setLevel(level)

    if not any(isinstance(h, RotatingFileHandler) and h.baseFilename == str(LOG_FILE.resolve())
               for h in root.handlers):
        file_handler = RotatingFileHandler(
            LOG_FILE,
            maxBytes=LOG_MAX_BYTES,
            backupCount=LOG_BACKUP_COUNT,
            encoding="utf-8",
        )
        file_handler.setFormatter(formatter)
        root.addHandler(file_handler)

    if not any(type(h) is logging.StreamHandler for h in root.handlers):
        console = logging.StreamHandler(sys.stdout)
        console.setFormatter(formatter)
        root.addHandler(console)

def log_access(action: str, *, actor_id: int, allowed: bool, target_id: int = 0, detail: str = "") -> None:
    logging.getLogger("bot.access").info(
        "action=%s allowed=%s actor=%s target=%s detail=%s",
        action,
        int(bool(allowed)),
        actor_id,
        target_id,
        detail,
    )

