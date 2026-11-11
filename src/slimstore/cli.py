"""The slimstore command.

Keep the imports at the top light. The speech step runs in a fresh process, and that process
re-runs the `slimstore` script, which imports this module; OpenCV must not load there.
The heavy modules are imported inside the commands.
"""

from __future__ import annotations

import argparse
import hashlib
import sys
from pathlib import Path

from slimstore import db
from slimstore.catalogue import Catalogue
from slimstore.db import DatabaseUnavailable
from slimstore.transcribe import DEFAULT_MODEL


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "app":
            return _app(args)
        catalogue = Catalogue.open(args.db)
        if args.command == "pdf":
            return _pdf_add(catalogue, args.paths)
        return _process(catalogue, args)
    except DatabaseUnavailable as e:
        print(e, file=sys.stderr)
        return 2


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="slimstore", description="Free up storage without losing information.")
    parser.add_argument("--data", type=Path, default=Path("data"),
                        help="folder for the stored slides and working files (default: data)")
    parser.add_argument("--db", default=db.database_url(), metavar="URL",
                        help="address of the PostgreSQL database (default: $SLIMSTORE_DATABASE_URL, else the local Docker one)")
    commands = parser.add_subparsers(dest="command", required=True)
    pdf = commands.add_parser("pdf", help="work with PDF files")
    pdf_commands = pdf.add_subparsers(dest="pdf_command", required=True)
    add = pdf_commands.add_parser("add", help="add the pages of PDF files to the catalogue as slides")
    add.add_argument("paths", nargs="+", type=Path, metavar="PATH")
    process = commands.add_parser("process", help="make the smaller version of a recording")
    process.add_argument("path", type=Path, metavar="PATH")
    process.add_argument("--out", type=Path, help="folder for the packages (default: <data>/out)")
    process.add_argument("--model", default=DEFAULT_MODEL, help=f"speech-to-text model (default: {DEFAULT_MODEL})")
    process.add_argument("--force", action="store_true", help="process again from the start")
    app = commands.add_parser("app", help="open the app in your browser: add files, follow them, read the results")
    app.add_argument("--out", type=Path, help="folder for the packages (default: <data>/out)")
    app.add_argument("--port", type=int, default=8000)
    app.add_argument("--model", default=DEFAULT_MODEL, help=f"speech-to-text model (default: {DEFAULT_MODEL})")
    app.add_argument("--no-browser", action="store_true", help="do not open the browser")
    return parser


def _pdf_add(catalogue: Catalogue, paths: list[Path]) -> int:
    from slimstore.pdfs import UnreadablePdfError, add_pdf

    status = 0
    for path in paths:
        try:
            known = catalogue.find_source_by_sha256(hashlib.sha256(path.read_bytes()).hexdigest()) is not None
            ids = add_pdf(catalogue, path)
        except (OSError, UnreadablePdfError) as e:
            print(f"cannot open: {path}: {getattr(e, 'reason', None) or e.strerror or e}", file=sys.stderr)
            status = 2
            continue
        print(f"{path.name}: already in the catalogue" if known else f"{path.name}: {len(ids)} slides added")
    return status


def _process(catalogue: Catalogue, args: argparse.Namespace) -> int:
    from slimstore.pipeline import process_recording
    from slimstore.probe import UnreadableMediaError

    try:
        report = process_recording(args.path, catalogue=catalogue, data_dir=args.data,
                                   out_dir=args.out or args.data / "out", model_name=args.model, force=args.force)
    except UnreadableMediaError as e:
        print(f"cannot open: {e.path}: {e.reason}", file=sys.stderr)
        return 2
    print(f"{args.path.name}: {_size(report.before_bytes)} before, {_size(report.after_bytes)} after, "
          f"{report.saved_share:.1%} saved")
    print(f"Package: {report.package_dir}")
    return 0


def _app(args: argparse.Namespace) -> int:
    import threading
    import webbrowser

    import uvicorn

    from slimstore.web.app import create_app

    url = f"http://127.0.0.1:{args.port}"
    web = create_app(data_dir=args.data, out_dir=args.out or args.data / "out", model_name=args.model,
                     database_url=args.db)
    if not args.no_browser:
        threading.Timer(1.5, webbrowser.open, (url,)).start()
    print(f"Slimstore is running at {url} (press Ctrl+C to stop)")
    uvicorn.run(web, host="127.0.0.1", port=args.port, log_level="warning")  # this laptop only
    return 0


def _size(n: float) -> str:
    """A size in powers of 1000 with one decimal, such as 1.2 MB."""
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1000:
            return f"{n:.1f} {unit}"
        n /= 1000
    return f"{n:.1f} TB"


if __name__ == "__main__":
    sys.exit(main())
