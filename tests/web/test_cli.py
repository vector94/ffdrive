import getpass
import subprocess
import sys

import psycopg
import pytest

from conftest import place_with, unreachable
from decks import make_bloated_pdf, make_pptx
from ffdrive.accounts import sessions
from ffdrive.accounts.users import add_user, all_users, check
from ffdrive.cli import main
from ffdrive.core.readable import size as readable
from ffdrive.engines import available


def test_cannot_open(db, samples, tmp_path, capsys):
    assert main(["--data", str(tmp_path / "data"), "process", str(samples.broken)]) == 2
    assert "cannot open" in capsys.readouterr().err


def test_process_passes_the_level_asked_for(db, samples, tmp_path, monkeypatch, capsys):
    from ffdrive.processing.package import PackageReport

    asked = {}

    def fake(path, **kwargs):
        asked.update(kwargs)
        return PackageReport(tmp_path / "Kick off.ffdrive", 1000, 10)

    monkeypatch.setattr("ffdrive.processing.recordings.process_recording", fake)
    assert main(["--data", str(tmp_path / "data"), "process", "--level", "B", str(samples.video)]) == 0
    assert asked["level"] == "B"
    assert main(["--data", str(tmp_path / "data"), "process", str(samples.video)]) == 0
    assert asked["level"] == "A"


def test_pdf_add_reports_copies(db, samples, tmp_path, capsys):
    main(["--data", str(tmp_path / "data"), "pdf", "add", str(samples.pdf), str(samples.pdf_copy)])
    out = capsys.readouterr().out
    assert "Roadmap.pdf: 4 slides added" in out and "Roadmap (1).pdf: already in the catalogue" in out


def test_add_takes_documents_and_pictures_into_the_package_folder_given(db, documents, tmp_path, capsys):
    args = ["--data", str(tmp_path / "data"), "add", "--out", str(tmp_path / "packages")]
    assert main([*args, str(documents.files[".odp"]), str(documents.files[".gif"])]) == 0
    assert capsys.readouterr().out.splitlines() == ["Roadmap.odp: 4 slides added", "Picture.gif: 1 slide added"]
    assert sorted(p.name for p in (tmp_path / "packages").iterdir()) == ["Picture.ffdrive", "Roadmap.ffdrive"]


def test_add_sends_pdfs_and_decks_to_their_own_steps(db, samples, tmp_path, capsys, no_libreoffice):
    deck = make_pptx(tmp_path / "Radio.pptx", [("Radio 4490", ["Chip X9"], ""), ("Thermal", ["Fan 40%"], "")])
    assert main(["--data", str(tmp_path / "data"), "add", str(samples.pdf), str(deck)]) == 0
    out = capsys.readouterr().out
    assert "Roadmap.pdf: 4 slides added" in out and "Kept as it is" in out  # as `pdf add` does: its smaller copy
    assert "Radio.pptx: 2 slides added" in out  # as `pptx add` does


def test_add_refuses_a_file_that_is_not_read_page_by_page(db, samples, tmp_path, capsys):
    assert main(["--data", str(tmp_path / "data"), "add", str(samples.video)]) == 2
    assert capsys.readouterr().err == f"cannot add: {samples.video}: not a PDF, PowerPoint deck, document or picture\n"


def test_add_cannot_open_a_broken_file(db, tmp_path, capsys):
    bad = tmp_path / "broken.pdf"; bad.write_bytes(b"not a pdf")
    assert main(["--data", str(tmp_path / "data"), "add", str(bad)]) == 2
    assert "cannot open" in capsys.readouterr().err


def test_add_reports_a_password_protected_pdf(db, locked_pdf, tmp_path, capsys):
    assert main(["--data", str(tmp_path / "data"), "add", str(locked_pdf)]) == 2
    err = capsys.readouterr().err
    assert "cannot open" in err and "password" in err


def test_pdf_add_makes_a_smaller_copy_and_says_so(db, tmp_path, capsys):
    pdf = make_bloated_pdf(tmp_path / "Bloated.pdf")
    assert main(["--data", str(tmp_path / "data"), "pdf", "add", str(pdf)]) == 0
    out = capsys.readouterr().out
    assert "Bloated.pdf: 6 slides added" in out and "Rewrote the PDF more compactly" in out
    assert f"Smaller copy: {tmp_path / 'data' / 'out' / 'Bloated.ffdrive'}" in out


def test_pdf_add_says_when_a_pdf_is_kept_as_it_is(db, samples, tmp_path, capsys):
    main(["--data", str(tmp_path / "data"), "pdf", "add", "--out", str(tmp_path / "out"), str(samples.pdf)])
    assert "Kept as it is: rewriting it would not make it smaller" in capsys.readouterr().out


def test_pptx_add_adds_each_slide_and_reports_copies(db, tmp_path, capsys, no_libreoffice):
    deck = make_pptx(tmp_path / "Radio.pptx", [("Radio 4490", ["Chip X9"], ""), ("Thermal", ["Fan 40%"], "")])
    copy = tmp_path / "Radio (1).pptx"
    copy.write_bytes(deck.read_bytes())
    assert main(["--data", str(tmp_path / "data"), "pptx", "add", str(deck), str(copy)]) == 0
    captured = capsys.readouterr()
    assert "Radio.pptx: 2 slides added" in captured.out and "Radio (1).pptx: already in the catalogue" in captured.out
    assert "LibreOffice is not installed" in captured.err


def test_pptx_add_cannot_open_a_broken_file(db, tmp_path, capsys):
    bad = tmp_path / "broken.pptx"
    bad.write_bytes(b"not a deck")
    assert main(["--data", str(tmp_path / "data"), "pptx", "add", str(bad)]) == 2
    assert "cannot open" in capsys.readouterr().err


def test_the_command_line_says_how_to_start_postgres(monkeypatch, capsys, tmp_path):
    monkeypatch.setenv("FFDRIVE_DATABASE_URL", "postgresql://ffdrive:x@127.0.0.1:1/ffdrive")
    assert main(["--data", str(tmp_path), "pdf", "add", "a.pdf"]) == 2
    assert "docker compose up -d postgres" in capsys.readouterr().err


def test_a_malformed_address_gives_a_message_and_no_traceback(capsys, tmp_path):
    bad = "postgresql://ffdrive:s3cr%zzet@127.0.0.1:5433/ffdrive"
    assert main(["--db", bad, "--data", str(tmp_path), "pdf", "add", "a.pdf"]) == 2
    err = capsys.readouterr().err
    assert "not valid" in err and "Traceback" not in err and "s3cr" not in err


def test_the_app_says_how_to_start_postgres(monkeypatch, capsys, tmp_path):
    monkeypatch.setenv("FFDRIVE_DATABASE_URL", "postgresql://ffdrive:x@127.0.0.1:1/ffdrive")
    assert main(["--data", str(tmp_path), "app", "--no-browser"]) == 2
    assert "docker compose up -d postgres" in capsys.readouterr().err


def test_a_connection_lost_during_a_command_gives_the_plain_message(db, tmp_path, capsys, monkeypatch):
    def lost(*args, **kwargs):
        raise psycopg.OperationalError("consuming input failed: server closed the connection unexpectedly")

    monkeypatch.setattr("ffdrive.storage.scan.scan_place", lost)  # such as the database stopping during a long scan
    assert main(["--data", str(tmp_path / "data"), "scan", str(tmp_path), "--name", "Team site"]) == 2
    assert capsys.readouterr().err == unreachable(db) + "\n"


def test_scan_lists_the_files_of_a_place(db, samples, tmp_path, capsys):
    folder = place_with(tmp_path / "team", samples.pdf, notes="minutes")
    assert main(["scan", str(folder), "--name", "Team site", "--kind", "shared_site"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0].startswith("Team site: 2 files (2 new, 0 changed, 0 removed)")
    assert any(line.startswith("  pdf: 1 file, ") for line in lines)


def test_scan_names_each_folder_it_cannot_open(db, tmp_path, capsys):
    folder = place_with(tmp_path / "team", notes="minutes")
    (folder / "HR").mkdir()
    (folder / "HR").chmod(0)
    try:
        assert main(["scan", str(folder), "--name", "Team site"]) == 0
    finally:
        (folder / "HR").chmod(0o700)
    lines = capsys.readouterr().out.splitlines()
    assert lines[:2] == ["Team site: 1 file (1 new, 0 changed, 0 removed), 0 empty, 0 unreadable",
                         f"  cannot open folder: {(folder / 'HR').resolve()} (Permission denied)"]


def test_scan_lists_the_empty_files_and_those_that_cannot_be_read_with_why(db, locked_pdf, tmp_path, capsys):
    other = place_with(tmp_path / "other")
    (other / "blank.txt").touch()  # another place's: not listed after this scan
    team = place_with(tmp_path / "team", locked_pdf, notes="minutes")
    (team / "untitled.txt").touch()
    data = ["--data", str(tmp_path / "data")]
    assert main([*data, "scan", str(other), "--name", "Other"]) == 0
    capsys.readouterr()
    assert main([*data, "scan", str(team), "--name", "Team site"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == "Team site: 3 files (3 new, 0 changed, 0 removed), 1 empty, 1 unreadable"
    assert lines[-2:] == [f"  cannot be read: {(team / 'Locked roadmap.pdf').resolve()} (password-protected)",
                          f"  empty: {(team / 'untitled.txt').resolve()}"]


def test_scan_keeps_the_kind_of_a_place_unless_one_is_given(db, cat, tmp_path):
    folder = place_with(tmp_path / "team", notes="minutes")

    def kind():
        return cat.connection.execute("SELECT kind FROM places WHERE name = 'Team site'").fetchone()[0]

    assert main(["scan", str(folder), "--name", "Team site", "--kind", "shared_site"]) == 0
    assert main(["scan", str(folder), "--name", "Team site"]) == 0 and kind() == "shared_site"
    assert main(["scan", str(folder), "--name", "Team site", "--kind", "personal_drive"]) == 0
    assert kind() == "personal_drive"


def test_scan_says_why_it_refuses_a_folder(db, tmp_path, capsys):
    (tmp_path / "a" / "sub").mkdir(parents=True)
    (tmp_path / "b").mkdir()
    assert main(["scan", str(tmp_path / "gone"), "--name", "Team"]) == 2
    assert "no such folder" in capsys.readouterr().err
    assert main(["scan", str(tmp_path / "a"), "--name", "Team"]) == 0
    assert main(["scan", str(tmp_path / "b"), "--name", "Team"]) == 2
    assert "a place called 'Team' already scans" in capsys.readouterr().err
    assert main(["scan", str(tmp_path / "a" / "sub"), "--name", "Sub"]) == 2
    assert "inside the place 'Team'" in capsys.readouterr().err


def test_scan_never_passes_an_unexpected_error_off_as_a_refusal(db, tmp_path, monkeypatch):
    folder = place_with(tmp_path / "team", notes="minutes")

    def fail(path):
        raise UnicodeEncodeError("utf-8", "\udc80", 0, 1, "surrogates not allowed")  # a bug, not a refusal

    monkeypatch.setattr("ffdrive.storage.scan.sha256_of", fail)
    with pytest.raises(UnicodeEncodeError):
        main(["--data", str(tmp_path / "data"), "scan", str(folder), "--name", "Team site"])


def test_forget_forgets_a_place_but_never_touches_its_files(db, tmp_path, capsys):
    team = place_with(tmp_path / "team", notes="minutes")
    (team / "empty.txt").touch()
    data = ["--data", str(tmp_path / "data")]
    assert main([*data, "scan", str(team), "--name", "Team site"]) == 0
    capsys.readouterr()
    assert main([*data, "forget", "Team site"]) == 0
    assert capsys.readouterr().out == "Forgot the place 'Team site' and its 2 files. The files on disk are untouched.\n"
    assert (team / "notes.txt").exists() and (team / "empty.txt").exists()
    assert main([*data, "forget", "Team site"]) == 2
    assert capsys.readouterr().err == "no place called 'Team site'\n"


def test_duplicates_lists_each_group_with_the_copy_to_keep_first(db, samples, tmp_path, capsys):
    team = place_with(tmp_path / "team", samples.pdf)
    home = place_with(tmp_path / "home", samples.pdf_copy)
    assert main(["scan", str(team), "--name", "Team site", "--kind", "shared_site"]) == 0
    assert main(["scan", str(home), "--name", "Personal drive", "--kind", "personal_drive"]) == 0
    capsys.readouterr()
    assert main(["duplicates"]) == 0
    size = samples.pdf.stat().st_size  # a few KB
    assert capsys.readouterr().out.splitlines() == [
        f"Roadmap.pdf: 2 copies, {size / 1000:.1f} KB extra, same bytes",
        f"  keep Team site: {(team / 'Roadmap.pdf').resolve()}",
        f"  copy Personal drive: {(home / 'Roadmap (1).pdf').resolve()}"]


def test_duplicates_says_when_there_are_none(db, capsys):
    assert main(["duplicates"]) == 0
    assert capsys.readouterr().out == "no duplicate files\n"


def test_savings_prints_the_size_before_and_after_and_what_saves_it(db, cat, samples, tmp_path, capsys):
    team = place_with(tmp_path / "team", samples.pdf)
    home = place_with(tmp_path / "home", samples.pdf_copy)
    assert main(["scan", str(team), "--name", "Team site", "--kind", "shared_site"]) == 0
    assert main(["scan", str(home), "--name", "Personal drive", "--kind", "personal_drive"]) == 0
    (tmp_path / "data" / "slides").mkdir(parents=True)
    (tmp_path / "data" / "slides" / "1.png").write_bytes(bytes(1_500_000))  # nothing scanned uses it: left out
    capsys.readouterr()
    assert main(["--data", str(tmp_path / "data"), "savings"]) == 0
    size, own = samples.pdf.stat().st_size, cat.own_table_bytes()  # the PDF is a few KB
    before, after = 2 * size, size + own
    assert capsys.readouterr().out.splitlines() == [
        f"Scanned places: {readable(before)}.",
        "Freed so far: nothing.",
        f"1 open proposal could free {readable(size)}, 50.0% of the space.",
        "If every duplicate were removed and every file with a smaller version replaced by it: "
        f"{readable(before)} -> {readable(after)}, with ffdrive's own data.",
        f"  duplicates: {readable(size)}",
        "  smaller versions: 0.0 B",
        "  precise compression: 0.0 B",
        "Repeated slides stored once: 0.0 B, in ffdrive's own data; not counted as freed.",
        f"ffdrive's own data: {readable(own)}."]


def test_the_catalogue_from_before_postgres_gets_a_notice_and_stays_where_it_is(db, tmp_path, capsys):
    data = tmp_path / "data"
    data.mkdir()
    assert main(["--data", str(data), "duplicates"]) == 0
    assert capsys.readouterr().err == ""  # no notice without it
    (data / "catalogue.db").write_bytes(b"SQLite format 3\x00")
    assert main(["--data", str(data), "duplicates"]) == 0
    assert capsys.readouterr().err == (
        f"{data / 'catalogue.db'} is the catalogue from before Postgres; ffdrive no longer reads it. Move it away, "
        "with the data folder's slides, pages and thumbnails, to start clean.\n")
    assert (data / "catalogue.db").read_bytes() == b"SQLite format 3\x00"  # never moved or changed


def test_the_command_line_module_never_loads_opencv():
    # The speech step's fresh process re-runs the `ffdrive` script, which imports this module.
    code = "import sys, ffdrive.cli; sys.exit('cv2' in sys.modules)"
    assert subprocess.run([sys.executable, "-c", code]).returncode == 0


def test_the_app_listens_on_this_laptop_only(db, tmp_path, monkeypatch):
    import uvicorn
    seen = {}
    monkeypatch.setattr(uvicorn, "run", lambda app, **kw: seen.update(kw))
    assert main(["--data", str(tmp_path / "data"), "app", "--no-browser"]) == 0
    assert seen["host"] == "127.0.0.1"


@pytest.mark.slow
def test_process_end_to_end(db, samples, tmp_path, capsys):
    data = str(tmp_path / "data")
    main(["--data", data, "add", str(samples.pdf)])
    assert main(["--data", data, "process", str(samples.video), "--model", "tiny.en"]) == 0
    out = capsys.readouterr().out
    assert "Kick off.mp4:" in out and "saved" in out and "Kick off.ffdrive" in out


def test_the_command_lines_model_overrides_the_settings(db, samples, tmp_path, monkeypatch):
    from ffdrive.processing.package import PackageReport
    settings = tmp_path / "ffdrive.toml"
    settings.write_text('[options.speech.faster_whisper]\nmodel = "a"\n')
    monkeypatch.setenv("FFDRIVE_SETTINGS", str(settings))
    asked = []

    def fake(path, *, engines, **kwargs):
        asked.append(engines.settings.options_for("speech", engines.settings.engine("speech")))
        return PackageReport(tmp_path / "Kick off.ffdrive", 1000, 10)

    monkeypatch.setattr("ffdrive.processing.recordings.process_recording", fake)
    data = str(tmp_path / "data")
    assert main(["--data", data, "process", "--model", "tiny.en", str(samples.video)]) == 0
    assert main(["--data", data, "process", str(samples.video)]) == 0
    assert asked == [{"model": "tiny.en"}, {"model": "a"}]


def test_an_engine_that_does_not_exist_stops_the_command_line_with_the_names_there_are(db, tmp_path, monkeypatch,
                                                                                      capsys):
    settings = tmp_path / "ffdrive.toml"
    settings.write_text('[engines]\nvideo = "nope"\n')
    monkeypatch.setenv("FFDRIVE_SETTINGS", str(settings))
    assert main(["--data", str(tmp_path / "data"), "savings"]) == 2
    there_are = ", ".join(available("video"))  # every video engine there is, by name
    assert f"no video engine called nope; there are: {there_are}" in capsys.readouterr().err


NO_ADMIN = "No admin yet: make one with 'ffdrive add-user NAME --admin'"


def typed(monkeypatch, *answers: str) -> list[str]:
    """getpass answers these in turn, never showing them; returns what it was asked, as it is asked."""
    asked, replies = [], iter(answers)

    def ask(prompt="Password: ", stream=None):
        asked.append(prompt)
        return next(replies)

    monkeypatch.setattr(getpass, "getpass", ask)
    return asked


def test_add_user_asks_for_the_password_twice_and_never_shows_it(db, cat, monkeypatch, capsys):
    asked = typed(monkeypatch, "correct horse", "correct horse")
    assert main(["add-user", " Ada ", "--admin"]) == 0
    out, err = capsys.readouterr()
    assert len(asked) == 2 and "correct horse" not in out + err
    assert out == "Added Ada, an admin.\n"
    assert check(cat.connection, "Ada", "correct horse").role == "admin"
    typed(monkeypatch, "battery staple", "battery staple")
    assert main(["add-user", "Grace"]) == 0
    assert capsys.readouterr().out == "Added Grace, a user.\n"
    assert check(cat.connection, "Grace", "battery staple").role == "user"


def test_add_user_exits_2_on_a_taken_name_a_short_password_or_two_passwords_that_differ(db, cat, monkeypatch, capsys):
    add_user(cat.connection, "Ada", "correct horse", "admin")
    asked = typed(monkeypatch)
    assert main(["add-user", "Ada"]) == 2
    assert capsys.readouterr().err == "a user called Ada already exists\n" and asked == []  # before any password
    assert main(["add-user", "  "]) == 2
    assert capsys.readouterr().err == "give the user a name\n" and asked == []
    assert main(["add-user", "ffdrive", "--admin"]) == 2
    assert capsys.readouterr().err == "the name ffdrive is kept for ffdrive itself\n" and asked == []
    asked = typed(monkeypatch, "1234567")  # refused at once, without asking again
    assert main(["add-user", "Grace"]) == 2
    assert capsys.readouterr().err == "a password needs at least 8 characters\n" and len(asked) == 1
    typed(monkeypatch, "correct horse", "correct horsf")
    assert main(["add-user", "Grace"]) == 2
    out, err = capsys.readouterr()
    assert err == "the two passwords differ\n" and "correct hors" not in out + err
    assert [user.name for user in all_users(cat.connection)] == ["Ada"]


def stopping(monkeypatch, *answers) -> None:
    """getpass answers these in turn; an exception among them is raised instead, as Ctrl+D (EOFError) and Ctrl+C
    (KeyboardInterrupt) raise it at a prompt."""
    replies = iter(answers)

    def ask(prompt="Password: ", stream=None):
        answer = next(replies)
        if isinstance(answer, BaseException):
            raise answer
        return answer

    monkeypatch.setattr(getpass, "getpass", ask)


def run(argv: list[str]) -> int:
    """main(argv); a stop that escapes the command fails the test, rather than ending the whole test run."""
    try:
        return main(argv)
    except (EOFError, KeyboardInterrupt) as escaped:
        pytest.fail(f"{type(escaped).__name__} escaped the command, with a traceback")


@pytest.mark.parametrize("stop", [EOFError, KeyboardInterrupt])
def test_stopping_at_a_password_prompt_says_so_and_changes_nothing(db, cat, monkeypatch, capsys, stop):
    stopping(monkeypatch, stop())  # at the first prompt
    assert run(["add-user", "Ada", "--admin"]) == 2
    assert capsys.readouterr().err == "no password given\n" and all_users(cat.connection) == []
    add_user(cat.connection, "Ada", "correct horse", "admin")
    stopping(monkeypatch, "battery staple", stop())  # at the second
    assert run(["set-password", "Ada"]) == 2
    assert capsys.readouterr().err == "no password given\n"
    assert check(cat.connection, "Ada", "correct horse") is not None


def test_set_password_changes_it_and_signs_the_account_out_everywhere(db, cat, monkeypatch, capsys):
    ada = add_user(cat.connection, "Ada", "correct horse", "admin")
    tokens = [sessions.start(cat.connection, ada.id) for _ in range(2)]
    asked = typed(monkeypatch, "battery staple", "battery staple")
    assert main(["set-password", "Ada"]) == 0
    out, err = capsys.readouterr()
    assert len(asked) == 2 and "battery staple" not in out + err
    assert out == "Ada has a new password and is signed out everywhere.\n"
    assert check(cat.connection, "Ada", "battery staple") == ada
    assert check(cat.connection, "Ada", "correct horse") is None
    assert [sessions.find(cat.connection, token) for token in tokens] == [None, None]


def test_set_password_exits_2_for_a_name_no_one_has_a_short_password_or_two_that_differ(db, cat, monkeypatch,
                                                                                       capsys):
    add_user(cat.connection, "Ada", "correct horse", "admin")
    asked = typed(monkeypatch)
    assert main(["set-password", "Grace"]) == 2
    assert capsys.readouterr().err == "no user called Grace\n" and asked == []
    typed(monkeypatch, "short")
    assert main(["set-password", "Ada"]) == 2
    assert capsys.readouterr().err == "a password needs at least 8 characters\n"
    typed(monkeypatch, "battery staple", "battery stapler")
    assert main(["set-password", "Ada"]) == 2
    assert capsys.readouterr().err == "the two passwords differ\n"
    assert check(cat.connection, "Ada", "correct horse") is not None


def test_the_app_says_how_to_make_an_admin_while_there_is_none(db, cat, tmp_path, monkeypatch, capsys):
    import uvicorn
    monkeypatch.setattr(uvicorn, "run", lambda app, **kw: None)
    command = ["--data", str(tmp_path / "data"), "app", "--no-browser"]
    assert main(command) == 0
    assert NO_ADMIN in capsys.readouterr().err.splitlines()  # no accounts at all
    add_user(cat.connection, "Bo", "correct horse", "user")
    assert main(command) == 0
    assert NO_ADMIN in capsys.readouterr().err.splitlines()  # a user, but no one to manage the files or the accounts
    add_user(cat.connection, "Ada", "correct horse", "admin")
    assert main(command) == 0
    assert NO_ADMIN not in capsys.readouterr().err


def test_access_log_prints_what_it_recorded(db, tmp_path, capsys):
    log = tmp_path / "audit.csv"
    log.write_text("path,time\n/elsewhere/x.pdf,2026-11-10T09:00:00Z\n", encoding="utf-8")
    assert main(["access-log", str(log)]) == 0
    assert capsys.readouterr().out == (
        "Read 1 line: 0 openings recorded, 0 already known, 1 for files not scanned, such as /elsewhere/x.pdf.\n"
    )

    bad = tmp_path / "bad.csv"
    bad.write_text("wrong,columns\n", encoding="utf-8")
    assert main(["access-log", str(bad)]) == 1
    assert capsys.readouterr().err == (
        "the log needs a first line naming its columns, with path and time; user may be there too\n"
    )
