"""Command line entry point.

    python -m fin_tool serve [--port 5050]           start the web app (http://127.0.0.1:5050)
    python -m fin_tool import FILE --account NAME     import a CSV without the browser
    python -m fin_tool recategorise                   re-run rules on non-manual transactions
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="fin_tool", description="Local personal finance planner")
    sub = parser.add_subparsers(dest="cmd")

    serve = sub.add_parser("serve", help="run the web app")
    serve.add_argument("--host", default="127.0.0.1", help="interface to bind (default: localhost only)")
    serve.add_argument("--port", type=int, default=5050)
    serve.add_argument("--debug", action="store_true")

    imp = sub.add_parser("import", help="import a bank CSV")
    imp.add_argument("file", type=Path)
    imp.add_argument("--account", required=True, help="account name (created if it doesn't exist)")
    imp.add_argument("--kind", default="everyday", help="account type when creating it")

    sub.add_parser("recategorise", help="re-run categorisation rules")

    args = parser.parse_args(argv)
    from . import create_app

    app = create_app()
    if args.cmd in (None, "serve"):
        host = getattr(args, "host", "127.0.0.1")
        port = getattr(args, "port", 5050)
        print(f"fin_tool running at http://{host}:{port}  (Ctrl+C to stop)")
        app.run(host=host, port=port, debug=getattr(args, "debug", False))
        return 0

    from . import importer
    from .categorise import recategorise
    from .db import connect

    conn = connect(app.config["DATABASE"])
    try:
        if args.cmd == "import":
            row = conn.execute("SELECT id FROM accounts WHERE name = ?", (args.account,)).fetchone()
            account_id = row["id"] if row else conn.execute(
                "INSERT INTO accounts(name, kind) VALUES (?, ?)", (args.account, args.kind)).lastrowid
            try:
                s = importer.import_file(conn, account_id, args.file.read_bytes(), args.file.name)
            except importer.ImportError_ as exc:
                print(f"Import failed: {exc}", file=sys.stderr)
                return 1
            print(f"{s.added} added, {s.duplicates} duplicates skipped, {s.uncategorised} need a category.")
        elif args.cmd == "recategorise":
            n = recategorise(conn)
            conn.commit()
            print(f"{n} transactions re-categorised.")
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
