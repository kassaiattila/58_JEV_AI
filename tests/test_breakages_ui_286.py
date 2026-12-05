"""286 (plan 286, S2): the breakage tool runs the UI's tests, and puts back a breakage a stopped run left.

Plan 285's UI breakages had to be run by hand, because the tool ran pytest only; and when the machine stopped a
breakage run for memory, the breakage stayed in the source, because the copy that would have put it back lived only in
the stopped process. Now tests under `ui/` run with the UI's own vitest, read through its JSON report as pytest's codes
(failing tests catch, a file that cannot load or no test at all is an error). Before each breakage a note with the
file's original is written and removed once the file is back; the next `run`, `check` or `restore` puts a left
breakage back from it, but only when the file still holds exactly what the breakage made, or (311) only the beginning
of its original, as a write that stopped half way leaves it, while (316) the last commit holds that original.
Invented files in a temporary
folder and stand-in runners; one real vitest run where the UI's packages are installed.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from jav.core import lock
from jav.core.digest import text_sha256
from jav.devtools import breakages, preflight
from jav.devtools.breakages import NOTE, NOT_RUN, RUN_LOCK, TESTS_TIMEOUT_S, BreakageError

CODE = "def limit(n):\r\n    return n > 3\r\n"
BROKEN = CODE.replace("n > 3", "n >= 3")


def _entry(**over) -> dict:
    return {"id": "limit-edge", "file": "code.py", "old": "n > 3", "new": "n >= 3", "tests": ["tests/test_code.py"],
            "why": "the edge is excluded", **over}


def _kit(root: Path, entries: list[dict], name: str = "kit.json") -> Path:
    path = root / name
    path.write_text(json.dumps({"meta": {"stage": "000"}, "breakages": entries}), encoding="utf-8")
    return path


@pytest.fixture()
def repo(tmp_path: Path) -> Path:
    (tmp_path / "code.py").write_bytes(CODE.encode("utf-8"))
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_code.py").write_text("", encoding="utf-8")
    (tmp_path / "ui" / "src").mkdir(parents=True)
    (tmp_path / "ui" / "src" / "a.test.tsx").write_text("", encoding="utf-8")
    return tmp_path


def _code(root: Path) -> str:
    return (root / "code.py").read_bytes().decode("utf-8")


def _catching(root: Path):
    return lambda tests: (1, "1 failed") if ">= 3" in _code(root) else (0, "1 passed")


class _Interrupted(BaseException):
    """A stop without a message, as an interrupt by hand is (a real KeyboardInterrupt would end pytest itself)."""


# 316 (T-eszkoz-or-uto-311): the stand-ins several tests share, written once
def _put_back_fails(monkeypatch) -> list[str]:
    """The run's second write, the one that puts the file back, fails ("disk full"); the texts written are kept."""
    real = breakages._write
    writes: list[str] = []

    def write(path, text):
        writes.append(text)
        if len(writes) == 2:
            raise OSError("disk full")
        real(path, text)

    monkeypatch.setattr(breakages, "_write", write)
    return writes


def _note_cannot_be_removed(monkeypatch) -> None:
    real = Path.unlink

    def unlink(self, *args, **kwargs):
        if self.name == NOTE.name:
            raise PermissionError(13, "Access is denied", str(self))
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", unlink)


def _stopped_by(root: Path, stop: BaseException):
    """A runner whose clean run passes and whose run under the breakage is stopped by `stop`."""
    def runner(tests):
        if ">= 3" not in _code(root):
            return 0, "1 passed"  # the clean run before any breakage
        raise stop

    return runner


def _committed(monkeypatch, text: str | None) -> None:
    """The file's text in the last commit, as git would give it (the invented folder is no repository); None: git
    cannot say. 316 review: it answers only for the repository's own relative file name, as git would."""
    def committed(root, file):
        assert file == "code.py" and (Path(root) / file).is_file(), (root, file)
        if text is None:
            raise breakages.CommittedTextUnknown("invented: not a repository")
        return text

    monkeypatch.setattr(breakages, "committed_text", committed)


@pytest.mark.parametrize(("test", "ui"), [("ui/src/a.test.tsx", True), ("ui\\src\\a.test.tsx", True),
                                          ("tests/test_x.py", False), ("uix/a.test.ts", False)])
def test_a_test_under_ui_is_the_uis(test, ui) -> None:
    assert breakages.is_ui_test(test) is ui


def test_a_breakage_names_ui_or_python_tests_and_ui_tests_by_their_file(repo) -> None:
    mixed = _kit(repo, [_entry(tests=["tests/test_code.py", "ui/src/a.test.tsx"])])
    with pytest.raises(BreakageError, match="names UI and Python tests"):
        breakages.load([mixed], repo)
    node = _kit(repo, [_entry(tests=["ui/src/a.test.tsx::a case"])], "node.json")
    with pytest.raises(BreakageError, match="UI test by a node id"):
        breakages.load([node], repo)
    assert breakages.load([_kit(repo, [_entry(tests=["ui/src/a.test.tsx"])], "ui.json")], repo)[0].tests == (
        "ui/src/a.test.tsx",)


def _report(tmp_path: Path, data: object) -> Path:
    path = tmp_path / "vitest.json"
    path.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")
    return path


def _results(*files: tuple[str, int, int]) -> dict:
    """A vitest report: per file its status and how many tests passed and failed."""
    failed = sum(f for _, _, f in files)
    return {"numTotalTests": sum(p + f for _, p, f in files), "numFailedTests": failed,
            "testResults": [{"name": name, "status": "failed" if f else "passed", "message": "",
                             "assertionResults": [{"status": "passed"}] * p + [{"status": "failed"}] * f}
                            for name, p, f in files]}


def test_a_vitest_report_is_read_as_pytests_codes(tmp_path) -> None:
    assert breakages.vitest_code(_report(tmp_path, _results(("a", 3, 0))), 0) == 0
    assert breakages.vitest_code(_report(tmp_path, _results(("a", 2, 1), ("b", 1, 0))), 1) == breakages.FAILED
    assert breakages.vitest_code(_report(tmp_path, _results(("a", 3, 0))), 1) == NOT_RUN  # green report, red exit
    assert breakages.vitest_code(tmp_path / "missing.json", 1) == NOT_RUN
    assert breakages.vitest_code(_report(tmp_path, '{"numTotalTests": 3, "test'), 1) == NOT_RUN
    nothing = {"numTotalTests": 0, "numFailedTests": 0, "testResults": []}
    assert breakages.vitest_code(_report(tmp_path, nothing), 0) == NOT_RUN  # no test ran, even with a green exit
    unloadable = _results(("a", 0, 1))
    unloadable["testResults"].append({"name": "b", "status": "failed", "message": "Failed to resolve import",
                                      "assertionResults": []})
    assert breakages.vitest_code(_report(tmp_path, unloadable), 1) == NOT_RUN  # a file that cannot load: an error


def test_ui_tests_run_with_the_uis_own_vitest_in_the_ui_folder(repo, monkeypatch) -> None:
    run = breakages.vitest_runner(repo)
    assert run(["ui/src/a.test.tsx"]) == (NOT_RUN, "the UI's vitest is not installed in ui/node_modules (npm ci)")
    vitest = repo / "ui" / "node_modules" / ".bin" / "vitest.cmd"
    vitest.parent.mkdir(parents=True)
    vitest.write_text("", encoding="utf-8")
    seen = []

    def fake(cmd, *, timeout, cwd, env=None):
        seen.append((cmd, cwd, timeout))
        report = next(a.split("=", 1)[1] for a in cmd if a.startswith("--outputFile.json="))
        Path(report).write_text(json.dumps(_results(("a", 1, 1))), encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 1, "FAIL src/a.test.tsx\n", "")

    monkeypatch.setattr(preflight, "_bounded", fake)
    assert run(["ui/src/a.test.tsx", "ui\\src\\b.test.ts"]) == (breakages.FAILED, "FAIL src/a.test.tsx\n")
    [(cmd, cwd, timeout)] = seen
    assert cmd[0] == str(vitest) and cmd[1] == "run" and cwd == repo / "ui" and timeout == TESTS_TIMEOUT_S
    assert cmd[-2:] == ["src/a.test.tsx", "src/b.test.ts"] and "--maxWorkers=2" in cmd


def test_tests_past_their_time_limit_are_an_error_of_the_breakage(repo, monkeypatch) -> None:
    """A breakage that makes the code loop would hold the run, its breakage and the lock for good."""
    limits = []

    def bounded(cmd, *, timeout, cwd, env=None):
        limits.append(timeout)
        if ">= 3" in _code(repo):
            return subprocess.CompletedProcess(cmd, preflight.TIMED_OUT, "", "stopped after 15 minutes without finishing")
        return subprocess.CompletedProcess(cmd, 0, "1 passed", "")

    monkeypatch.setattr(preflight, "_bounded", bounded)
    [outcome] = breakages.run(breakages.load([_kit(repo, [_entry()])], repo), root=repo, check_git=False)
    assert outcome.status == "error" and "stopped after 15 minutes" in outcome.detail
    assert limits == [TESTS_TIMEOUT_S, TESTS_TIMEOUT_S] and _code(repo) == CODE


def test_each_breakages_tests_go_to_their_own_runner(repo, monkeypatch) -> None:
    seen: list[tuple[str, list[str]]] = []
    monkeypatch.setattr(breakages, "pytest_runner", lambda root: lambda tests: seen.append(("pytest", list(tests))) or (0, ""))
    monkeypatch.setattr(breakages, "vitest_runner", lambda root: lambda tests: seen.append(("vitest", list(tests))) or (0, ""))
    run = breakages.default_runner(repo)
    run(["ui/src/a.test.tsx"])
    run(["tests/test_code.py"])
    assert seen == [("vitest", ["ui/src/a.test.tsx"]), ("pytest", ["tests/test_code.py"])]


def test_a_run_without_a_given_runner_sends_ui_breakages_to_vitest(repo, monkeypatch) -> None:
    seen: list[str] = []

    def vitest(root):
        def run(tests):
            seen.append(_code(root))
            return (1, "1 failed") if ">= 3" in _code(root) else (0, "1 passed")
        return run

    monkeypatch.setattr(breakages, "vitest_runner", vitest)
    monkeypatch.setattr(breakages, "pytest_runner", lambda root: lambda tests: pytest.fail("no Python test here"))
    kit = _kit(repo, [_entry(tests=["ui/src/a.test.tsx"])])
    [outcome] = breakages.run(breakages.load([kit], repo), root=repo, check_git=False)
    assert outcome.caught and seen == [CODE, BROKEN]


def test_a_note_with_the_original_is_kept_while_a_breakage_is_applied(repo) -> None:
    notes = []

    def runner(tests):
        if (repo / NOTE).exists():
            notes.append(json.loads((repo / NOTE).read_text(encoding="utf-8")))
        return (1, "1 failed") if ">= 3" in _code(repo) else (0, "1 passed")

    [outcome] = breakages.run(breakages.load([_kit(repo, [_entry()])], repo), root=repo, runner=runner, check_git=False)
    assert outcome.caught and _code(repo) == CODE and not (repo / NOTE).exists()
    [note] = notes  # none during the unbroken run, one while broken
    assert note["file"] == "code.py" and note["id"] == "limit-edge" and note["original"] == CODE
    assert note["broken_sha256"] == text_sha256(BROKEN)


def test_the_note_is_written_before_the_file_is_broken(repo, monkeypatch) -> None:
    real = breakages._write

    def write(path, text):
        if text == BROKEN:
            assert json.loads((repo / NOTE).read_text(encoding="utf-8"))["original"] == CODE
        real(path, text)

    monkeypatch.setattr(breakages, "_write", write)
    [outcome] = breakages.run(breakages.load([_kit(repo, [_entry()])], repo), root=repo, runner=_catching(repo),
                              check_git=False)
    assert outcome.caught


def test_a_failed_write_back_keeps_the_note(repo, monkeypatch) -> None:
    _put_back_fails(monkeypatch)
    with pytest.raises(BreakageError, match=r"code\.py cannot be written back after the breakage limit-edge \(OSError\): "
                                            + PUT_BACK_WHOLE) as refused:  # 311: named, never a traceback
        breakages.run(breakages.load([_kit(repo, [_entry()])], repo), root=repo, runner=_catching(repo), check_git=False)
    assert isinstance(refused.value.__cause__, OSError) and "disk full" in str(refused.value.__cause__)
    assert json.loads((repo / NOTE).read_text(encoding="utf-8"))["original"] == CODE


def test_a_run_s_note_that_cannot_be_removed_is_refused_by_name(repo, monkeypatch) -> None:
    """311 (T-eszkoz-or-uto-309): the run put the file back; its note that cannot be removed is said, as the restore's."""
    _note_cannot_be_removed(monkeypatch)
    with pytest.raises(BreakageError, match=r"the note of this breakage run cannot be removed \(.+in-progress\.json, "
                                            r"PermissionError\): its file is back; delete the note by hand; the run "
                                            r"ended here: run the kit again"):
        breakages.run(breakages.load([_kit(repo, [_entry()])], repo), root=repo, runner=_catching(repo), check_git=False)
    assert _code(repo) == CODE and (repo / NOTE).exists()


def test_a_run_s_note_gone_meanwhile_is_no_refusal(repo) -> None:
    """311: a note already gone when the file is back (removed by hand meanwhile) ends nothing, as before 311."""
    def runner(tests):
        (repo / NOTE).unlink(missing_ok=True)  # also called once clean, before any note
        return _catching(repo)(tests)

    [outcome] = breakages.run(breakages.load([_kit(repo, [_entry()])], repo), root=repo, runner=runner, check_git=False)
    assert outcome.caught and _code(repo) == CODE and not (repo / NOTE).exists()


def test_a_failed_write_back_names_what_stopped_the_run(repo, monkeypatch) -> None:
    """311: when the tests themselves stopped the run, the refusal of the failed put-back names that too."""
    _put_back_fails(monkeypatch)
    runner = _stopped_by(repo, RuntimeError("invented: the tests could not start"))
    with pytest.raises(BreakageError, match=r"code\.py cannot be written back after the breakage limit-edge \(OSError; "
                                            r"the run had been stopped by RuntimeError: invented: the tests could not "
                                            r"start\): " + PUT_BACK_WHOLE):
        breakages.run(breakages.load([_kit(repo, [_entry()])], repo), root=repo, runner=runner, check_git=False)
    assert (repo / NOTE).exists()


@pytest.mark.parametrize("cut", [0, 12], ids=["emptied", "cut-short"])
def test_a_put_back_that_stopped_half_way_is_put_back_whole(repo, monkeypatch, cut) -> None:
    """311 (T-eszkoz-or-uto-309): the file is opened for writing first, so a write that fails may leave it empty or
    holding only the beginning of its original; the next run puts the whole original back, while (316) the original
    is what the last commit holds."""
    _left_by_a_stopped_run(repo)
    _committed(monkeypatch, CODE)
    (repo / "code.py").write_bytes(CODE.encode("utf-8")[:cut])
    assert breakages.restore_left(repo) == ("code.py held only the beginning of its original after the breakage "
                                            "limit-edge (a write that stopped half way, or a cut made by hand); the "
                                            "whole original is put back")
    assert _code(repo) == CODE and not (repo / NOTE).exists()


def test_a_file_whose_bytes_cannot_be_read_either_is_refused_by_name(repo, monkeypatch) -> None:
    """311 (T-eszkoz-or-uto-309): not text, and its bytes cannot be read for the cut-short check: both named, nothing
    put back, the note kept."""
    _left_by_a_stopped_run(repo)
    (repo / "code.py").write_bytes(b"def limit(n):\n    return n \xff 3\n")

    def refused(self):
        raise PermissionError(13, "Access is denied", str(self))

    with monkeypatch.context() as scoped:  # never `undo()`: it takes the shared patches away (conftest)
        scoped.setattr(Path, "read_bytes", refused)
        with pytest.raises(BreakageError, match=r"code\.py cannot be read after a stopped run left the breakage "
                                                r"limit-edge in it \(UnicodeDecodeError, then PermissionError\): "
                                                r"nothing put back; " + ORIGINAL_IS) as refused_by:
            breakages.restore_left(repo)
    assert isinstance(refused_by.value.__cause__, PermissionError)
    assert (repo / NOTE).exists() and (repo / "code.py").read_bytes() == b"def limit(n):\n    return n \xff 3\n"


def test_a_cut_short_file_that_cannot_be_written_is_refused_by_name(repo, monkeypatch) -> None:
    _left_by_a_stopped_run(repo)
    _committed(monkeypatch, CODE)
    (repo / "code.py").write_bytes(CODE.encode("utf-8")[:12])

    def refused(path, text):
        raise PermissionError(13, "Access is denied", str(path))

    monkeypatch.setattr(breakages, "_write", refused)
    with pytest.raises(BreakageError, match=r"code\.py cannot be written to put back its original \(PermissionError\): "
                                            + PUT_BACK_WHOLE):
        breakages.restore_left(repo)
    assert (repo / NOTE).exists()


@pytest.mark.parametrize(("stop", "said"), [(RuntimeError("invented: the tests could not start"),
                                             "RuntimeError: invented: the tests could not start"),
                                            (_Interrupted(), "_Interrupted")], ids=["message", "no-message"])
def test_a_run_s_note_refusal_names_what_stopped_the_run(repo, monkeypatch, stop, said) -> None:
    """311: the file is back, the note cannot be removed, and the tests had stopped the run: the refusal names it.
    316 (T-eszkoz-or-uto-311): a stop without a message (an interrupt by hand) is named by its kind alone."""
    _note_cannot_be_removed(monkeypatch)
    with pytest.raises(BreakageError, match=r"the run ended here \(stopped by " + said + r"\): run the kit again"):
        breakages.run(breakages.load([_kit(repo, [_entry()])], repo), root=repo, runner=_stopped_by(repo, stop),
                      check_git=False)
    assert _code(repo) == CODE


def test_a_put_back_cut_inside_a_character_is_put_back_whole(repo, monkeypatch) -> None:
    original = "def limit(n):  # \u00e9l\r\n    return n > 3\r\n"
    _committed(monkeypatch, original.replace("\r\n", "\n"))  # 316 review: the blob holds LF (eol=lf), the file CRLF
    (repo / "code.py").write_bytes(original.encode("utf-8"))
    [b] = breakages.load([_kit(repo, [_entry()], "left.json")], repo)
    breakages._note(repo, b, original, original.replace("n > 3", "n >= 3"))
    raw = original.encode("utf-8")
    (repo / "code.py").write_bytes(raw[:raw.index("\u00e9".encode("utf-8")) + 1])  # half of a two-byte character
    assert breakages.restore_left(repo).endswith("the whole original is put back")
    assert _code(repo) == original and not (repo / NOTE).exists()


def test_the_command_says_a_failed_write_back_and_exits_refused(repo, monkeypatch, capsys) -> None:
    """311: through the command, the refusal is a line and exit code 2, never a stack trace."""
    real = breakages._write
    writes = []

    def write(path, text):
        writes.append(text)
        if len(writes) == 2:
            raise OSError("disk full")
        real(path, text)

    monkeypatch.setattr(breakages, "_write", write)
    monkeypatch.setattr(breakages, "uncommitted", lambda files, root: [])  # no git in the invented folder
    kit = _kit(repo, [_entry()])
    code = breakages.main(["run", str(kit)], root=repo, runner=_catching(repo))
    out = capsys.readouterr()
    assert code == 2 and "refused: code.py cannot be written back after the breakage limit-edge (OSError)" in out.out + out.err


def _left_by_a_stopped_run(root: Path) -> None:
    """What a run stopped while a breakage was applied leaves: the note, and the breakage in the file."""
    [b] = breakages.load([_kit(root, [_entry()], "left.json")], root)
    breakages._note(root, b, CODE, BROKEN)
    (root / "code.py").write_bytes(BROKEN.encode("utf-8"))


def test_the_next_run_puts_a_left_breakage_back_first(repo, capsys) -> None:
    _left_by_a_stopped_run(repo)
    [outcome] = breakages.run(breakages.load([_kit(repo, [_entry()])], repo), root=repo, runner=_catching(repo),
                              check_git=False)
    assert outcome.caught and _code(repo) == CODE and not (repo / NOTE).exists()
    assert capsys.readouterr().out == "note: code.py put back: a stopped run had left the breakage limit-edge in it\n"


def test_a_file_changed_after_the_stop_is_not_put_back(repo) -> None:
    _left_by_a_stopped_run(repo)
    later = "def limit(n):\r\n    return n >= 4  # someone's later work\r\n"
    (repo / "code.py").write_bytes(later.encode("utf-8"))
    with pytest.raises(BreakageError, match=r"changed after a stopped run left the breakage limit-edge in it: nothing "
                                            r"put back"):  # 316 review: not a cut, so no committed-text clause
        breakages.restore_left(repo)
    assert _code(repo) == later and (repo / NOTE).exists()  # nothing lost either way


def test_a_file_deleted_after_the_stop_is_not_made_again(repo) -> None:
    _left_by_a_stopped_run(repo)
    (repo / "code.py").unlink()
    with pytest.raises(BreakageError, match="changed after a stopped run"):
        breakages.restore_left(repo)
    assert not (repo / "code.py").exists() and (repo / NOTE).exists()


ORIGINAL_IS = (r"its original is the 'original' of .+in-progress\.json: if the file is empty or cut short, put that "
               r"back whole; if it holds later work, undo the breakage by hand; then delete the note")
PUT_BACK_WHOLE = (r"it may hold the breakage or only part of its text now; its original is the 'original' of "
                  r".+in-progress\.json: put that back whole by hand, then delete the note")


def test_a_stopped_run_s_file_that_is_not_text_is_refused_by_name(repo) -> None:
    """307 (T-eszkoz-or-uto-301), 309: here beside the other refusals; the whole message, where the original is."""
    _left_by_a_stopped_run(repo)
    (repo / "code.py").write_bytes(b"def limit(n):\n    return n \xff 3\n")
    with pytest.raises(BreakageError, match=r"code\.py cannot be read after a stopped run left the breakage limit-edge "
                                            r"in it \(UnicodeDecodeError\): nothing put back; " + ORIGINAL_IS):  # 311: no cut-short original either
        breakages.restore_left(repo)
    assert (repo / NOTE).exists()  # the note keeps the original


def test_a_stopped_run_s_file_that_cannot_be_opened_is_refused_by_name(repo, monkeypatch) -> None:
    _left_by_a_stopped_run(repo)

    def refused(path):
        raise PermissionError(13, "Access is denied", str(path))

    monkeypatch.setattr(breakages, "_read", refused)
    with pytest.raises(BreakageError, match=r"cannot be read after a stopped run .* \(PermissionError\): nothing put "
                                            r"back; " + ORIGINAL_IS):
        breakages.restore_left(repo)
    assert (repo / NOTE).exists()


def test_a_stopped_run_s_file_that_cannot_be_written_is_refused_by_name(repo, monkeypatch) -> None:
    """309 (T-eszkoz-or-uto-307): putting the file back is refused by name too; the note keeps the original."""
    _left_by_a_stopped_run(repo)

    def refused(path, text):
        raise PermissionError(13, "Access is denied", str(path))

    monkeypatch.setattr(breakages, "_write", refused)
    with pytest.raises(BreakageError, match=r"code\.py cannot be written to put back the breakage limit-edge a stopped "
                                            r"run left in it \(PermissionError\): " + PUT_BACK_WHOLE):
        breakages.restore_left(repo)
    assert _code(repo) == BROKEN and (repo / NOTE).exists()


@pytest.mark.parametrize("already_back", [False, True], ids=["put-back", "already-back"])
def test_a_note_that_cannot_be_removed_is_refused_by_name(repo, monkeypatch, already_back) -> None:
    """309 (T-eszkoz-or-uto-307): the file is back; a note that cannot be removed is said, never a traceback."""
    _left_by_a_stopped_run(repo)
    _committed(monkeypatch, CODE)
    if already_back:
        (repo / "code.py").write_bytes(CODE.encode("utf-8"))
    _note_cannot_be_removed(monkeypatch)
    with pytest.raises(BreakageError, match=r"the note of a stopped breakage run cannot be removed \(.+in-progress\.json, "
                                            r"PermissionError\): its file is back; delete the note by hand"):
        breakages.restore_left(repo)
    assert _code(repo) == CODE and (repo / NOTE).exists()


def test_a_file_already_back_only_loses_its_note(repo) -> None:
    _left_by_a_stopped_run(repo)
    (repo / "code.py").write_bytes(CODE.encode("utf-8"))
    assert breakages.restore_left(repo) == "code.py was already back after a stopped run; its note is removed"
    assert not (repo / NOTE).exists() and breakages.restore_left(repo) is None


@pytest.mark.parametrize("note", ['{"file": "code.py", "orig', '{"file": "code.py"}',
                                  '{"file": "code.py", "original": 3, "broken_sha256": "x"}'])
def test_an_unreadable_note_is_refused(repo, note) -> None:
    (repo / NOTE).parent.mkdir(parents=True)
    (repo / NOTE).write_text(note, encoding="utf-8")
    with pytest.raises(BreakageError, match="cannot be read"):
        breakages.restore_left(repo)


def test_a_note_naming_a_file_outside_the_folder_is_refused(repo) -> None:
    (repo / NOTE).parent.mkdir(parents=True)
    (repo / NOTE).write_text(json.dumps({"file": "../elsewhere.py", "original": "", "broken_sha256": "x"}),
                             encoding="utf-8")
    with pytest.raises(BreakageError, match="outside the repository"):
        breakages.restore_left(repo)


def test_one_breakage_run_at_a_time_in_a_folder(repo) -> None:
    held = lock.hold(repo / RUN_LOCK)
    try:
        with pytest.raises(BreakageError, match="another breakage run"):
            breakages.run(breakages.load([_kit(repo, [_entry()])], repo), root=repo, runner=_catching(repo),
                          check_git=False)
        assert breakages.main(["restore"], root=repo) == 2
    finally:
        lock.release(held)
    assert _code(repo) == CODE


def test_the_restore_command_puts_back_or_says_why_not(repo, capsys) -> None:
    assert breakages.main(["restore"], root=repo) == 0
    assert capsys.readouterr().out == "no breakage left by a stopped run\n"
    _left_by_a_stopped_run(repo)
    assert breakages.main(["restore"], root=repo) == 0 and _code(repo) == CODE
    assert "put back" in capsys.readouterr().out
    _left_by_a_stopped_run(repo)
    (repo / "code.py").write_bytes(b"other\r\n")
    assert breakages.main(["restore"], root=repo) == 2
    assert capsys.readouterr().out.startswith("refused: code.py changed after a stopped run")


def test_the_check_puts_a_left_breakage_back_before_it_counts_lines(repo, capsys, monkeypatch) -> None:
    monkeypatch.setattr(breakages, "uncommitted", lambda files, root: [])  # the folder is no repository
    _left_by_a_stopped_run(repo)
    _kit(repo, [_entry()])
    assert breakages.main(["check", "kit.json"], root=repo) == 0
    assert capsys.readouterr().out.splitlines() == [
        "note: code.py put back: a stopped run had left the breakage limit-edge in it",
        "1 breakage(s), every line in place"]


def test_the_check_goes_on_beside_a_running_breakage_run(repo, capsys, monkeypatch) -> None:
    monkeypatch.setattr(breakages, "uncommitted", lambda files, root: [])
    _kit(repo, [_entry()])
    held = lock.hold(repo / RUN_LOCK)
    try:
        assert breakages.main(["check", "kit.json"], root=repo) == 0
    finally:
        lock.release(held)
    assert capsys.readouterr().out.splitlines() == [
        "note: another breakage run is going in this folder; the breakage it applies shows as left",
        "1 breakage(s), every line in place"]


@pytest.mark.slow
def test_a_real_vitest_run_passes_a_green_file_and_names_a_missing_one() -> None:
    root = Path(__file__).resolve().parent.parent
    if preflight.local_bin(root / "ui", "vitest") is None:
        pytest.skip("the UI's packages are not installed")
    run = breakages.vitest_runner(root)
    code, output = run(["ui/src/lastWriterRequests285.test.ts"])
    assert code == 0, output[-500:]
    assert run(["ui/src/noSuchFile286.test.ts"])[0] == NOT_RUN


@pytest.mark.parametrize(("committed", "why"), [
    (None, r"git cannot say what the last commit holds: invented: not a repository"),
    ("def limit(n):\r\n", r"and its committed text is not the original now")], ids=["no-git", "a-cut-committed-since"])
def test_a_cut_short_file_is_put_back_only_while_the_commit_holds_the_original(repo, monkeypatch, committed, why) -> None:
    """316 (T-eszkoz-or-uto-311): the beginning of the original is put back whole only while the last commit holds the
    original (a run starts on committed files): a cut committed since, or a folder git cannot speak for, is refused,
    with nothing written and the note kept."""
    _left_by_a_stopped_run(repo)
    _committed(monkeypatch, committed)
    cut = "def limit(n):\r\n"
    (repo / "code.py").write_bytes(cut.encode("utf-8"))
    with pytest.raises(BreakageError, match=r"code\.py changed after a stopped run left the breakage limit-edge in it "
                                            r"\(" + why + r"\): nothing put back; " + ORIGINAL_IS):
        breakages.restore_left(repo)
    assert _code(repo) == cut and (repo / NOTE).exists()


def test_the_committed_text_is_the_last_commit_s(tmp_path, monkeypatch) -> None:
    """316: read from git as the file is read (UTF-8, its own line endings); CommittedTextUnknown, with git's reason,
    for a file never committed or outside a repository. 317 (T-uto-316): the cut is staged too, so the index differs
    from the last commit and only the last commit's text passes."""
    run = lambda *args: subprocess.run(["git", *args], cwd=tmp_path, capture_output=True, check=True)  # noqa: E731
    for name in ("LC_ALL", "LANGUAGE"):  # 317 review: git's own reason in English, whatever the machine's language
        monkeypatch.setenv(name, "C")
    with pytest.raises(breakages.CommittedTextUnknown, match=r"git show failed: .*not a git repository"):
        breakages.committed_text(tmp_path, "code.py")  # not a repository yet
    run("init", "-q")
    run("config", "user.email", "invented@example.invalid")
    run("config", "user.name", "Invented")
    run("config", "core.autocrlf", "false")
    text = "def limit(n):  # \u00e9l\r\n    return n > 3\n"
    (tmp_path / "code.py").write_bytes(text.encode("utf-8"))
    run("add", "code.py")
    run("commit", "-q", "-m", "invented")
    (tmp_path / "code.py").write_bytes(b"def limit(n):\n")  # the working file cut since: the commit still holds it all
    run("add", "code.py")  # and the cut staged: the index holds the cut, the last commit the whole text
    assert breakages.committed_text(tmp_path, "code.py") == text
    with pytest.raises(breakages.CommittedTextUnknown, match=r"git show failed: .*(does not exist|exists on disk)"):
        breakages.committed_text(tmp_path, "other.py")


def test_a_missing_git_or_a_committed_file_that_is_not_text_is_named(tmp_path, monkeypatch) -> None:
    """316 review: git that cannot start, and a blob that is not UTF-8, are named, never a traceback."""
    def missing(*args, **kwargs):
        raise FileNotFoundError(2, "No such file", "git")

    monkeypatch.setattr(breakages.subprocess, "run", missing)
    with pytest.raises(breakages.CommittedTextUnknown, match=r"git could not start \(FileNotFoundError\)"):
        breakages.committed_text(tmp_path, "code.py")
    monkeypatch.setattr(breakages.subprocess, "run",
                        lambda *a, **k: subprocess.CompletedProcess(a, 0, stdout=b"\xff\xfe", stderr=b""))
    with pytest.raises(breakages.CommittedTextUnknown, match="not UTF-8 text"):
        breakages.committed_text(tmp_path, "code.py")


@pytest.mark.parametrize("name", ["code.py", "pkg/code.py"], ids=["top", "sub-folder"])
def test_a_cut_short_file_is_put_back_in_a_real_repository(tmp_path, name) -> None:
    """316 review: through restore_left, with real git, as a run leaves it (the file committed, then cut short); 317
    (T-uto-316): in a sub-folder too, as every real kit names one (git reads the path with forward slashes)."""
    run = lambda *args: subprocess.run(["git", *args], cwd=tmp_path, capture_output=True, check=True)  # noqa: E731
    run("init", "-q")
    run("config", "user.email", "invented@example.invalid")
    run("config", "user.name", "Invented")
    run("config", "core.autocrlf", "false")
    (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / name).write_bytes(CODE.encode("utf-8"))
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_code.py").write_text("", encoding="utf-8")
    run("add", name)
    run("commit", "-q", "-m", "invented")
    [b] = breakages.load([_kit(tmp_path, [_entry(file=name)], "left.json")], tmp_path)
    breakages._note(tmp_path, b, CODE, BROKEN)
    (tmp_path / name).write_bytes(CODE.encode("utf-8")[:12])
    assert breakages.restore_left(tmp_path).endswith("the whole original is put back")
    assert (tmp_path / name).read_bytes().decode("utf-8") == CODE and not (tmp_path / NOTE).exists()


@pytest.mark.parametrize(("stop", "said"), [(RuntimeError("invented"), "RuntimeError: invented"),
                                            (KeyboardInterrupt(), "KeyboardInterrupt"),
                                            (RuntimeError("  "), "RuntimeError")])
def test_a_stop_is_named_by_its_kind_and_its_message_when_it_has_one(stop, said) -> None:
    """316 (T-eszkoz-or-uto-311): no dangling colon for a stop without a message."""
    assert breakages.stopped_by(stop) == said
