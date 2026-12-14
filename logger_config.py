import logging
from logging.handlers import RotatingFileHandler
import os


def configure_logging() -> None:
    log_dir = os.path.join(os.path.abspath(os.path.dirname(__file__)), "logs")
    os.makedirs(log_dir, exist_ok=True)

    level_name = os.environ.get("LOG_LEVEL", "INFO").upper()
    level = getattr(logging, level_name, logging.INFO)

    file_handler = RotatingFileHandler(
        os.path.join(log_dir, "app.log"),
        maxBytes=5 * 1024 * 1024,  # 5 MB per file
        backupCount=5,
        encoding="utf-8",
    )
    stream_handler = logging.StreamHandler()

    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] [%(processName)s] %(name)s: %(message)s",
        handlers=[file_handler, stream_handler],
        force=True,
    )