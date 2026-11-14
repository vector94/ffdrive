"""The ffdrive command.

Keep the imports at the top light. The speech step runs in a fresh process, and that process
re-runs the `ffdrive` script, which imports this module; OpenCV must not load there.
The heavy modules are imported inside the commands.
"""

from __future__ import annotations

import argparse
import getpass
import hashlib
import sys
from pathlib import Path

import psycopg

from ffdrive.core import db
from ffdrive.core.catalogue import Catalogue
from ffdrive.cleanup import cli as cleanup_cli
from ffdrive.core.readable import size as _size
from ffdrive.core.db import DatabaseUnavailable
from ffdrive.core.models import PLACE_KINDS
from ffdrive.core.settings import default_settings_path, load_settings
from ffdrive.engines import Engines, configured

MODEL_HELP = "speech-to-text model, such as tiny.en (default: the one ffdrive.toml sets, else the engine's own)"
NO_ADMIN = "No admin yet: make one with 'ffdrive add-user NAME --admin'"


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        Engines().check()  # before anything starts: an engine named in ffdrive.toml that has no folder
    except ValueError as error:  # also a family that does not exist, or a file that is not TOML
        print(f"ffdrive.toml: {error}", file=sys.stderr)
        return 2
    old_catalogue = args.data / "catalogue.db"
    if old_catalogue.exists():  # the first version's SQLite file; moving it is the admin's call, never ours
        print(f"{old_catalogue} is the catalogue from before Postgres; ffdrive no longer reads it. Move it away, "
              "with the data folder's slides, pages and thumbnails, to start clean.", file=sys.stderr)
    try:
        if args.command == "app":
            return _app(args)
        if args.command == "reconstruct-video" and _is_manifest_target(args.target):
            return _reconstruct_video_manifest(Path(args.target), args.out, args.metadata_only)
        if args.command == "create-slides" and _is_manifest_target(args.target):
            return _create_slides_manifest(Path(args.target), args)
        catalogue = Catalogue.open(args.db)
        if args.command == "reconstruct-video":
            return _reconstruct_video_catalogue(catalogue, args)
        if args.command == "create-slides":
            return _create_slides_catalogue(catalogue, args)
        if args.command == "add-user":
            return _add_user(catalogue.connection, args.name, "admin" if args.admin else "user")
        if args.command == "set-password":
            return _set_password(catalogue.connection, args.name)
        if args.command == "duplicates":
            return _duplicates(catalogue)
        if args.command == "savings":
            return _savings(catalogue, args.data, scenarios=args.scenarios)
        if args.command == "reindex":
            return _reindex(catalogue)
        if args.command == "search":
            return _search(catalogue, args)
        if args.command == "ask":
            return _ask(catalogue, args)
        if args.command == "benchmark":
            return _benchmark(catalogue, args)
        if args.command == "export":
            return _export(catalogue, args)
        if args.command == "kg":
            return _kg(catalogue)
        if args.command == "add":
            status = _add(catalogue, args)
        elif args.command == "pdf":
            status = _pdf_add(catalogue, args.paths, args.out or args.data / "out")
        elif args.command == "pptx":
            status = _pptx_add(catalogue, args.paths, args.data)
        elif args.command == "scan":
            status = _scan(catalogue, args)
        elif args.command == "forget":
            status = _forget(catalogue, args.name)
        elif args.command == "rebuild":
            status = _rebuild(catalogue, args.path, args.out, args.in_place)
        elif args.command == "place-access":
            status = _place_access(catalogue, args.name, args.principals)
        elif args.command == "access-log":
            status = _access_log(catalogue, args.path)
        elif args.command == "index":
            status = _index(catalogue, args.data)
        elif args.command == "cleanup":
            status = cleanup_cli.main(catalogue, args)
        else:
            status = _process(catalogue, args)
        from ffdrive.search.outbox import drain_now

        drain_now(catalogue, _engines().search_index)  # the index follows at once when it runs; else the changes wait
        return status
    except DatabaseUnavailable as e:
        print(e, file=sys.stderr)
        return 2
    except psycopg.OperationalError:  # the connection was lost during the command, such as a long scan
        print(db.unreachable_message(args.db), file=sys.stderr)  # never psycopg's words: they can hold details
        return 2


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ffdrive", description="Free up storage without losing information.")
    parser.add_argument("--data", type=Path, default=Path("data"),
                        help="folder for the stored slides and working files (default: data)")
    parser.add_argument("--db", default=db.database_url(), metavar="URL",
                        help="address of the PostgreSQL database (default: $FFDRIVE_DATABASE_URL, else the local Docker one)")
    commands = parser.add_subparsers(dest="command", required=True)
    add_any = commands.add_parser("add", help="add files read page by page: PDFs, PowerPoint decks, documents and "
                                              "pictures, each as its own command below adds it; a document or a "
                                              "picture gets a package")
    add_any.add_argument("paths", nargs="+", type=Path, metavar="PATH")
    add_any.add_argument("--out", type=Path, help="folder for the smaller copies and packages (default: <data>/out)")
    pdf = commands.add_parser("pdf", help="work with PDF files")
    pdf_commands = pdf.add_subparsers(dest="pdf_command", required=True)
    add = pdf_commands.add_parser("add", help="add the pages of PDF files to the catalogue as slides, and make each "
                                              "one's smaller copy when it loses nothing")
    add.add_argument("paths", nargs="+", type=Path, metavar="PATH")
    add.add_argument("--out", type=Path, help="folder for the smaller copies (default: <data>/out)")
    pptx = commands.add_parser("pptx", help="work with PowerPoint decks")
    pptx_commands = pptx.add_subparsers(dest="pptx_command", required=True)
    add_deck = pptx_commands.add_parser("add", help="add the slides of PowerPoint decks (.pptx) to the catalogue, "
                                                     "with their speaker notes")
    add_deck.add_argument("paths", nargs="+", type=Path, metavar="PATH")
    process = commands.add_parser("process", help="make the smaller version of a recording")
    process.add_argument("path", type=Path, metavar="PATH")
    process.add_argument("--out", type=Path, help="folder for the packages (default: <data>/out)")
    process.add_argument("--model", help=MODEL_HELP)
    process.add_argument("--force", action="store_true", help="process again from the start")
    process.add_argument("--level", choices=("A", "B"), default="A",
                         help="A keeps the text, slides and timings; B also keeps the speech as sound, about 9 MB an "
                              "hour (default: A)")
    scan = commands.add_parser("scan", help="list every file in a folder and its subfolders as one place")
    scan.add_argument("path", type=Path, metavar="PATH")
    scan.add_argument("--name", required=True, help="the place's name, such as \"Team site\"")
    scan.add_argument("--kind", choices=PLACE_KINDS,
                      help="what kind of place it is; a new one is a folder unless you say, a known one keeps its kind")
    forget = commands.add_parser("forget", help="forget a scanned place and what was found in it; its files stay")
    forget.add_argument("name", metavar="NAME", help="the place's name, as given when it was scanned")
    rebuild = commands.add_parser("rebuild", help="rebuild a file precise compression replaced by its flag file")
    rebuild.add_argument("path", type=Path, metavar="PATH", help="the file as it was, or its flag file (NAME.ffpc)")
    rebuild.add_argument("--out", type=Path, help="the folder to write a complete copy to (default: this folder)")
    rebuild.add_argument("--in-place", action="store_true",
                         help="put the file back in its place for good, and remove its flag file")
    rec_vid = commands.add_parser(
        "reconstruct-video",
        help="reconstruct a playable .mp4 video from a recording's package or from its text and timing metadata alone",
    )
    rec_vid.add_argument("target", metavar="TARGET",
                         help="recording id or file name in the catalogue, a .ffdrive folder, or a manifest.json file")
    rec_vid.add_argument("--out", type=Path, required=True, metavar="FILE.mp4",
                         help="where to write the reconstructed .mp4 video")
    rec_vid.add_argument("--packages", type=Path, metavar="DIR",
                         help="folder holding .ffdrive packages (default: <data>/out)")
    rec_vid.add_argument("--metadata-only", action="store_true",
                         help="ignore any saved audio or slide pictures and synthesize the video from text and timings alone")
    slides_cmd = commands.add_parser(
        "create-slides",
        help="smart-generate an editable PowerPoint (.pptx) or .pdf slide deck from a recording, package, or manifest",
    )
    slides_cmd.add_argument("target", metavar="TARGET",
                            help="recording .mp4/media file, recording id or name in the catalogue, .ffdrive folder, or manifest.json")
    slides_cmd.add_argument("--out", type=Path, required=True, metavar="FILE.pptx",
                            help="where to write the generated slide deck (.pptx or .pdf)")
    slides_cmd.add_argument("--format", choices=("pptx", "pdf"), default=None,
                            help="deck format (default: inferred from --out extension, else pptx)")
    slides_cmd.add_argument("--packages", type=Path, metavar="DIR",
                            help="folder holding .ffdrive packages (default: <data>/out)")
    slides_cmd.add_argument("--model", help=MODEL_HELP)
    slides_cmd.add_argument("--metadata-only", action="store_true",
                            help="build slides strictly from transcript and text metadata without extracted slide images")
    commands.add_parser("duplicates",
                        help="list the files stored more than once in the scanned places, and the copy to keep")
    savings = commands.add_parser("savings",
                                  help="show what the scanned places take before and after, and what saves the space")
    savings.add_argument("--scenarios", action="store_true",
                         help="also show the three clean-up scenarios and the processing cost vs storage saved")
    commands.add_parser("reindex", help="build the search index again from the catalogue, without running the "
                                        "search model")
    access = commands.add_parser("place-access", help="say who may open the files in a place, in search and answers")
    access.add_argument("name", metavar="NAME", help="the place's name; \"Added in the app\" for files added in the app")
    access.add_argument("principals", nargs="+", metavar="PRINCIPAL", help="who may open them; * for everyone")
    access_log = commands.add_parser(
        "access-log",
        help="import a storage system's access log (CSV with path and time columns; user is optional and not kept)",
    )
    access_log.add_argument("path", type=Path, metavar="PATH")
    search = commands.add_parser("search", help="find passages in the processed files by their words and meaning")
    search.add_argument("words", nargs="+", metavar="WORD")
    search.add_argument("--principal", action="append", default=[],
                        help="search as someone allowed where this principal is; repeat for more (default: only what "
                             "is open to everyone)")
    ask = commands.add_parser("ask", help="answer a question from the processed files, with the passages it came from")
    ask.add_argument("words", nargs="+", metavar="WORD")
    ask.add_argument("--principal", action="append", default=[], help="ask as someone allowed where this principal is")
    bench = commands.add_parser("benchmark", help="score search and answers on test questions (JSON lines)")
    bench.add_argument("path", type=Path, metavar="FILE")
    bench.add_argument("--principal", action="append", default=[], help="ask as someone allowed where this principal is")
    export = commands.add_parser("export", help="export clean, deduplicated, permission-filtered data for AI & analytics (UC12)")
    export.add_argument("--format", choices=("jsonl", "json", "markdown", "bundle"), default="jsonl",
                        help="output format (default: jsonl); bundle: a zip with the slides' pictures, the speech "
                             "as sound and the transcripts, which needs --out")
    export.add_argument("--out", type=Path, metavar="FILE", help="write to this file instead of stdout")
    export.add_argument("--principal", action="append", default=[],
                        help="export only what this principal (plus *) may open; repeat for more")
    export.add_argument("--include-older-versions", action="store_true",
                        help="keep passages superseded by a newer revision the caller may open")
    commands.add_parser("index", help="give files processed before search their search pieces, and add search vectors "
                                      "to every piece without them (downloads the search model the first time)")
    commands.add_parser("kg", help="extract entities and grounded relations from new pieces into the knowledge graph")
    cleanup_cli.add_parser(commands)
    add_user = commands.add_parser("add-user", help="make an account for the app; it asks for the password twice")
    add_user.add_argument("name", metavar="NAME")
    add_user.add_argument("--admin", action="store_true",
                          help="an admin, who manages the files and the accounts (default: a user, who searches, "
                               "asks and reads)")
    set_password = commands.add_parser("set-password", help="give an account a new password; it is signed out "
                                                            "everywhere")
    set_password.add_argument("name", metavar="NAME")
    app = commands.add_parser("app", help="open the app in your browser: add files, follow them, read the results")
    app.add_argument("--out", type=Path, help="folder for the packages (default: <data>/out)")
    app.add_argument("--port", type=int, default=8000)
    app.add_argument("--model", help=MODEL_HELP)
    app.add_argument("--no-browser", action="store_true", help="do not open the browser")
    app.add_argument("--principal", action="append", default=[],
                     help="who uses this app, for search and answers: they see what is open to everyone and to each "
                          "principal given; repeat for more (default: only what is open to everyone)")
    app.add_argument("--demo-personas", metavar="SPEC",
                     help="opt-in live persona switcher for demos, e.g. 'Everyone=*|RAN Team=ran-team|HR=hr-only'")
    return parser


def _add(catalogue: Catalogue, args: argparse.Namespace) -> int:
    """Add files read page by page, each by kind: PDFs as `pdf add` does, decks as `pptx add` does, documents and
    pictures with their package. A file of any other kind is refused."""
    from ffdrive.core.kinds import kind_of

    by_kind: dict[str, list[Path]] = {}
    for path in args.paths:
        by_kind.setdefault(kind_of(path) or "other", []).append(path)
    status = 0
    for path in by_kind.get("recording", []) + by_kind.get("other", []):
        print(f"cannot add: {path}: not a PDF, PowerPoint deck, document or picture", file=sys.stderr)
        status = 2
    out_dir = args.out or args.data / "out"
    if by_kind.get("pdf"):
        status = max(status, _pdf_add(catalogue, by_kind["pdf"], out_dir))
    if by_kind.get("pptx"):
        status = max(status, _pptx_add(catalogue, by_kind["pptx"], args.data))
    documents = by_kind.get("document", []) + by_kind.get("image", [])
    if documents:
        status = max(status, _documents_add(catalogue, documents, args.data, out_dir))
    return status


def _documents_add(catalogue: Catalogue, paths: list[Path], data_dir: Path, out_dir: Path) -> int:
    from ffdrive.processing.documents import UnreadableDocumentError, process_document
    from ffdrive.core.probe import sha256_of

    status = 0
    for path in paths:
        try:
            known = catalogue.find_source_by_sha256(sha256_of(path)) is not None
            report = process_document(path, catalogue=catalogue, data_dir=data_dir, out_dir=out_dir)
        except (OSError, UnreadableDocumentError) as e:
            print(f"cannot open: {path}: {getattr(e, 'reason', None) or e.strerror or e}", file=sys.stderr)
            status = 2
            continue
        slides = f"{report.pages} {'slide' if report.pages == 1 else 'slides'}"
        print(f"{path.name}: already in the catalogue" if known else f"{path.name}: {slides} added")
    return status


def _pdf_add(catalogue: Catalogue, paths: list[Path], out_dir: Path) -> int:
    from ffdrive.processing.pdfs import UnreadablePdfError, add_pdf
    from ffdrive.processing.shrink_pdf import shrink_pdf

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
        if ids:
            source_id = catalogue.get_slide(ids[0]).origin_source_id
            report = shrink_pdf(catalogue, source_id, out_dir)
            said = [entry.message for entry in catalogue.last_run_log(source_id) if entry.step == "package"]
            if said:
                print(f"  {said[-1]}")
            if report is not None:
                print(f"  Smaller copy: {report.package_dir}")
    return status


def _pptx_add(catalogue: Catalogue, paths: list[Path], data_dir: Path) -> int:
    from ffdrive.processing.decks import UnreadableDeckError, add_pptx
    from ffdrive.core.probe import sha256_of

    if not configured().converter.available():
        print("LibreOffice is not installed: each slide's picture is drawn from its text", file=sys.stderr)
    status = 0
    for path in paths:
        try:
            known = catalogue.find_source_by_sha256(sha256_of(path)) is not None
            ids = add_pptx(catalogue, path, data_dir=data_dir)
        except (OSError, UnreadableDeckError) as e:
            print(f"cannot open: {path}: {getattr(e, 'reason', None) or e.strerror or e}", file=sys.stderr)
            status = 2
            continue
        print(f"{path.name}: already in the catalogue" if known else f"{path.name}: {len(ids)} slides added")
    return status


def _engines(args: argparse.Namespace | None = None) -> Engines:
    """The engines ffdrive.toml chooses, with the speech model the command line names, if it names one."""
    settings = load_settings()
    if getattr(args, "model", None):
        settings = settings.with_option("speech", settings.engine("speech"), "model", args.model)
    return Engines(settings)


def _process(catalogue: Catalogue, args: argparse.Namespace) -> int:
    from ffdrive.processing.recordings import process_recording
    from ffdrive.core.probe import UnreadableMediaError

    try:
        report = process_recording(args.path, catalogue=catalogue, data_dir=args.data,
                                   out_dir=args.out or args.data / "out", engines=_engines(args), force=args.force,
                                   level=args.level)
    except UnreadableMediaError as e:
        print(f"cannot open: {e.path}: {e.reason}", file=sys.stderr)
        return 2
    print(f"{args.path.name}: {_size(report.before_bytes)} before, {_size(report.after_bytes)} after, "
          f"{report.saved_share:.1%} saved")
    print(f"Package: {report.package_dir}")
    return 0


def _scan(catalogue: Catalogue, args: argparse.Namespace) -> int:
    from datetime import UTC, datetime

    from ffdrive.cleanup.propose import refresh_proposals
    from ffdrive.storage.inventory import Inventory, PlaceRefused
    from ffdrive.storage.relations import run_relations
    from ffdrive.storage.scan import scan_place, why_not_scanned

    try:
        report = scan_place(catalogue, args.path, name=args.name, kind=args.kind)
    except (PlaceRefused, OSError) as e:  # a refused place, or no such folder, or one that cannot be opened
        print(why_not_scanned(e), file=sys.stderr)
        return 2
    now = datetime.now(UTC)
    refresh_proposals(catalogue, now)  # what the scan found may change what clean-up proposes
    run_relations(catalogue, now)
    print(f"{report.place_name}: {_files(report.files)} ({report.new} new, {report.changed} changed, "
          f"{report.removed} removed), {report.empty} empty, {report.unreadable} unreadable")
    for folder, reason in report.unopened_folders:
        print(f"  cannot open folder: {folder} ({reason})")
    for kind, (count, size) in sorted(report.by_kind.items(), key=lambda item: (-item[1][1], item[0])):
        print(f"  {kind}: {_files(count)}, {_size(size)}")
    for row in Inventory(catalogue).files(("empty", "unreadable")):  # each with why (8.8), by path
        if row.place_name == report.place_name:
            print(f"  empty: {row.path}" if row.state == "empty" else f"  cannot be read: {row.path} ({row.note})")
    return 0


def _rebuild(catalogue: Catalogue, path: Path, out: Path | None, in_place: bool) -> int:
    """A compressed file rebuilt: a checked copy in `out`, or back in its place for good."""
    from datetime import UTC, datetime

    from ffdrive.cleanup.compressed import compressed_in
    from ffdrive.cleanup.precise import PutBackRefused, put_back
    from ffdrive.extraction.rebuilt import rebuild_copy
    from ffdrive.reconstruct.reconstruct import RebuildError

    wanted = path.expanduser().resolve()
    kept = next((c for c in compressed_in(catalogue) if wanted in (c.path, c.flag_path)), None)
    if kept is None:
        print(f"ffdrive has compressed no file at {path}", file=sys.stderr)
        return 2
    if in_place:
        try:
            print(f"put back {put_back(catalogue, kept.file_id, getpass.getuser(), datetime.now(UTC))}")
        except PutBackRefused as refused:
            print(f"cannot put {kept.path.name} back: {refused}", file=sys.stderr)
            return 1
        return 0
    target = (out or Path.cwd()) / kept.path.name
    if target.exists():
        print(f"{target} exists already; choose another folder with --out", file=sys.stderr)
        return 1
    try:
        rebuild_copy(catalogue, kept.file_id, target)
    except RebuildError as error:
        print(f"cannot rebuild {kept.path.name}: {error}", file=sys.stderr)
        return 1
    print(f"rebuilt {target}")
    return 0


def _is_manifest_target(target: str) -> bool:
    p = Path(target).expanduser()
    return (p.is_file() and p.suffix.lower() == ".json") or (p.is_dir() and (p / "manifest.json").is_file())


def _reconstruct_video_manifest(source: Path, out: Path, metadata_only: bool) -> int:
    from ffdrive.core.readable import clock
    from ffdrive.processing.reconstruct_video import VideoReconstructError, reconstruct_manifest_video

    try:
        report = reconstruct_manifest_video(source.expanduser(), out.expanduser(), metadata_only=metadata_only)
    except VideoReconstructError as err:
        print(f"cannot reconstruct video: {err}", file=sys.stderr)
        return 1
    print(
        f"reconstructed {report.output_path} ({clock(report.duration_s)}, {_size(report.size_bytes)}, "
        f"mode: {report.mode}, visuals: {report.visual_source}, audio: {report.audio_source})"
    )
    return 0


def _reconstruct_video_catalogue(catalogue: Catalogue, args: argparse.Namespace) -> int:
    from ffdrive.core.readable import clock
    from ffdrive.processing.reconstruct_video import VideoReconstructError, reconstruct_recording_video

    raw = args.target.strip()
    recording_id: int | None = None
    if raw.isdigit():
        recording_id = int(raw)
    else:
        wanted = Path(raw).expanduser().resolve()
        matches = [
            s for s in catalogue.sources()
            if s.kind == "recording" and (s.path == wanted or s.path.name == raw)
        ]
        if not matches:
            print(f"no recording matching '{raw}' in the catalogue", file=sys.stderr)
            return 2
        if len(matches) > 1:
            ids = ", ".join(f"{m.id} ({m.path})" for m in matches)
            print(f"multiple recordings match '{raw}'; pass an id instead: {ids}", file=sys.stderr)
            return 2
        recording_id = matches[0].id

    try:
        report = reconstruct_recording_video(
            catalogue,
            recording_id,
            args.out.expanduser(),
            data_dir=args.data,
            out_dir=args.packages or args.data / "out",
            metadata_only=args.metadata_only,
        )
    except VideoReconstructError as err:
        print(f"cannot reconstruct video: {err}", file=sys.stderr)
        return 1
    print(
        f"reconstructed {report.output_path} ({clock(report.duration_s)}, {_size(report.size_bytes)}, "
        f"mode: {report.mode}, visuals: {report.visual_source}, audio: {report.audio_source})"
    )
    return 0


def _infer_slide_format(out: Path, explicit: str | None) -> str:
    if explicit in ("pptx", "pdf"):
        return explicit
    return "pdf" if out.suffix.lower() == ".pdf" else "pptx"


def _create_slides_manifest(source: Path, args: argparse.Namespace) -> int:
    from ffdrive.processing.slide_creator import SlideCreationError, create_manifest_slides

    fmt = _infer_slide_format(args.out, args.format)
    try:
        report = create_manifest_slides(
            source.expanduser(),
            args.out.expanduser(),
            fmt=fmt,  # type: ignore[arg-type]
            include_images=not args.metadata_only,
        )
    except SlideCreationError as err:
        print(f"cannot create slides: {err}", file=sys.stderr)
        return 1
    print(
        f"created {report.output_path} ({report.total_slides} slides: {report.captured_slides} captured, "
        f"{report.synthesized_slides} smart-synthesized, {_size(report.size_bytes)})"
    )
    return 0


def _create_slides_catalogue(catalogue: Catalogue, args: argparse.Namespace) -> int:
    from ffdrive.core.kinds import kind_of
    from ffdrive.core.probe import UnreadableMediaError, sha256_of
    from ffdrive.processing.recordings import process_recording
    from ffdrive.processing.slide_creator import SlideCreationError, create_recording_slides
    from ffdrive.search.outbox import drain_now

    raw = args.target.strip()
    pkg_dir = args.packages or args.data / "out"
    recording_id: int | None = None
    wanted = Path(raw).expanduser().resolve()

    if raw.isdigit():
        recording_id = int(raw)
    else:
        matches = [
            s for s in catalogue.sources()
            if s.kind == "recording" and (s.path == wanted or s.path.name == raw)
        ]
        if len(matches) > 1:
            ids = ", ".join(f"{m.id} ({m.path})" for m in matches)
            print(f"multiple recordings match '{raw}'; pass an id instead: {ids}", file=sys.stderr)
            return 2
        if len(matches) == 1:
            recording_id = matches[0].id

    if (recording_id is None or not catalogue.step_done(recording_id, "slides")) and wanted.is_file() and kind_of(wanted) == "recording":
        engines = _engines(args)
        try:
            process_recording(wanted, catalogue=catalogue, data_dir=args.data, out_dir=pkg_dir, engines=engines, level="A")
        except UnreadableMediaError as e:
            print(f"cannot open: {e.path}: {e.reason}", file=sys.stderr)
            return 2
        drain_now(catalogue, engines.search_index)
        recording_id = catalogue.find_source_by_sha256(sha256_of(wanted))

    if recording_id is None:
        print(f"no recording matching '{raw}' in the catalogue", file=sys.stderr)
        return 2

    fmt = _infer_slide_format(args.out, args.format)
    try:
        report = create_recording_slides(
            catalogue,
            recording_id,
            args.out.expanduser(),
            data_dir=args.data,
            out_dir=pkg_dir,
            fmt=fmt,  # type: ignore[arg-type]
            include_images=not args.metadata_only,
        )
    except SlideCreationError as err:
        print(f"cannot create slides: {err}", file=sys.stderr)
        return 1
    print(
        f"created {report.output_path} ({report.total_slides} slides: {report.captured_slides} captured, "
        f"{report.synthesized_slides} smart-synthesized, {_size(report.size_bytes)})"
    )
    return 0


def _forget(catalogue: Catalogue, name: str) -> int:
    from datetime import UTC, datetime

    from ffdrive.cleanup.propose import refresh_proposals
    from ffdrive.storage.inventory import Inventory, ScanRunningError, UnknownPlaceError
    from ffdrive.storage.relations import run_relations

    try:
        removed = Inventory(catalogue).forget_place(name)
    except (UnknownPlaceError, ScanRunningError) as e:
        print(e, file=sys.stderr)
        return 2
    now = datetime.now(UTC)
    refresh_proposals(catalogue, now)  # proposals for the place's files are withdrawn
    run_relations(catalogue, now)
    print(f"Forgot the place '{name}' and its {_files(removed)}. The files on disk are untouched.")
    return 0


def _files(n: int) -> str:
    """'1 file', or '2 files'."""
    return f"{n} file" if n == 1 else f"{n} files"


def _duplicates(catalogue: Catalogue) -> int:
    from ffdrive.storage.duplicates import find_duplicates

    groups = find_duplicates(catalogue)
    if not groups:
        print("no duplicate files")
    for group in groups:
        how = f"{group.match} (differs in {', '.join(group.differs_in)})" if group.differs_in else group.match
        print(f"{group.keep.path.name}: {len(group.copies)} copies, {_size(group.extra_bytes)} extra, {how}")
        for copy in group.copies:
            print(f"  {'keep' if copy == group.keep else 'copy'} {copy.place_name}: {copy.path}")
    return 0


def _savings(catalogue: Catalogue, data_dir: Path, *, scenarios: bool = False) -> int:
    from ffdrive.storage.savings import savings_report

    report = savings_report(catalogue, data_dir)
    print(f"Scanned places: {_size(report.before_bytes)}.")
    print(f"Freed so far: {_freed_words(report)}.")
    if report.open_proposals:
        plural = "" if report.open_proposals == 1 else "s"
        about = "about " if report.would_free_estimated else ""
        share = report.would_free_bytes / report.before_bytes if report.before_bytes else 0.0
        print(f"{report.open_proposals} open proposal{plural} could free {about}{_size(report.would_free_bytes)}, "
              f"{share:.1%} of the space.")
    else:
        print("No proposals are open.")
    print("If every duplicate were removed and every file with a smaller version replaced by it: "
          f"{_size(report.before_bytes)} -> {_size(report.after_bytes)}, with ffdrive's own data.")
    causes = dict(report.by_cause)
    repeated = causes.pop("repeated slides", 0)  # kept once in ffdrive's own data: never counted as freed
    for cause, bytes_ in causes.items():
        print(f"  {cause}: {_size(bytes_)}")
    print(f"Repeated slides stored once: {_size(repeated)}, in ffdrive's own data; not counted as freed.")
    print(f"ffdrive's own data: {_size(report.own_data_bytes)}.")
    if scenarios:
        for scenario in report.scenarios:
            est = " (estimated)" if scenario.estimated else ""
            print(f"Scenario — {scenario.name}: frees {_size(scenario.saved_bytes)} "
                  f"({scenario.saved_share:.1%} of {_size(scenario.before_bytes)}){est}")
        c = report.compute
        print(f"Processing vs storage (N5.1): {c.processed_files} processed ({c.processing_seconds:.1f}s measured, "
              f"{c.estimated_total_seconds:.1f}s est. total, ~EUR {c.compute_cost_eur:.4f} one-time) vs "
              f"~EUR {c.annual_storage_saved_eur:.4f}/year it could save.")
    return 0


def _freed_words(report) -> str:
    """What clean-up has freed from the scanned places, and how much of it the bin still holds."""
    if not report.freed_bytes:
        return "nothing"
    if report.cleaned_in_bin_freed_bytes:
        return (f"{_size(report.freed_bytes)}, {_size(report.cleaned_in_bin_freed_bytes)} of it in the bin, "
                "where it can still be restored")
    return f"{_size(report.freed_bytes)}, for good"


def _say_if_words_only(steps: list[dict]) -> None:
    from ffdrive.engines.embeddings.interface import MISSING

    if any(step.get("note") == "words only" for step in steps):
        print(f"Searched by words only: {MISSING}.", file=sys.stderr)


def _search(catalogue: Catalogue, args: argparse.Namespace) -> int:
    from ffdrive.search.outbox import drain_now
    from ffdrive.search.search import SearchUnavailable, search_pieces, where_of

    engines = _engines(args)
    drain_now(catalogue, engines.search_index)  # what was added a moment ago is found too
    try:
        result = search_pieces(catalogue, engines.search_index, engines.embeddings, " ".join(args.words),
                               principals=frozenset(args.principal))
    except SearchUnavailable as e:
        print(e, file=sys.stderr)
        return 2
    _say_if_words_only(result.steps)
    if not result.hits:
        print("Nothing found in the files you can open.")
    for n, hit in enumerate(result.hits, start=1):
        text = hit.spoken_text if hit.content_kind == "recording" and hit.spoken_text else hit.slide_text
        passage = next((line.strip() for line in text.splitlines() if line.strip()), "")
        print(f"{n}. {hit.name}, {where_of(hit)}: {passage[:160]}")
    return 0


def _ask(catalogue: Catalogue, args: argparse.Namespace) -> int:
    from ffdrive.search.ask import answer_question
    from ffdrive.search.outbox import drain_now
    from ffdrive.search.search import SearchUnavailable, where_of

    engines = _engines(args)
    drain_now(catalogue, engines.search_index)
    try:
        answer = answer_question(catalogue, engines.search_index, engines.embeddings, " ".join(args.words),
                                 principals=frozenset(args.principal), decision=engines.answers.decision,
                                 writer=engines.answers.writer)
    except SearchUnavailable as e:
        print(e, file=sys.stderr)
        return 2
    _say_if_words_only(answer.steps)
    if answer.status == "answered":
        print(answer.text, "", *(f"[{c.n}] {c.name}, {c.where} ({c.date_label})" for c in answer.citations), sep="\n")
        return 0
    print("Nothing in the files you can open answers this." if answer.status == "nothing_found" else answer.message)
    for n, hit in enumerate(answer.hits[:5], start=1):
        print(f"  {n}. {hit.name}, {where_of(hit)}")
    return 0


def _benchmark(catalogue: Catalogue, args: argparse.Namespace) -> int:
    from ffdrive.search.benchmark import format_report, run_benchmark
    from ffdrive.engines.answers.interface import AnswersUnavailable
    from ffdrive.search.outbox import drain_now
    from ffdrive.search.search import SearchUnavailable

    engines = _engines(args)
    drain_now(catalogue, engines.search_index)
    try:
        report = run_benchmark(catalogue, engines.search_index, engines.embeddings, args.path,
                               decision=engines.answers.decision, writer=engines.answers.writer,
                               principals=frozenset(args.principal) | {"*"})
    except (SearchUnavailable, AnswersUnavailable) as e:
        print(f"No benchmark: {e}", file=sys.stderr)
        return 2
    print(format_report(report))
    return 0


def _export(catalogue: Catalogue, args: argparse.Namespace) -> int:
    from ffdrive.search.export import build_clean_corpus, format_clean_export, write_bundle

    if args.format == "bundle":
        if args.out is None:
            print("a bundle is a zip file: give --out FILE.zip", file=sys.stderr)
            return 2
        args.out.parent.mkdir(parents=True, exist_ok=True)
        corpus = write_bundle(catalogue, args.out, data_dir=args.data, principals=frozenset(args.principal),
                              include_older_versions=args.include_older_versions)
    else:
        corpus = build_clean_corpus(
            catalogue,
            principals=frozenset(args.principal),
            include_older_versions=args.include_older_versions,
        )
        rendered = format_clean_export(corpus, args.format)
        if args.out is not None:
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_text(rendered, encoding="utf-8")
        else:
            sys.stdout.write(rendered)
    s = corpus.summary
    print(
        f"Exported {s.items} items, {s.passages} passages, {s.unique_slides} unique slides "
        f"({s.deduplicated_slide_uses} repeated slide appearances deduplicated, "
        f"{s.deduplicated_file_copies} duplicate file copies collapsed).",
        file=sys.stderr,
    )
    return 0


def parse_demo_personas(spec: str) -> dict[str, frozenset[str]]:
    """Parse 'Everyone=*|RAN Team=ran-team|HR & Legal=hr,ran-team' into {label: frozenset(principals)}."""
    personas: dict[str, frozenset[str]] = {}
    for raw_entry in spec.split("|"):
        entry = raw_entry.strip()
        if not entry:
            continue
        if "=" not in entry:
            raise ValueError(f"invalid --demo-personas entry '{entry}' (expected Name=p1,p2)")
        label, raw_principals = entry.split("=", 1)
        clean_label = label.strip()
        if not clean_label:
            raise ValueError("persona name cannot be empty")
        ps = frozenset(p.strip() for p in raw_principals.split(",") if p.strip()) | {"*"}
        personas[clean_label] = ps
    if not personas:
        raise ValueError("--demo-personas must list at least one persona")
    return personas


def _reindex(catalogue: Catalogue) -> int:
    from ffdrive.engines.search_index.interface import SearchUnavailable
    from ffdrive.search.outbox import reindex_all

    try:
        pieces = reindex_all(catalogue, _engines().search_index)
    except SearchUnavailable as e:
        print(e, file=sys.stderr)
        return 2
    print(f"The search index holds {pieces} piece{'' if pieces == 1 else 's'} again.")
    return 0


def _place_access(catalogue: Catalogue, name: str, principals: list[str]) -> int:
    from ffdrive.storage.inventory import Inventory, UnknownPlaceError

    try:
        touched = Inventory(catalogue).set_place_access(name, principals)
    except UnknownPlaceError as e:
        print(e, file=sys.stderr)
        return 1
    print(f"{name}: open to {', '.join(sorted(set(principals)))}; {touched} file{'' if touched == 1 else 's'} "
          f"affected.")
    return 0


def _access_log(catalogue: Catalogue, path: Path) -> int:
    from datetime import UTC, datetime

    from ffdrive.cleanup.propose import refresh_proposals
    from ffdrive.storage.importance import AccessLogRefused, import_access_log

    try:
        with path.open(encoding="utf-8-sig", newline="") as log:
            report = import_access_log(catalogue, log)
    except UnicodeDecodeError:
        print("the log is not text in UTF-8", file=sys.stderr)
        return 1
    except (AccessLogRefused, OSError) as e:
        print(e, file=sys.stderr)
        return 1
    refresh_proposals(catalogue, datetime.now(UTC))
    print(report.summary())
    return 0


def _index(catalogue: Catalogue, data_dir: Path) -> int:
    from ffdrive.engines.embeddings.interface import EmbedderUnavailable, downloads_allowed
    from ffdrive.search.pieces import rebuild_pieces
    from ffdrive.search.vectors import embed_pending

    built = 0
    for source in catalogue.sources():
        if not catalogue.pieces_of(source.id):  # processed before search existed
            rebuild_pieces(catalogue, source.id)
            built += 1
    print(f"{built} file{'' if built == 1 else 's'} given {'its' if built == 1 else 'their'} pieces")
    try:
        with downloads_allowed():  # the one command that may fetch the search model
            embedded = embed_pending(catalogue, _engines().embeddings, data_dir)
    except EmbedderUnavailable as e:
        print(f"No search vectors: {e}. Search still works by words.", file=sys.stderr)
        return 1
    print(f"{embedded} piece{'' if embedded == 1 else 's'} embedded")
    return 0


def _kg(catalogue: Catalogue) -> int:
    from datetime import UTC, datetime

    from ffdrive.engines.extractor.interface import ExtractorUnavailable
    from ffdrive.kg.service import extract_pending_kg, sync_kg_file_relations

    extractor = _engines().extractor
    pieces = accepted = rejected = 0
    try:
        while True:
            stats = extract_pending_kg(catalogue, extractor, batch_size=25)
            if stats.pieces_processed == 0:
                break
            pieces += stats.pieces_processed
            accepted += stats.relations_accepted
            rejected += stats.relations_rejected
    except ExtractorUnavailable as e:
        print(f"No knowledge-graph extraction: {e}", file=sys.stderr)
        return 1
    report = sync_kg_file_relations(catalogue, datetime.now(UTC))
    print(f"{pieces} piece{'' if pieces == 1 else 's'} extracted; "
          f"{accepted} relation{'' if accepted == 1 else 's'} accepted, {rejected} rejected; "
          f"{report.added} file link{'' if report.added == 1 else 's'} added")
    return 0


def _add_user(conn, name: str, role: str) -> int:
    """Make an account, asking for its password twice and never showing it. A name that cannot be used, or is taken,
    is refused before the password is asked."""
    from ffdrive.accounts import users

    try:
        name = users.clean_name(name)
        if users.find_user(conn, name) is not None:
            raise users.NameTaken(name)
        user = users.add_user(conn, name, _new_password(), role)
    except users.AccountRefused as refused:
        print(refused, file=sys.stderr)
        return 2
    print(f"Added {user.name}, {'an admin' if user.role == 'admin' else 'a user'}.")
    return 0


def _set_password(conn, name: str) -> int:
    """Give an account a new password, asked twice and never shown. The account is signed out everywhere."""
    from ffdrive.accounts import sessions, users

    try:
        user = users.find_user(conn, name)
        if user is None:
            raise users.UnknownUser(name.strip())
        password = _new_password()
        with conn.transaction():
            users.set_password(conn, user.name, password)
            sessions.end_all(conn, user.id)
    except users.AccountRefused as refused:
        print(refused, file=sys.stderr)
        return 2
    print(f"{user.name} has a new password and is signed out everywhere.")
    return 0


def _new_password() -> str:
    """A new password, typed twice without being shown. Refused as soon as it is too short, when the two differ, and
    when typing stops at a prompt (Ctrl+D or Ctrl+C), which then says so rather than showing a traceback."""
    from ffdrive.accounts import users

    try:
        password = getpass.getpass("Password: ")
        users.check_new_password(password)
        again = getpass.getpass("Password again: ")
    except (EOFError, KeyboardInterrupt):
        raise users.NotAccepted("no password given") from None
    if again != password:
        raise users.NotAccepted("the two passwords differ")
    return password


def _app(args: argparse.Namespace) -> int:
    import threading
    import webbrowser

    import uvicorn

    from ffdrive.accounts.users import all_users
    from ffdrive.web.app import create_app


    persona_map = None
    if args.demo_personas:
        try:
            persona_map = parse_demo_personas(args.demo_personas)
        except ValueError as wrong:
            print(f"--demo-personas: {wrong}", file=sys.stderr)
            return 2
    enforce_access = bool(args.principal or persona_map)
    url = f"http://127.0.0.1:{args.port}"
    web = create_app(data_dir=args.data, out_dir=args.out or args.data / "out", engines=_engines(args),
                     database_url=args.db, principals=frozenset(args.principal),
                     settings_path=default_settings_path(),
                     demo_personas=persona_map, enforce_library_access=enforce_access)
    with db.connect(args.db) as conn:  # no one can add files or accounts until an admin signs in
        if not any(user.role == "admin" for user in all_users(conn)):
            print(NO_ADMIN, file=sys.stderr)
    if not args.no_browser:
        threading.Timer(1.5, webbrowser.open, (url,)).start()
    print(f"ffdrive is running at {url} (press Ctrl+C to stop)")
    uvicorn.run(web, host="127.0.0.1", port=args.port, log_level="warning")  # this laptop only
    return 0


if __name__ == "__main__":
    sys.exit(main())
