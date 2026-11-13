from __future__ import annotations

import argparse
import getpass
import sys
from datetime import UTC, date, datetime, time
from pathlib import Path

# The ffdrive command imports this module when it starts, so only light modules are imported at the top; the rest of
# clean-up is imported inside the commands.

STATUSES = ("proposed", "approved", "done", "failed", "cancelled", "declined", "withdrawn", "restored")
STEPS = (1440, 1080, 720, 480, 360)  # as cleanup.measure.STEPS, not imported: the start stays light


def add_parser(commands) -> None:
    """ffdrive cleanup and its commands. On the command line the admin names everything: approving, declining and
    cancelling each take the marks' numbers."""
    cleanup = commands.add_parser("cleanup", help="propose, approve and carry out deletions and downgrades")
    sub = cleanup.add_subparsers(dest="cleanup_command", required=True)
    propose = sub.add_parser("propose", help="find what could go or be made smaller in the scanned places")
    propose.add_argument("--unchanged-days", type=int, default=None,
                         help="a file not changed for this many days seems no longer important (default: saved rule or 365)")
    listing = sub.add_parser("list", help="list the marks, the newest first")
    listing.add_argument("--status", choices=STATUSES, action="append",
                         help="only marks in this state; give it again for more states")
    mark = sub.add_parser("mark", help="mark one scanned file yourself")
    mark.add_argument("path", type=Path, metavar="PATH")
    _add_what(mark)
    choices = sub.add_parser("choices", help="list what a proposed mark can be changed to")
    choices.add_argument("id", type=int, metavar="ID")
    change = sub.add_parser("change", help="change a proposed mark to delete, or to another way of making it smaller")
    change.add_argument("id", type=int, metavar="ID")
    _add_what(change)
    for name, words in (("approve", "approve proposed marks"), ("decline", "decline proposed marks"),
                        ("cancel", "cancel approved marks before they are carried out")):
        command = sub.add_parser(name, help=words)
        command.add_argument("ids", type=int, nargs="+", metavar="ID")
        if name == "approve":
            when = command.add_mutually_exclusive_group()
            when.add_argument("--on", type=date.fromisoformat, metavar="YYYY-MM-DD",
                              help="the day to carry them out (default: 7 days for a deletion, 30 for a downgrade)")
            when.add_argument("--now", action="store_true",
                              help="make them due at once, so `ffdrive cleanup run` carries them out right away")
    notices = sub.add_parser("notices", help="show pre-clean-up notices grouped by file owner (8.10)")
    notices.add_argument("--owner", metavar="NAME", help="only notices for this owner")
    keep = sub.add_parser("keep", help="keep a marked file's original untouched (declines proposed, cancels approved)")
    keep.add_argument("ids", type=int, nargs="+", metavar="ID")
    leaver = sub.add_parser("leaver", help="inspect or propose clean-up for a departing person's files (8.4)")
    leaver.add_argument("--owner", metavar="NAME", help="the departing person's owner name on files")
    leaver.add_argument("--place", metavar="NAME", help="the departing person's personal drive or folder place")
    leaver.add_argument("--propose", action="store_true",
                        help="add delete proposals for copies that safely exist elsewhere; never touches only copies")
    important = sub.add_parser("important", help="lock a file as important so automatic clean-up leaves it alone (6.2)")
    important.add_argument("path", type=Path, metavar="PATH")
    important.add_argument("--clear", action="store_true", help="remove the important lock from the file")
    important.add_argument("--note", metavar="TEXT", help="optional reason kept with the lock")
    sub.add_parser("stats", help="show the estimated storage freed and how many files clean-up processes")
    sub.add_parser("run", help="carry out every approved mark whose day has come, and purge what the bin has kept "
                              "long enough")
    sub.add_parser("bin", help="list what waits in the bin, the space it holds, and until when each file can be "
                               "restored")
    restore = sub.add_parser("restore", help="put files back from the bin where they were")
    restore.add_argument("ids", type=int, nargs="+", metavar="ID", help="the marks that put them in the bin")
    settings = sub.add_parser("settings", help="show, or change, how long the bin keeps files")
    settings.add_argument("--copies-days", type=int, metavar="DAYS", help="for copies and empty files (default 30)")
    settings.add_argument("--replaced-days", type=int, metavar="DAYS",
                          help="for originals replaced by a smaller version (default 90)")


def _add_what(command) -> None:
    """What to do: delete, shrink, or keep only the text."""
    what = command.add_mutually_exclusive_group(required=True)
    what.add_argument("--delete", action="store_true",
                      help="delete it: a copy whose content another copy keeps, or an empty file; the only copy of "
                           "anything is never deleted")
    what.add_argument("--shrink", type=int, choices=STEPS, nargs="?", const=0, metavar="SIZE",
                      help="make the picture of a recording or a picture smaller, or the pictures in a PDF; SIZE is "
                           f"one of {', '.join(map(str, STEPS))} (default: one size smaller)")
    what.add_argument("--keep-text", action="store_true",
                      help="replace a processed recording with its smaller version: its text and slides, and its "
                           "sound when that was kept")


def _chosen(catalogue, args: argparse.Namespace, path: Path) -> tuple[str, str | None, int | None]:
    """What the command line asked for, as a mark's action, level and size. Keeping the text replaces a recording
    with its smaller version, at the level that version keeps."""
    from ffdrive.cleanup.propose import replacement_level

    if args.delete:
        return "delete", None, None
    if args.keep_text:
        return "downgrade", replacement_level(catalogue, path), None
    return "downgrade", "C", args.shrink or None


def main(catalogue, args: argparse.Namespace) -> int:
    from ffdrive.cleanup.carry import CleanupRefused, approve, cancel, decline, run_due
    from ffdrive.cleanup.marks import Marks, describe
    from ffdrive.cleanup.propose import MarkRefused, admin_proposal, change_mark, mark_choices, refresh_proposals
    from ffdrive.cleanup.stats import cleanup_stats
    from ffdrive.core.readable import size

    now = datetime.now(UTC)
    me = getpass.getuser()
    command = args.cleanup_command
    try:
        if command == "propose":
            report = refresh_proposals(catalogue, now, args.unchanged_days)
            print(f"{report.added} new, {report.updated} still standing, {report.withdrawn} withdrawn")
            _print(Marks(catalogue).all(("proposed",)))
            _print_headline(cleanup_stats(catalogue))
        elif command == "stats":
            _print_stats(cleanup_stats(catalogue))
        elif command == "list":
            _print(Marks(catalogue).all(tuple(args.status) if args.status else None))
        elif command == "mark":
            proposal = admin_proposal(catalogue, args.path, *_chosen(catalogue, args, args.path), now)
            _print([Marks(catalogue).add(proposal, me)])
        elif command == "choices":
            mark, found = mark_choices(catalogue, args.id)
            print(f"#{mark.id} {mark.path.name} can be changed to:")
            for proposal in found:
                now_chosen = " (now)" if (proposal.action, proposal.level, proposal.target) == (
                    mark.action, mark.level, mark.target) else ""
                freed = f"{'about ' if proposal.freed_estimated else ''}{size(proposal.freed_bytes)}"
                print(f"  {describe(proposal.action, proposal.level, proposal.target)}{now_chosen}, frees {freed}")
                print(f"    {proposal.effects}")
        elif command == "change":
            mark = Marks(catalogue).get(args.id)
            _print([change_mark(catalogue, args.id, *_chosen(catalogue, args, mark.path), me, now)])
        elif command == "approve":
            due = now if args.now else (datetime.combine(args.on, time(0), UTC) if args.on else None)
            _print(approve(catalogue, args.ids, me, now, due))
        elif command == "notices":
            from ffdrive.cleanup.notices import owner_notices

            found_notices = owner_notices(catalogue, owner=args.owner)
            if not found_notices:
                print("no owner notices")
            for index, notice in enumerate(found_notices):
                if index:
                    print()
                print(notice.message)
        elif command == "keep":
            from ffdrive.cleanup.notices import keep_original

            _print([keep_original(catalogue, mark_id, me, now) for mark_id in args.ids])
        elif command == "leaver":
            from ffdrive.cleanup.leaver import leaver_report, propose_leaver_cleanup

            if args.propose:
                report, added_marks = propose_leaver_cleanup(catalogue, owner=args.owner, place=args.place, by_whom=me)
                _print_leaver(report)
                print(f"\nProposed {len(added_marks)} clean-up mark(s):")
                _print(added_marks)
            else:
                _print_leaver(leaver_report(catalogue, owner=args.owner, place=args.place))
        elif command == "important":
            from ffdrive.cleanup.rules import mark_file_important

            updated = mark_file_important(catalogue, args.path, important=not args.clear, note=args.note,
                                          by_whom=me, now=now)
            state = f"important{f' ({updated.important_note})' if updated.important_note else ''}" if updated.important else "normal"
            print(f"{updated.place_name}: {updated.path} -> {state}")
        elif command == "decline":
            _print(decline(catalogue, args.ids, me))
        elif command == "cancel":
            _print(cancel(catalogue, args.ids, me, now))
        elif command == "bin":
            _print_bin(catalogue)
        elif command == "restore":
            from ffdrive.cleanup.bin import restore

            _print(restore(catalogue, args.ids, me, now))
        elif command == "settings":
            from ffdrive.cleanup.bin import bin_days, set_bin_days

            days = (set_bin_days(catalogue, copies=args.copies_days, replaced=args.replaced_days)
                    if args.copies_days is not None or args.replaced_days is not None else bin_days(catalogue))
            print(_keeps(days))
        else:
            _print(run_due(catalogue, args.data, now, me))
    except (MarkRefused, CleanupRefused) as refused:
        print(f"refused: {refused.reason}", file=sys.stderr)
        return 2
    except ValueError as wrong:  # a number of days the bin cannot keep files for
        print(f"refused: {wrong}", file=sys.stderr)
        return 2
    except KeyError as missing:
        print(f"refused: no mark {missing.args[0]}", file=sys.stderr)
        return 2
    return 0


def _print(marks) -> None:
    from ffdrive.core.readable import size

    if not marks:
        print("no marks")
    for mark in marks:
        freed = f"{'about ' if mark.freed_estimated else ''}{size(mark.freed_bytes)}"
        due = f", on {mark.due_at:%d %b %Y}" if mark.due_at and mark.status == "approved" else ""
        print(f"#{mark.id} {mark.status}{due}: {mark.what}, frees {freed}")
        print(f"  {mark.place_name}: {mark.path}")
        print(f"  why: {mark.reason}")
        print(f"  effects: {mark.effects}")
        if mark.outcome:
            print(f"  outcome: {mark.outcome}")


def _keeps(days: dict[str, int], who: str = "The bin") -> str:
    return (f"{who} keeps copies and empty files {days['copies']} days, and originals replaced by a smaller version "
            f"{days['replaced']} days.")


def _print_bin(catalogue) -> None:
    """What waits in the bin, the first put there first: each with its mark, its place, its size and when it goes."""
    from ffdrive.cleanup.bin import bin_days, held, held_bytes
    from ffdrive.core.readable import size

    entries = held(catalogue)
    print(f"The bin holds {size(held_bytes(catalogue))} in {_files(len(entries))}. {_keeps(bin_days(catalogue), 'It')}")
    for entry in entries:
        print(f"#{entry.mark_id} {entry.path.name}, {entry.place_name}, {size(entry.size_bytes)}, "
              f"kept until {entry.keep_until:%d %b %Y}: {entry.path}")


def _files(n: int) -> str:
    return f"{n} file" if n == 1 else f"{n} files"


def _stage_size(stage) -> str:
    from ffdrive.core.readable import size

    return f"{'about ' if stage.freed_estimated and stage.freed_bytes else ''}{size(stage.freed_bytes)}"


def _print_headline(stats) -> None:
    from ffdrive.core.readable import size

    freed = f"{'about ' if stats.freed_estimated and stats.freed_bytes else ''}{size(stats.freed_bytes)}"
    after = f"{'about ' if stats.freed_estimated and stats.freed_bytes else ''}{size(stats.after_bytes)}"
    if stats.scanned_files == 0 and stats.done.files == 0:
        detail = "nothing scanned yet"
    elif stats.before_bytes > 0:
        detail = f"{stats.saved_share:.1%} of {size(stats.before_bytes)}; {after} left after clean-up"
    else:
        detail = f"{size(stats.before_bytes)} scanned"
    print(f"Estimated storage freed: {freed} across {_files(stats.files)} ({detail})")


def _print_stats(stats) -> None:
    _print_headline(stats)
    print(f"  proposed: {_files(stats.proposed.files)}, {_stage_size(stats.proposed)}")
    print(f"  approved, waiting for their day: {_files(stats.approved.files)}, {_stage_size(stats.approved)}")
    print(f"  carried out: {_files(stats.done.files)}, {_stage_size(stats.done)}")


def _print_leaver(report) -> None:
    from ffdrive.core.readable import size

    who = " / ".join(part for part in (report.owner, report.place) if part)
    print(f"Leaver files for {who}: {_files(report.total_files)}, {size(report.total_bytes)}")
    print(f"  safe to remove (copies exist elsewhere): {_files(len(report.safe_to_remove))}, "
          f"frees {size(report.safe_freed_bytes)}")
    for item in report.safe_to_remove:
        marked = " [already marked]" if item.already_marked else ""
        print(f"    {item.place_name}: {item.path} ({size(item.size_bytes)}) — {item.reason}{marked}")
    print(f"  only copies — kept untouched for handover (N1.1): {_files(len(report.only_copies))}, "
          f"{size(report.only_copies_bytes)}")
    for item in report.only_copies:
        tags = ", ".join(tag for tag, on in (("important", item.important), ("indexed", item.in_library)) if on)
        suffix = f" [{tags}]" if tags else ""
        print(f"    {item.place_name}: {item.path} ({size(item.size_bytes)}){suffix}")
    if report.unreadable:
        print(f"  unreadable — needs admin review outside ffdrive (8.8): {_files(len(report.unreadable))}")
        for item in report.unreadable:
            print(f"    {item.place_name}: {item.path} ({item.note or 'unreadable'})")
