"""Cloud entrypoint: wait for cutover, then require the migrated database."""

import os
import sqlite3
import threading

from config import load_settings


def validate_database(path):
    """Never silently start the existing bot on an empty cloud database."""
    if not path.is_file():
        raise ValueError("Migrate the existing SQLite database to DATABASE_PATH before starting.")
    with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True) as connection:
        if connection.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise ValueError("Database integrity check failed; restore the backup before starting.")
        tables = {row[0] for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )}
        if not {"users", "orders", "drafts", "outbox"}.issubset(tables):
            raise ValueError("This file is not the existing Aral suwlari database.")


def main():
    if os.environ.get("BOT_RUN_ENABLED", "0") != "1":
        print("Deployment paused. Migrate the database, stop the old bot, then set BOT_RUN_ENABLED=1.",
              flush=True)
        threading.Event().wait()
        return 0
    try:
        settings = load_settings()
        validate_database(settings.database_path)
    except (ValueError, sqlite3.Error) as exc:
        # Configuration errors contain no token values.
        print(f"Startup stopped: {exc}", flush=True)
        return 1
    from bot import main as run_bot
    server = None
    if os.environ.get("MINI_APP_ENABLED", "0") == "1":
        from miniapp.server import MiniApp, ThreadServer, QuietHandler
        from wsgiref.simple_server import make_server
        server = make_server("0.0.0.0", int(os.environ.get("PORT", "8080")),
                             MiniApp(settings), server_class=ThreadServer,
                             handler_class=QuietHandler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        return run_bot()
    finally:
        if server:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    raise SystemExit(main())
