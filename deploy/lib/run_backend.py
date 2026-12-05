"""Run uvicorn with size-based rotating file logs.

This keeps deployment logging in deploy/ without touching backend business code.
"""
from __future__ import annotations

import argparse
import logging
import logging.handlers
import os
import threading
import time
from pathlib import Path

import uvicorn


def _handler(path: Path, max_bytes: int, backups: int) -> logging.Handler:
    path.parent.mkdir(parents=True, exist_ok=True)
    handler = logging.handlers.RotatingFileHandler(
        path,
        maxBytes=max_bytes,
        backupCount=backups,
        encoding="utf-8",
    )
    handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    )
    return handler


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--log-file", required=True)
    parser.add_argument("--log-level", default="info")
    parser.add_argument("--max-bytes", type=int, default=10 * 1024 * 1024)
    parser.add_argument("--backups", type=int, default=14)
    parser.add_argument("--stop-file", default="")
    args = parser.parse_args(argv)

    handler = _handler(Path(args.log_file), args.max_bytes, args.backups)
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(args.log_level.upper())
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        logger = logging.getLogger(name)
        logger.handlers[:] = []
        logger.propagate = True

    os.environ.setdefault("PYTHONUNBUFFERED", "1")
    config = uvicorn.Config(
        "backend.app.main:app",
        host=args.host,
        port=args.port,
        workers=1,
        log_config=None,
        log_level=args.log_level,
        access_log=True,
    )
    server = uvicorn.Server(config)
    if args.stop_file:
        stop_file = Path(args.stop_file)

        def watch_stop() -> None:
            while not stop_file.exists():
                time.sleep(0.5)
            logging.getLogger("quant.deploy").info("stop file detected: %s", stop_file)
            server.should_exit = True
            time.sleep(20)
            os._exit(0)

        threading.Thread(target=watch_stop, daemon=True).start()
    server.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
