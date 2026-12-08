"""秘密や検索語を受け取らない、件数と期限を制限した動作ログ。"""
import logging
from logging.handlers import RotatingFileHandler
import re
import time
from pathlib import Path


class PrivateLog(RotatingFileHandler):
    def emit(self, record):
        oldest = time.time() - 14 * 86400
        for path in Path(self.baseFilename).parent.glob("application.log*"):
            if path.is_file() and path.stat().st_mtime < oldest:
                path.unlink(missing_ok=True)
        super().emit(record)


def configure(directory):
    logger = logging.getLogger("desktop.events")
    logger.propagate = False
    logger.setLevel(logging.INFO)
    for handler in logger.handlers[:]:
        handler.close()
        logger.removeHandler(handler)
    handler = PrivateLog(directory / "application.log", maxBytes=1024 * 1024, backupCount=4, encoding="utf-8", delay=True)
    handler.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
    logger.addHandler(handler)
    # HTTP例外の生URL・要求内容を通常ログに流さない。
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access", "httpx", "httpcore"):
        current = logging.getLogger(name)
        current.handlers = [logging.NullHandler()]
        current.propagate = False


def record(kind, code, request_id="none"):
    values = (kind, code, request_id)
    if not all(isinstance(value, str) and re.fullmatch(r"[a-z0-9_]{1,64}", value) for value in values):
        raise ValueError("ログには決められた処理種別とコードだけを渡してください。")
    logging.getLogger("desktop.events").info("event=%s code=%s request=%s", *values)
