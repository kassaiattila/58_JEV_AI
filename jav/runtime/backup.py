"""Store backup (063, decision of 2026-09-29: operational basics): a consistent copy of the SQLite store, even while
the service and the worker are running.

A plain file copy of a WAL-mode store that is being written can produce a corrupt copy, so we use SQLite's own backup
procedure (`Connection.backup`), and the integrity check (`PRAGMA integrity_check`) runs on the copy. The backup goes
under `store/backups/<timestamp>/` (not in git: `store/`), with a `manifest.json` beside it (size, check). The latest
`keep` backups are kept and older ones are deleted (only our own timestamped folders).

064 (decision of 2026-09-29): a daily scheduled backup (`scheduled`, driven by the `backup` section of
`configs/service.json`); after the local backup, a copy goes to a second location (NAS); the copy is verified by content
hash, and there too the latest `keep` backups are kept. A copy failure does not invalidate the local backup, but it is
visible. The result of every run (failed ones too) is written to `backup-status.json`, which the UI shows
(Settings › System).

070 D-mentés (decision of 2026-09-30): the internal working documents (`jav/core/doc_scope.py`: handoffs, plans, reports,
backlog, decisions log…) have lived locally without version control since 2026-09-29, so with `with_docs` a compressed
archive is also written into the backup folder (`internal-docs.zip`, with names relative to the project root). The
archive's check decides the backup's validity just as the store's does; the hash check of the copy in the second
location covers it too.

Source instances (the unchanging copies of the documents added to work packages, `jav/documents/source_instances.py`) go into
one shared `sources/` folder beside the timestamped backup folders, in the local root and in the second location alike:
each instance is copied once, checked against its content hash (its file name), and never pruned, because instances
never change. A damaged instance is not copied and is named in the manifest.

090 (audit of 2026-10-02, N05): the check starts from the instances the saved store copy refers to (`required`), not
only from the files found in the instance folder. A referenced instance that is missing or damaged in the store but
already verified in the backup is `preserved`; one that is in neither is `missing`, which fails the backup (it could
not be restored), names the instances in the status line and stops pruning in both locations. The store copy itself
is valid, so it still goes to the second location, without pruning there.

231 (the owner's decision of 2026-10-25, after a deleted project folder): with `with_env` the machine's local settings
(`.env` and any other `.env.*` file at the project root except the tracked `.env.example`: the keys and the second
backup location) go into the backup folder as `local-env.zip`, so a machine can be set up again from the backup alone.
The archive holds the keys unencrypted, like the store holds personal data; the manifest names the files only, never a
value. Its check counts like the internal documents' check, and the hash check of the copy covers it too.

288: the judgement service's saved answers (`runs/cache/`, what a free measurement answers from) go into the backup
folder as `answer-cache.zip`. They were never backed up, and the folder once emptied with no cause found: every golden
set measured before that had no earlier answer left, and only a paid measurement could bring them back.

292: each backup counts the archive's answers by kind (`answer_kind`: JEV's in the folder itself, each other judgement
service's in its own folder, the kept GPT answers under `answers/<provider>/`; the model versions record and the
too-large marks are no answers). A kind an earlier good backup still holds but the new one does not (the folder, or a
part of it, emptied) is told in the log and the manifest (`answers_lost`, with the newest backup still holding it),
and that backup is kept from pruning, here and at the second place, by every backup while the kind is missing. The
earlier archives are read themselves, so a backup made before 292 counts too; one that cannot be read at that
moment (its archive, a look at it, or its manifest while it holds an archive: a refused read, say at the second place)
is named (`answers_unsure`) and kept from pruning while it cannot be read, since it may be the only holder (293: the
command then ends with 3 too). To end it, unpack the named backup's archive into its folder: `answer-cache.zip`
into `runs/cache/`, or for a `native/<kind>` (305) `native-answers.zip` into `store/native/provider_cache/` (or delete
that backup by hand when the answers were removed on purpose). Only a kind gone whole is told: one cut down to a few
answers (a few asked again after the folder emptied) is not.

Restore (manual, after stopping the service and the worker): copy the saved `jav.sqlite` back under `store/`, the
`sources/` folder back to `store/sources/`, unpack `native-artifacts.zip` into `store/`, `native-answers.zip` into
`store/native/provider_cache/`, `answer-cache.zip` into `runs/cache/`, and `internal-docs.zip` and `local-env.zip` into the project root; details: `docs/guides/SETUP.md`,
"Backup, restore and logs".
285 (the owner's decision of 2026-12-01): with `with_docs`, further internal document folders kept outside this
project (a development method plugin's, say) go into the backup folder too, one archive each (`extra-docs-<n>.zip`,
names relative to the folder; the manifest names the folder). They come from the `JAV_BACKUP_EXTRA_DOCS` environment
variable, so a machine-specific path stays out of the tracked config.
286 (the owner's decisions of 2026-12-01): a further folder that is missing, is a file, holds the backups, cannot be
read whole or holds a linked sub-folder is a warning of the backup, never its failure: the backup is done with the
warning named (`warnings`, with a code the UI translates), older backups are pruned as usual, here and at the second
location, but the newest good backup of the same kind that holds a good copy of that folder is always kept
(`last_good`). A failed backup (the store, the internal documents, the local settings or the sources, or a further
folder's archive that the backup's own place could not write or that fails its own check) is kept for looking into it,
but only the newest `FAILED_KEEP` of a kind whose manifest says so: older failed ones are removed, after a failed
backup too. `check_extra_docs` checks the further folders without backing anything up, reading the local settings file
afresh (the daily backup is a process of its own and reads it at its start, while the service keeps what it read at
its own); a name the real environment sets wins over the file, as at a process's start.
"""

from __future__ import annotations

import errno
import hashlib
import json
import logging
import os
import re
import shutil
import time
import sqlite3
import zipfile
from collections import Counter
from collections.abc import Collection, Mapping, Sequence
from contextlib import closing
from datetime import datetime
from pathlib import Path
from typing import Any

from jav.documents import source_instances
from jav.core import answer_store, cfg, config, doc_scope, store
from jav.core.config import PROJECT_ROOT
from jav.core.digest import file_sha256 as _sha256

KEEP = 7
FAILED_KEEP = 3  # 286 (the owner's decision of 2026-12-01): the newest failed backups of a kind, kept to look into
FURTHER = "further"  # 286: the `part` of a further folder's manifest entry: its problem is a warning, not a failure
EXTRA_DOCS_FIX = ("fix the JAV_BACKUP_EXTRA_DOCS line in the local settings: each folder must exist, be readable whole "
                  "and hold neither a linked sub-folder nor the backups; until then the backup leaves it out, with a "
                  "warning (check it with: python -m jav.cli backup --check)")
STATUS_FILE = "backup-status.json"
DOCS_ARCHIVE = "internal-docs.zip"
ENV_ARCHIVE = "local-env.zip"
ENV_TEMPLATE = ".env.example"  # tracked, holds no value: not part of the local settings
EXTRA_DOCS_ENV = "JAV_BACKUP_EXTRA_DOCS"
EXTRA_DOCS_ARCHIVE = "extra-docs-{n}.zip"
SOURCES_DIR = "sources"
NATIVE_ARCHIVE = "native-artifacts.zip"
# 302 (the owner's decision of 2026-12-04): the native path's judgement answers (`store/native/provider_cache/`)
NATIVE_ANSWERS_ARCHIVE = "native-answers.zip"
ANSWERS_ARCHIVE = "answer-cache.zip"  # 288: the judgement service's saved answers (`runs/cache/`); 290: with the kept
# GPT answers (`runs/cache/answers/`, `jav/core/answer_store.py`)
# 305 (T-estimate-uto-302): the native answers' kinds are counted as `native/<kind>`, so a kind gone from either folder
# is told and its newest holder kept from pruning (292), and the two folders' kinds of the same name stay apart
NATIVE_KIND_PREFIX = "native/"
ANSWER_ARCHIVES = ((ANSWERS_ARCHIVE, ""), (NATIVE_ANSWERS_ARCHIVE, NATIVE_KIND_PREFIX))


def archive_of_kind(kind: str) -> str:
    """305: the backup archive that holds a kind of saved answer (as `answers_lost` names it)."""
    return NATIVE_ANSWERS_ARCHIVE if kind.startswith(NATIVE_KIND_PREFIX) else ANSWERS_ARCHIVE


def folder_of_kind(kind: str, *, store_path: Path, answers_dir: Path) -> Path:
    """309 (T-estimate-uto-305): the folder a kind of saved answer lives in, beside `archive_of_kind`: a native kind's
    beside the store (`native_results.provider_cache_dir`), any other in the judgement service's answer folder."""
    from jav.documents import native_results  # imported where used, as the module's other uses are

    return native_results.provider_cache_dir(store_path) if kind.startswith(NATIVE_KIND_PREFIX) else answers_dir

_STAMP = re.compile(r"^\d{8}-\d{6}(-\d+)?$")
PART_STALE_S = 3600  # 272 (K5): a `.part` copy older than this was left by a stopped run
REMOVING = ".removing"  # 287: an old backup is renamed to `<stamp>.removing` before it is removed
PART = ".part"  # 265, 272: a copy is written under `<name>.part`, checked, then put in place in one step (317: one name)
log = logging.getLogger("jav.runtime.backup")


def default_root() -> Path:
    """Root of the local backups: next to the store, `store/backups`."""
    return store.current_path().parent / "backups"


def backup(*, out_root: Path | None = None, with_burr: bool = False, keep: int | None = None,
           copy_to: Path | None = None, with_docs: bool = False, docs_root: Path | None = None,
           with_env: bool = False, env_root: Path | None = None, kind: str = "manual",
           extra_docs: Sequence[Path] | None = None) -> dict[str, Any]:
    """Back up the store (and, on request, the flow-state store and the internal working documents), with an optional
    copy to a second location. The manifest is kept both in the backup folder and in the status file; on failure the
    status file records the error.

    066: without `keep`, the daily backup's retention applies (`configured_keep`; previously a manual backup pruned to 7
    in the same folder where the daily one keeps 14). After a backup that fails its integrity check there is no pruning
    and no copying.
    070: `with_docs` also backs up the internal documents from under `docs_root` (the project root by default).
    160 (review R-6): `kind` (`manual`, or `scheduled` for the daily one) goes into the manifest, and `keep` counts only
    the backups of the same kind, so manual backups never push out the daily ones (`_prune`).
    231: `with_env` also backs up the local settings files from `env_root` (the project root by default).
    285: with `with_docs`, the further document folders `extra_docs` too (`configured_extra_docs` by default)."""
    if kind not in KINDS:
        raise ValueError(f"unknown backup kind: {kind}")
    root = Path(out_root) if out_root else default_root()
    keep = keep if keep is not None else configured_keep()
    try:
        extra = (configured_extra_docs() if extra_docs is None else list(extra_docs)) if with_docs else []
        held = [root, *([Path(copy_to)] if copy_to else [])]  # 285: a further folder must not hold these
        manifest = _local(root, with_burr=with_burr, keep=keep, docs_root=(docs_root or PROJECT_ROOT) if with_docs else None,
                          env_root=(env_root or PROJECT_ROOT) if with_env else None, kind=kind, extra_docs=extra,
                          held=held, answers_dir=config.CACHE_DIR)
    except Exception as exc:
        _write_status(root, {"created_at": _now(), "ok": False, "error": f"{type(exc).__name__}: {exc}"})
        log.exception("backup failed")
        raise
    if not copy_to:
        manifest["copy"] = None
    elif manifest["store_ok"]:  # 090: a valid store copy goes there even with missing sources, but prunes nothing
        manifest["copy"] = _copy(Path(manifest["dir"]), Path(copy_to), keep, prune=manifest["ok"], kind=kind,
                                 left_out=[w["folder"] for w in manifest["warnings"]],
                                 answers_now=manifest.get("answers_now"))
    else:  # a failed backup must not push out a good one in the second location either
        manifest["copy"] = {"dir": None, "ok": False, "verified": False, "skipped": True,
                            "error": "skipped: the local backup failed its integrity check"}
    _write_status(root, manifest)
    log.info("backup %s: ok=%s copy=%s", manifest["dir"], manifest["ok"], manifest["copy"])
    return manifest


def configured_keep() -> int:
    """Retention of the daily backup (`configs/service.json` → `backup.keep`), or `KEEP` if unset."""
    return int(cfg.load("service").get("backup", {}).get("keep", KEEP))


COPY_TO_ENV = "JAV_BACKUP_COPY_TO"


def configured_copy_to(*, fresh: bool = False) -> str | None:
    """The second backup location: `configs/service.json` → `backup.copy_to`, or, since 076, the `JAV_BACKUP_COPY_TO`
    environment variable (`.env`), so that a machine-specific path stays out of the tracked config. 286: `fresh` reads
    the local settings file again, as the next daily backup will."""
    env = _local_setting(COPY_TO_ENV) if fresh else os.environ.get(COPY_TO_ENV)
    return cfg.load("service").get("backup", {}).get("copy_to") or env or None


def configured_extra_docs(*, fresh: bool = False) -> list[Path]:
    """285: further internal document folders to back up with the internal documents, from the `JAV_BACKUP_EXTRA_DOCS`
    environment variable (`.env`; folders separated by the system's path separator, `;` on Windows). 286: `fresh`
    reads the local settings file again, as the next daily backup will (a running service keeps what it read at its
    start); a folder in quotes is read without them."""
    value = _local_setting(EXTRA_DOCS_ENV) if fresh else os.environ.get(EXTRA_DOCS_ENV, "")
    parts = (part.strip().strip('"').strip("'").strip() for part in value.split(os.pathsep))
    return [Path(part) for part in parts if part]


def local_settings_file() -> Path:
    """286: the local settings file the processes load at their start (`jav.core.config.ENV_FILE`)."""
    return config.ENV_FILE


def _local_setting(key: str) -> str:
    """286: one setting as a process starting now would read it: the real environment's value when it set the name
    (the local settings file does not override it, `jav.core.config`), otherwise the file's value as it is now, or
    nothing when the file does not name it (review F4: never what this process loaded at its own start)."""
    if key in config.REAL_ENV_KEYS:
        return os.environ.get(key, "")
    path, values, exc = _read_settings()
    if exc is not None:  # T-backup-uto-286: unreadable now (a permission, a byte that is not UTF-8)
        log.warning("backup: the local settings file %s could not be read (%s: %s); this process's own value is used",
                    path, type(exc).__name__, exc)
        return os.environ.get(key, "")
    return values.get(key) or ""


def _read_settings() -> tuple[Path, dict[str, str | None], OSError | ValueError | None]:
    """287 (T-backup-uto2-286): the local settings file as it is now, read once for both questions asked of it (a
    setting's value, and why the file cannot be loaded): its path, its values ({} without the file) and the error that
    stopped the read (None: it was read)."""
    from dotenv import dotenv_values

    path = local_settings_file()
    try:
        return path, (dict(dotenv_values(path)) if path.is_file() else {}), None
    except (OSError, ValueError) as exc:
        return path, {}, exc


def further_folders_taken() -> bool:
    """T-backup-uto-286: the daily backup (and "back up now") takes the further folders only with the internal documents
    (`configs/service.json` → `backup.with_docs`)."""
    return bool(cfg.load("service").get("backup", {}).get("with_docs"))


def check_extra_docs(folders: Sequence[Path] | None = None, *, held: Sequence[Path] | None = None) -> list[dict[str, Any]]:
    """286: each further folder checked as the backup would take it, without backing anything up: its folder, `ok`, a
    problem's `code` (`missing`, `not_a_folder`, `holds_backups`, `unreadable`, `linked`) and `detail`, and how many
    files it holds. The folders come from the local settings file as it is now, the backups' places from the
    configuration, unless given. Without the internal documents in the daily backup (`further_folders_taken`) the
    configured folders are not taken at all, and the check lists none."""
    if folders is None:
        if not further_folders_taken():  # T-backup-uto-286: the daily backup takes none, so none can be left out
            return []
        folders = configured_extra_docs(fresh=True)
    folders = list(folders)
    if held is None:
        copy_to = configured_copy_to(fresh=True)
        held = [default_root(), *([Path(copy_to)] if copy_to else [])]
    out = []
    for folder in folders:
        problem = _folder_problem(folder, held)
        files = None
        if problem is None:
            try:
                files = len(_walk(folder))
            except OSError as exc:  # a sub-folder that cannot be listed, or a linked one
                problem = _read_problem(exc)
        out.append({"folder": str(folder), "ok": problem is None, "code": problem[0] if problem else None,
                    "detail": problem[1] if problem else None, "files": files})
    return out


def scheduled(*, config: dict[str, Any] | None = None, kind: str = "scheduled") -> dict[str, Any]:
    """The daily scheduled backup, as configured (`configs/service.json` → `backup`, the second location also from the
    environment, as are the further document folders). An explicit `config` is used as given, without the environment
    (no second location and no further folder from it). 160: `kind="manual"` makes a person's "back up now" with the
    same settings, counted with the manual backups."""
    c = config if config is not None else cfg.load("service").get("backup", {})
    # 286 (review): the second location and the further folders as the local settings are now, as the card's check
    # shows them: a person's "back up now" in the long-running service takes a corrected line without a restart (the
    # daily backup, a process of its own, reads the same at its start)
    copy_to = c.get("copy_to") if config is not None else configured_copy_to(fresh=True)
    return backup(keep=int(c.get("keep", KEEP)), copy_to=Path(copy_to) if copy_to else None, with_burr=bool(c.get("with_burr")),
                  with_docs=bool(c.get("with_docs")), with_env=bool(c.get("with_env")), kind=kind,
                  extra_docs=[] if config is not None else configured_extra_docs(fresh=True))


def status(root: Path | None = None) -> dict[str, Any] | None:
    """Result of the latest backup (from the status file); None if there has been no backup yet."""
    p = (Path(root) if root else default_root()) / STATUS_FILE
    if not p.is_file():
        return None
    return json.loads(p.read_text(encoding="utf-8"))


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _local(root: Path, *, with_burr: bool, keep: int, docs_root: Path | None = None, env_root: Path | None = None,
           kind: str = "manual", extra_docs: Sequence[Path] = (), held: Sequence[Path] = (),
           answers_dir: Path | None = None) -> dict[str, Any]:
    if keep < 1:
        raise ValueError("keep must be at least 1")
    src = store.current_path()
    if not src.is_file():
        raise ValueError(f"no store at {src}")
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    # 286: a number above every backup of the same second, never a freed one: one pruned meanwhile would leave a gap,
    # and the new backup would then sort before an older one (and could be pruned as the oldest)
    taken = [_order(p)[1] for p in root.iterdir() if _order(p)[0] == stamp] if root.is_dir() else []
    dest = root / (f"{stamp}-{max(taken) + 1}" if taken else stamp)
    dest.mkdir(parents=True)
    sources = [src]
    if with_burr:
        from jav.runtime import worker

        burr = worker.persister_path()
        if burr.is_file():
            sources.append(burr)
    files = []
    try:
        for f in sources:
            target = dest / f.name
            with closing(sqlite3.connect(str(f), timeout=30)) as s, closing(sqlite3.connect(str(target))) as d:
                s.backup(d)
                check = _integrity(d)
            files.append({"file": f.name, "source": str(f), "bytes": target.stat().st_size, "integrity": check})
        if docs_root is not None:
            docs = _archive_docs(docs_root, dest / DOCS_ARCHIVE)
            if docs:
                files.append(docs)
        if env_root is not None:
            env = _archive_env(env_root, dest / ENV_ARCHIVE)
            if env:
                files.append(env)
        store_ok = all(x["integrity"] == "ok" for x in files)
        for n, folder in enumerate(extra_docs, 1):  # 285: after `store_ok`, so a missing folder never holds the copy
            files.append(_archive_folder(Path(folder), dest / EXTRA_DOCS_ARCHIVE.format(n=n), held=held))
        instances = source_instances.files()
        required = _referenced_instances(dest / src.name)
        if instances or required:
            files.append(_sync_sources(instances, source_instances.root(), root / SOURCES_DIR, required=required))
        native = _archive_native(dest / src.name, src.parent, dest / NATIVE_ARCHIVE)
        if native is not None:
            files.append(native)
        answers = _archive_answers(answers_dir, dest / ANSWERS_ARCHIVE) if answers_dir is not None else None
        if answers is not None:
            files.append(answers)
        from jav.documents import native_results

        # 302: the native path's judgement answers, as the others (bought with money; a failure fails the backup)
        native_answers = _archive_answers(native_results.provider_cache_dir(src), dest / NATIVE_ANSWERS_ARCHIVE)
        if native_answers is not None:
            files.append(native_answers)
        # 292: the kinds of answer held now (none when the folder is missing or empty); unknown when an archive
        # failed; 305: the native answers' kinds too, as `native/<kind>`. Either archive failing makes them all unknown,
        # so the check waits until both can be read (that backup fails and prunes nothing meanwhile)
        held_now = None if answers_dir is None or any(x is not None and x["integrity"] != "ok"
                                                      for x in (answers, native_answers)) else {
            **(answers.get("answers", {}) if answers is not None else {}),
            **{NATIVE_KIND_PREFIX + k: n for k, n in (native_answers or {}).get("answers", {}).items()}}
        lost, unsure = _answers_lost(root, exclude=dest.name, now=held_now) if held_now is not None else ({}, [])
        for answer_kind_, holder in lost.items():
            folder = folder_of_kind(answer_kind_, store_path=src, answers_dir=answers_dir)
            log.warning("backup: the saved answers of kind %s are gone from %s, while the backup %s still holds them "
                        "(%s): unpack it into that folder; it is kept from pruning until then", answer_kind_,
                        folder, holder, archive_of_kind(answer_kind_))
        # 286: a further folder's problem is a warning; the backup's success is that of its other parts
        warnings = [{"file": x["file"], "folder": x["folder"], "code": x.get("code", "unreadable"), "detail": x["integrity"]}
                    for x in files if x.get("part") == FURTHER and x["integrity"] != "ok"]
        core_ok = all(x["integrity"] == "ok" for x in files if x.get("part") != FURTHER)
        manifest = {"created_at": _now(), "dir": str(dest), "kind": kind, "files": files, "store_ok": store_ok,
                    "ok": core_ok, "warnings": warnings, "answers_now": held_now, "answers_lost": lost,
                    "answers_unsure": unsure}
        if not manifest["ok"]:  # 090: the status line says what failed (an integrity failure has no exception text)
            manifest["error"] = "; ".join(f"{x['file']}: {x['integrity']}" for x in files
                                          if x["integrity"] != "ok" and x.get("part") != FURTHER)
        (dest / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    except BaseException as exc:
        # 066: remove a half-finished backup (it would not count for retention); 287: renamed first, so a removal that
        # stops half way leaves no stamp-named folder without its manifest (one that counted as a good backup)
        if not _remove(dest):
            _mark_half_finished(dest, kind, exc)
        raise
    stuck: list[str] = []  # release review F2: the old backups the pruning could not remove, recorded, never silent
    if manifest["ok"]:
        keep_for = {w["folder"]: _last_good(root, w["folder"], exclude=dest.name, kind=kind) for w in manifest["warnings"]}
        for w in manifest["warnings"]:  # 286: where the newest good copy of a left-out folder is, kept from pruning
            w["last_good"] = keep_for[w["folder"]]
        # 292: the newest holder of a lost kind, and a backup whose archive could not be read now (it may be one)
        protect = {d for d in keep_for.values() if d} | set(lost.values()) | set(unsure)
        manifest["removed"] = _prune(root, keep, kind, protect=protect, stuck=stuck)
    else:  # 066: no good backup is pruned after a failed one; 286: but only the newest failed ones stay
        manifest["removed"] = _prune_failed(root, kind, stuck=stuck)
    if stuck:
        manifest["not_removed"] = stuck
    return manifest


def _integrity(conn: sqlite3.Connection) -> str:
    """SQLite's integrity check on the saved copy: `ok`, or the first error line."""
    return conn.execute("PRAGMA integrity_check").fetchone()[0]


def _referenced_instances(saved_store: Path) -> set[str]:
    """090 (N05): the source instances the saved store copy refers to (relative paths), read from the copy, so an
    instance added after the copy was taken is not required by it. A store without work packages refers to none."""
    with closing(sqlite3.connect(str(saved_store))) as c:
        if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='workpackage_items'").fetchone() is None:
            return set()
        refs = {r[0] for r in c.execute("SELECT DISTINCT instance FROM workpackage_items WHERE instance IS NOT NULL")}
        if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='runs'").fetchone():
            for row in c.execute("SELECT input FROM runs"):
                refs.update(item["instance"] for item in json.loads(row[0])["items"] if item.get("instance"))
        return refs


def _archive_docs(docs_root: Path, target: Path) -> dict[str, Any] | None:
    """070: the internal documents into one compressed archive; None if there are none (fresh clone)."""
    docs = doc_scope.internal_doc_files(docs_root)
    if not docs:
        log.info("backup: no internal docs under %s", docs_root)
        return None
    return _zip([(p, p.relative_to(docs_root).as_posix()) for p in docs], target,
                f"{docs_root / 'docs'} (internal working documents)")


def _zip(members: Sequence[tuple[Path, str]], target: Path, source: str, *, gone_ok: bool = False) -> dict[str, Any]:
    """The files into one compressed archive under the given names, and the archive's manifest entry (285: one writer
    for the internal documents, the local settings and the further folders). 288: with `gone_ok`, a file removed or
    replaced between the listing and the archive is left out (a folder written while it is backed up), and counted."""
    # a file dated from 1970 to 1980, or after 2107, is stored at the nearest date ZIP can hold, not refused; one
    # Windows cannot even convert (before 1970) fails, as any other file that cannot be written, with its path named
    written = 0
    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED, strict_timestamps=False) as z:
        for path, name in members:
            try:
                z.write(path, name)
            except (OSError, ValueError) as exc:
                if gone_ok and isinstance(exc, FileNotFoundError):
                    log.info("backup: %s went while it was backed up (a write under way); the next backup has it", path)
                    continue
                named = f"{path}: {exc}"
                try:
                    error = type(exc)(named)
                except TypeError:  # an error that takes other arguments (a Unicode error): its base, its name kept
                    error = (OSError if isinstance(exc, OSError) else ValueError)(f"{type(exc).__name__}: {named}")
                raise error from exc
            written += 1
    return {"file": target.name, "source": source, "bytes": target.stat().st_size, "entries": written,
            "integrity": _zip_integrity(target)}


def _archive_answers(folder: Path, target: Path) -> dict[str, Any] | None:
    """288: the judgement service's saved answers into one compressed archive, names relative to the folder; None
    when there is none yet. A temporary file of a write under way (`*.tmp`) is left out, and so is a file replaced or
    removed while the archive is written; a folder or a file that cannot be read fails this part, and with it the
    backup, as the internal documents' archive does (the answers cost money to bring back)."""
    try:
        if not folder.is_dir():  # 305: inside, so a refused look fails this part, never the whole backup
            return None
        if next(folder.iterdir(), None) is None:  # nothing saved yet: the folder is not walked
            return None
        found = _answer_files(folder)
        if not found:
            return None
        entry = _zip([(p, p.relative_to(folder).as_posix()) for p in found], target,
                     f"{folder} (the judgement service's saved answers)", gone_ok=True)
        if entry["integrity"] == "ok":  # 292: the answers it holds, by kind, read back from the archive
            entry["answers"] = _answer_kinds(target)
        return entry
    except (OSError, ValueError, zipfile.BadZipFile) as exc:
        log.warning("backup: the saved answers in %s could not be archived: %s: %s", folder, type(exc).__name__, exc)
        return {"file": target.name, "source": str(folder), "bytes": 0, "entries": 0,
                "integrity": f"{type(exc).__name__}: {exc}"}


def answer_kind(name: str) -> str | None:
    """292: the kind of saved answer an archived name (relative to `runs/cache/`) is, or None for the folder's own
    records: JEV's answers lie in the folder itself (`jev`), each other judgement service's in its own folder (named
    so), the kept GPT answers in `answers/<provider>/` (named so); the model versions record (by its exact name, at
    any depth) and the too-large marks (under a `too_large` folder, at any depth) are no answers (the names the JEV
    adapter gives them: `config.CACHE_VERSIONS_FILE`, `config.CACHE_TOO_LARGE_DIR`)."""
    parts = name.split("/")
    if not parts[-1].endswith(".json") or parts[-1] == config.CACHE_VERSIONS_FILE or config.CACHE_TOO_LARGE_DIR in parts[:-1]:
        return None
    if len(parts) == 1:
        return "jev"
    if parts[0] == answer_store.FOLDER and len(parts) == 3:
        return f"{parts[0]}/{parts[1]}"
    return parts[0]


def _answer_files(folder: Path) -> list[Path]:
    """305: the files of a saved answers' folder, walked as the backup walks (`_walk`), without a write under way
    (`*.tmp`); the archive and the count read the same list."""
    return [p for p in _walk(folder) if not p.name.endswith(".tmp")]


def answers_held(folder: Path) -> dict[str, int]:
    """302: the saved answers a folder holds, counted by kind (`answer_kind`: the model versions record and the
    too-large marks are none; a write under way, `*.tmp`, neither). Walked as the backup walks it (`_walk`): a
    sub-folder that cannot be listed or is linked raises (`OSError`), never a silent undercount. A missing folder holds
    none."""
    if not folder.is_dir():
        return {}
    names = (p.relative_to(folder).as_posix() for p in _answer_files(folder))
    return dict(Counter(k for k in map(answer_kind, names) if k is not None))


def _answer_kinds(archive: Path) -> dict[str, int]:
    """292: the saved answers an archive holds, counted by kind (`answer_kind`)."""
    with zipfile.ZipFile(archive) as z:
        return dict(Counter(k for k in map(answer_kind, z.namelist()) if k is not None))


def _answers_lost(root: Path, *, exclude: str, now: Mapping[str, int]) -> tuple[dict[str, str], list[str]]:
    """292: the kinds of saved answer an earlier good backup under `root` (of any kind; not `exclude`, the one just
    made) holds but `now` does not, each with the newest backup holding it (its folder name), and the backups whose
    archive could not be read at this moment (`OSError`: they may hold a lost kind, so the caller keeps them from this
    run's pruning), or whose manifest cannot be read while they hold an archive (the pruning never removes such a
    backup; it is named, as it may be the only holder). Read from the archives themselves, so a backup made before 292
    counts too; a damaged archive is passed over (named in the log only: its holder could not restore it anyway), and
    so is a failed backup. A refused look at whether a backup holds an archive counts as an archive that cannot be read
    now, and so does a refused look at the backup folder itself (293, `_stamped`: it goes into `unsure`). Each is named
    in the log."""
    lost: dict[str, str] = {}
    unsure: list[str] = []
    if not root.is_dir():
        return lost, unsure
    for candidate in _stamped(root, exclude=exclude, unsure=unsure):
        try:  # a refused look (a stat the share or the permissions refuse) is "cannot be read now", never the run's end
            present = [(candidate / name, prefix) for name, prefix in ANSWER_ARCHIVES if (candidate / name).is_file()]
        except OSError as exc:
            log.warning("backup: whether %s holds a saved answers' archive cannot be told now (%s: %s); kept from this "
                        "run's pruning", candidate.name, type(exc).__name__, exc)
            unsure.append(candidate.name)
            continue
        if not present:  # 305: either archive (`ANSWER_ARCHIVES`), its kinds under their prefix
            continue
        manifest = _manifest(candidate)
        if manifest is None:  # cannot be read (its reader logged it): it may be the only holder
            log.warning("backup: %s holds a saved answers' archive, but its manifest cannot be read; it is named as "
                        "possibly holding the answers", candidate.name)
            unsure.append(candidate.name)
            continue
        if manifest.get("ok") is False:
            continue  # a failed backup is no holder
        for archive, prefix in present:
            try:
                kinds = _answer_kinds(archive)
            except (ValueError, zipfile.BadZipFile) as exc:
                log.warning("backup: the saved answers' archive %s is damaged (%s: %s); passed over", archive,
                            type(exc).__name__, exc)
                continue
            except OSError as exc:
                log.warning("backup: the saved answers' archive %s cannot be read now (%s: %s); kept from this run's "
                            "pruning", archive, type(exc).__name__, exc)
                if candidate.name not in unsure:
                    unsure.append(candidate.name)
                continue
            for k, n in kinds.items():
                if n > 0 and not now.get(prefix + k) and prefix + k not in lost:
                    lost[prefix + k] = candidate.name
    return lost, unsure


def _archive_folder(folder: Path, target: Path, *, held: Sequence[Path] = ()) -> dict[str, Any]:
    """285: every file under a further document folder into one compressed archive, names relative to the folder. A
    folder that is missing, that holds the backups (`held`: the backup root, the second location; each backup would
    swallow the earlier ones), or that cannot be read whole is a failed part, never skipped silently. 286: the entry
    is marked as a further part (`part`, `folder`), and a failed one carries its problem's code: a warning of the
    backup, not its failure."""
    failed = {"file": target.name, "source": str(folder), "folder": str(folder), "part": FURTHER, "bytes": 0, "entries": 0}
    problem = _folder_problem(folder, held)
    if problem is not None:
        log.warning("backup: the further document folder %s is left out: %s", folder, problem[1])
        return {**failed, "integrity": problem[1], "code": problem[0]}
    try:
        found = _walk(folder)
        entry = _zip([(p, p.relative_to(folder).as_posix()) for p in found], target,
                     f"{folder} (further internal documents)")
    except (OSError, ValueError) as exc:  # an unreadable file or sub-folder: this part is left out, the backup goes on
        log.warning("backup: the further document folder %s could not be archived: %s: %s", folder,
                    type(exc).__name__, exc)
        try:
            target.unlink(missing_ok=True)
        except OSError as cleanup:
            log.warning("backup: the partial archive %s stays: %s", target, cleanup)
        code, detail = _read_problem(exc)
        if _on_target(exc, target):  # review F6: the backup's own place failed (a full disk), not the folder
            return {**{k: v for k, v in failed.items() if k != "part"}, "integrity": detail}
        return {**failed, "integrity": detail, "code": code}
    # review F6: an archive just written that fails its own check is a fault of the backup's place: the backup fails
    return {**entry, "folder": str(folder), **({"part": FURTHER} if entry["integrity"] == "ok" else {})}


def _on_target(exc: BaseException, target: Path) -> bool:
    """286 (review F6): the error is the backup's own place's (its disk full, the archive not written), not a file of the
    folder that could not be read: such an error fails the backup instead of leaving the folder out with a warning."""
    full = {errno.ENOSPC, getattr(errno, "EDQUOT", errno.ENOSPC)}
    for e in (exc, exc.__cause__):
        if not isinstance(e, OSError):
            continue
        if e.errno in full:
            return True
        if e.filename and _within(Path(e.filename), target.parent):
            return True
    return False


def _folder_problem(folder: Path, held: Sequence[Path]) -> tuple[str, str] | None:
    """286: what keeps a further folder out before any file is read: (code, detail), or None. Shared by the backup and
    its check (`check_extra_docs`)."""
    try:  # review F1: a status that cannot be read (no permission, a refused share) leaves the folder out, nothing more
        if not folder.exists():
            return "missing", "the folder is missing"
        if not folder.is_dir():
            return "not_a_folder", "it is a file, not a folder"
        inside = [str(p) for p in held if _within(Path(p), folder)]
    except (OSError, ValueError) as exc:
        return _read_problem(exc)
    if inside:
        return "holds_backups", f"the folder holds the backups ({', '.join(inside)}): not archived"
    return None


def _read_problem(exc: Exception) -> tuple[str, str]:
    """286: a further folder that could not be read whole: (code, detail)."""
    return ("linked" if isinstance(exc, LinkedFolderError) else "unreadable"), f"{type(exc).__name__}: {exc}"


def _last_good(root: Path, folder: str, *, exclude: str, kind: str) -> str | None:
    """286: the newest good backup of `kind` under `root` (not `exclude`, the one just made) that holds a good copy of
    the further folder `folder`: its folder name, or None. Review F3: of the same kind and a good one, so that the
    pruning that would remove it is the one told to keep it. A 285 manifest names the folder only in its `source`."""
    named = f"{folder} (further internal documents)"
    for candidate in _stamped(root, exclude=exclude):
        if _failed(candidate) or _kind(candidate) != kind:
            continue
        entries = (_manifest(candidate) or {}).get("files")  # a good backup's manifest; an old one without: no copy
        if isinstance(entries, list) and any(isinstance(e, dict) and e.get("integrity") == "ok"
                                             and (e.get("folder") == folder or e.get("source") == named) for e in entries):
            return candidate.name
    return None


def _within(path: Path, folder: Path) -> bool:
    """285: `path` is `folder` or lies under it. 286 (review): never raises: a path that cannot be resolved (a network
    share that does not answer) is compared as written, so one place's error is never blamed on another, and an error
    handler asking this cannot lose the backup."""
    try:
        return path.resolve().is_relative_to(folder.resolve())
    except (OSError, ValueError):
        try:
            return Path(os.path.abspath(path)).is_relative_to(Path(os.path.abspath(folder)))
        except (OSError, ValueError):
            return False


class LinkedFolderError(OSError):
    """285: a further folder holds a linked sub-folder (a symbolic link or a junction), which is not followed."""


def _walk(folder: Path) -> list[Path]:
    """285: every file under the folder; a sub-folder that cannot be listed raises (`Path.rglob` would leave its
    files out silently), and so does a linked one (a symbolic link or a junction, which could lead anywhere, even
    back up the tree): it is not followed, and the part says so."""
    errors: list[OSError] = []
    linked: list[Path] = []
    found: list[Path] = []
    for base, dirs, names in os.walk(folder, onerror=errors.append):
        for name in list(dirs):
            sub = Path(base) / name
            if sub.is_symlink() or sub.is_junction():
                linked.append(sub)
                dirs.remove(name)
        found.extend(Path(base) / name for name in names)
    if errors:
        raise errors[0]
    if linked:
        raise LinkedFolderError(f"a linked sub-folder is not followed: {', '.join(str(p) for p in sorted(linked))}")
    return sorted(found)


def env_files(root: Path = PROJECT_ROOT) -> list[Path]:
    """231: the machine's local settings files at `root`: `.env` and any `.env.*` beside it, except the tracked
    template."""
    return sorted(p for p in root.glob(".env*") if p.is_file() and (p.name == ".env" or p.name.startswith(".env."))
                  and p.name != ENV_TEMPLATE)


def _archive_env(root: Path, target: Path) -> dict[str, Any] | None:
    """231: the local settings files into one compressed archive (names only in the manifest); None if there are none."""
    found = env_files(root)
    if not found:
        log.info("backup: no local settings file under %s", root)
        return None
    return _zip([(p, p.name) for p in found], target, f"{root} (local settings: {', '.join(p.name for p in found)})")


def _archive_native(saved_store: Path, source_root: Path, target: Path) -> dict[str, Any] | None:
    """Archive the complete immutable reader artifacts referenced by the saved database snapshot."""
    from jav.documents import native_results

    try:
        with closing(sqlite3.connect(str(saved_store))) as c:
            c.row_factory = sqlite3.Row
            if not c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='native_readings'").fetchone():
                return None
            refs = native_results.referenced_artifacts(c)
    except (OSError, ValueError) as exc:
        return {"file": target.name, "source": str(source_root), "bytes": 0, "entries": 0,
                "integrity": f"{type(exc).__name__}: {exc}", "artifacts": []}
    if not refs:
        return None
    manifest = [ref.model_dump(mode="json") for ref in refs]
    total = 0
    try:
        with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for ref in refs:
                relative = Path(ref.relative_path)
                source = (source_root / relative).resolve()
                if relative.is_absolute() or ".." in relative.parts or not source.is_relative_to(source_root.resolve()):
                    raise ValueError("Native artifact reference escapes the store")
                data = source.read_bytes()
                if len(data) != ref.byte_size or hashlib.sha256(data).hexdigest() != ref.sha256:
                    raise ValueError(f"Native artifact is damaged: {ref.relative_path}")
                archive.writestr(relative.as_posix(), data)
                total += len(data)
        integrity = _zip_integrity(target)
    except (OSError, ValueError) as exc:
        integrity = f"{type(exc).__name__}: {exc}"
    return {"file": target.name, "source": str(source_root), "bytes": total, "entries": len(refs),
            "integrity": integrity, "artifacts": manifest}


def _zip_integrity(path: Path) -> str:
    """Check of the compressed archive (the CRC of every member): `ok`, or the first bad member."""
    try:
        with zipfile.ZipFile(path) as z:
            bad = z.testzip()
    except zipfile.BadZipFile as exc:
        return f"bad archive: {exc}"
    return "ok" if bad is None else f"bad member: {bad}"


def _copy(src_dir: Path, target_root: Path, keep: int, *, prune: bool = True, kind: str = "manual",
          left_out: Sequence[str] = (), answers_now: Mapping[str, int] | None = None) -> dict[str, Any]:
    """064: copy of the finished local backup to the second location (e.g. NAS), verified by content hash; there too
    the latest `keep` backups are kept. On failure the local backup stays valid and the error goes into the manifest.
    090: without `prune` (the local backup misses a referenced source instance) no good backup is deleted there (286:
    only failed ones beyond the newest `FAILED_KEEP`). 286: the newest copy there holding a good archive of each
    further folder the backup left out (`left_out`) is kept from pruning. 292: so is the newest copy there holding a
    kind of saved answer the backup lacks (`answers_now`, the kinds it holds; None: not known, nothing kept for it),
    named in the result (`answers_lost`), and a copy there that may hold one but cannot be read now (`answers_unsure`,
    kept from that run's pruning)."""
    target = target_root / src_dir.name
    # 265 (code review CORE-03): copied under a `.part` name, checked, then put in place in one step; a failure leaves
    # no half-copied folder under the backup's own name (whose manifest said "ok" and which the pruning kept as good)
    part = target_root / f"{src_dir.name}{PART}"
    try:
        target_root.mkdir(parents=True, exist_ok=True)
        if part.exists():
            shutil.rmtree(part)
        shutil.copytree(src_dir, part)
        verified = all(_sha256(f) == _sha256(part / f.name) for f in src_dir.iterdir() if f.is_file())
        if not verified:
            raise OSError(f"copy verification failed: {part}")
        os.replace(part, target)
        local_sources = src_dir.parent / SOURCES_DIR
        instances = _instance_files(local_sources)
        sources = _sync_sources(instances, local_sources, target_root / SOURCES_DIR) if instances else None
        stuck: list[str] = []
        if sources is not None and sources["integrity"] != "ok":
            raise OSError(sources["integrity"])
        lost, unsure = (_answers_lost(target_root, exclude=target.name, now=answers_now) if answers_now is not None
                        else ({}, []))
        for answer_kind_, holder in lost.items():
            log.warning("backup: the saved answers of kind %s are gone, while the backup %s at the second place %s still "
                        "holds them (%s); it is kept from pruning there until they are back", answer_kind_, holder,
                        target_root, archive_of_kind(answer_kind_))
        if prune:
            protect = {d for d in (_last_good(target_root, f, exclude=target.name, kind=kind) for f in left_out) if d}
            removed = _prune(target_root, keep, kind, protect=protect | set(lost.values()) | set(unsure), stuck=stuck)
        else:
            removed = _prune_failed(target_root, kind, stuck=stuck)
        return {"dir": str(target), "ok": True, "verified": True, "removed": removed, "sources": sources,
                "answers_lost": lost, "answers_unsure": unsure, **({"not_removed": stuck} if stuck else {})}
    except OSError as exc:
        log.warning("backup copy to %s failed: %s", target_root, exc)
        shutil.rmtree(part, ignore_errors=True)
        return {"dir": str(target), "ok": False, "verified": False, "error": f"{type(exc).__name__}: {exc}"}


def _instance_files(root: Path) -> list[Path]:
    """The instance files of a `sources/` folder (a half-written `.part` file is not one)."""
    if not root.is_dir():
        return []
    return sorted(p for p in root.glob("??/*") if p.is_file() and not p.name.endswith(PART))


def _sync_sources(instances: list[Path], src_root: Path, dest_root: Path, *, required: set[str] | None = None) -> dict[str, Any]:
    """Copies the source instances not yet in `dest_root` (shared by every backup there, never pruned). A new copy is
    checked against the content hash in its name before it takes its place. 085 (re-audit A02): a copy already there
    is checked by its content hash too (not only by its size); a damaged one is replaced from the intact source
    instance (`repaired`). A damaged source instance is not copied and is named (`damaged`); if the copy in the backup
    is damaged as well, nothing intact is left there, so the entry's integrity is an error. A copy failure is an error
    too. 090 (N05): every `required` instance (relative path) must end up intact in `dest_root`: one not among the
    files found but already intact there is `preserved`; one in neither place is `missing`, an error as well."""
    added, total, damaged, repaired, lost = 0, 0, [], [], []
    safe: set[str] = set()  # relative paths with an intact copy in `dest_root`
    try:
        for f in instances:
            rel = f.relative_to(src_root)
            target = dest_root / rel
            size = f.stat().st_size
            digest = f.name.split(".", 1)[0]
            present = target.is_file()
            if present and source_instances.intact(target, digest):
                total += size
                safe.add(rel.as_posix())
                continue
            if not source_instances.intact(f, digest):
                damaged.append(f.name)
                if present:
                    lost.append(f.name)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            part = target.with_name(target.name + PART)
            shutil.copyfile(f, part)
            if _sha256(part) != digest:
                part.unlink(missing_ok=True)
                raise OSError(f"copy verification failed: {target}")
            os.replace(part, target)
            if present:
                repaired.append(f.name)
                log.warning("backup: the saved copy %s was damaged; replaced from the intact source instance", target)
            else:
                added += 1
            total += size
            safe.add(rel.as_posix())
        preserved, missing = _check_required(required or set(), safe, dest_root)
        problems = [f"damaged copy without an intact source: {', '.join(lost)}"] if lost else []
        if missing:
            problems.append(f"referenced source instances missing: {len(missing)} ({', '.join(missing)})")
            log.warning("backup: %d referenced source instance(s) are neither in the store nor in %s", len(missing), dest_root)
        integrity = "; ".join(problems) or "ok"
    except OSError as exc:
        log.warning("backup of the source instances to %s failed: %s", dest_root, exc)
        integrity = f"copy failed: {type(exc).__name__}: {exc}"
        preserved, missing = [], []
    return {"file": SOURCES_DIR, "source": str(src_root), "bytes": total, "entries": len(instances) - len(damaged),
            "added": added, "repaired": repaired, "damaged": damaged, "required": len(required or ()),
            "preserved": preserved, "missing": missing, "integrity": integrity}


def _check_required(required: set[str], safe: set[str], dest_root: Path) -> tuple[list[str], list[str]]:
    """090 (N05): the referenced instances without a verified copy from this run: (`preserved`, intact in `dest_root`
    from an earlier backup; `missing`, intact nowhere). A recorded path of a foreign shape counts as missing."""
    preserved, missing = [], []
    for rel in sorted(required - safe):
        try:
            source_instances.path_of(rel)  # only the store's own shape (it cannot point outside the folder)
        except ValueError:
            missing.append(rel)
            continue
        if source_instances.intact(dest_root / rel, Path(rel).name.split(".", 1)[0]):
            preserved.append(rel)
        else:
            missing.append(rel)
    return preserved, missing


def _write_status(root: Path, data: dict[str, Any]) -> None:
    root.mkdir(parents=True, exist_ok=True)
    tmp = root / (STATUS_FILE + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(root / STATUS_FILE)


KINDS = ("manual", "scheduled")  # 160 (review R-6): each kind keeps its own count


def _kind(backup_dir: Path) -> str:
    """The backup's kind from its manifest; one made before the kinds (160) counts as scheduled when its folder name
    gives the scheduled time (`backup.schedule`, e.g. 12:00 → 1200xx), otherwise as manual."""
    kind = (_manifest(backup_dir) or {}).get("kind")
    if kind in KINDS:
        return kind
    at = str(cfg.load("service").get("backup", {}).get("schedule") or "").replace(":", "")
    return "scheduled" if at and backup_dir.name[9:13] == at else "manual"


def _order(backup_dir: Path) -> tuple[str, int]:
    """286: a backup folder's place in time: its second and its number within that second (`-10` after `-9`, which
    the names alone would not give); a folder of another name sorts by its name, with 0."""
    name = backup_dir.name
    if not _STAMP.match(name):
        return name, 0
    return name[:15], int(name[16:]) if len(name) > 15 else 1


def _stamped(root: Path, *, exclude: str | None = None, unsure: list[str] | None = None) -> list[Path]:
    """293: our own timestamp-named backup folders under `root` (not `exclude`), newest first (`_order`); the one
    listing of the lost answers' search, the further folders' newest good copy and the pruning. A folder whose look is
    refused (on Python 3.12 `Path.is_dir` raises on a refused stat) is left out, so no pruning removes it and no run
    ends on it; it is logged, and named in `unsure` when the caller keeps one (it may hold saved answers)."""
    found = []
    for path in root.iterdir():
        if not _STAMP.match(path.name) or path.name == exclude:
            continue
        try:
            if not path.is_dir():
                continue
        except OSError as exc:
            log.warning("backup: the backup folder %s cannot be looked at now (%s: %s); it is left alone", path,
                        type(exc).__name__, exc)
            if unsure is not None:
                unsure.append(path.name)
            continue
        found.append(path)
    return sorted(found, key=_order, reverse=True)


def _prune(root: Path, keep: int, kind: str = "manual", *, protect: Collection[str] = (),
           stuck: list[str] | None = None) -> list[str]:
    """The latest `keep` backups of the same `kind` are kept (160: manual ones never push out the daily ones); only our
    own timestamp-named folders may be deleted. A backup that failed its integrity check (066) does not count; 286: of
    those the newest `FAILED_KEEP` stay for looking into the failure. 286: a backup named in `protect` (the newest good
    copy of a further folder the latest backup left out) stays too."""
    dirs = [p for p in reversed(_stamped(root)) if not _failed(p) and _kind(p) == kind]  # oldest first
    stuck = [] if stuck is None else stuck  # 287: what this run could not remove, so the sweep does not try it twice
    removed = []
    for old in dirs[:-keep]:
        if old.name in protect:
            continue
        if _remove(old, stuck):
            removed.append(old.name)
    removed += _prune_failed(root, kind, stuck=stuck)
    return removed


def _prune_failed(root: Path, kind: str, *, stuck: list[str] | None = None) -> list[str]:
    """286 (the owner's decision of 2026-12-01): failed backups of `kind` beyond the newest `FAILED_KEEP` are removed,
    so a lasting fault cannot fill the disk; the good backups, and one whose manifest cannot be read, are not touched."""
    failed = [p for p in reversed(_stamped(root)) if _known_failed(p) and _kind(p) == kind]  # oldest first
    stuck = [] if stuck is None else stuck
    removed = []
    for old in failed[:-FAILED_KEEP]:
        if _remove(old, stuck):
            removed.append(old.name)
    return removed + _leftovers(root, stuck)


def _leftovers(root: Path, stuck: list[str] | None) -> list[str]:
    """What stopped runs left beside the backups, swept after every backup (a failed one too) and at the second
    location: 272 (K5, the rest of CORE-03) a copy left half way (`<stamp>.part`, an hour old, so not one that may still
    be running); 287 (T-backup-uto2-286) a removal left half way (`<stamp>.removing`). One gone meanwhile is skipped;
    one that cannot be removed yet stays for a later run, named in `stuck` (it was counted as removed before 287). 296
    (T-mentes-uto-293): one whose look is refused (on Python 3.12 `Path.is_dir` raises on a refused stat) is named in
    `stuck` and left for a later run, a removal's leftover as a copy's: never a failed backup."""
    removed = []
    for path in sorted(root.iterdir()):
        name = path.name
        part = name.endswith(PART) and bool(_STAMP.match(name[:-len(PART)]))
        if not (part or (name.endswith(REMOVING) and _STAMP.match(name[:-len(REMOVING)]))):
            continue
        if stuck is not None and name in stuck:
            continue  # this run already tried it (300: before the look, so a refused look does not name it twice)
        try:
            if not path.is_dir() or (part and time.time() - path.stat().st_mtime <= PART_STALE_S):
                continue
        except FileNotFoundError:
            continue  # removed meanwhile (another run)
        except OSError as exc:
            log.warning("backup: the leftover %s could not be looked at, a later backup tries again: %s: %s", path,
                        type(exc).__name__, exc)
            if stuck is not None:
                stuck.append(name)
            continue
        if _sweep(path, stuck):
            removed.append(name)
    return removed


def _remove(old: Path, stuck: list[str] | None = None) -> bool:
    """T-backup-uto-286: one pruned backup removed; one that cannot be (a file open in it) stays, with a warning, and
    never fails the backup or its copy, nor hides a failed backup's own error. Release review F2: its name goes into
    `stuck`, so the manifest, the copy's result and the command say it. 287 (T-backup-uto2-286): renamed first to
    `<stamp>.removing`, which is no backup's name: Windows refuses to rename a folder with a file open in it, so such a
    backup stays whole, and a removal that stops half way leaves a remnant that never counts as a good backup (it once
    could, with its manifest gone) and that a later run sweeps."""
    gone = old.with_name(old.name + REMOVING)
    try:
        old.rename(gone)
    except OSError as exc:
        log.warning("backup: the old backup %s could not be removed, it stays: %s: %s", old, type(exc).__name__, exc)
        if stuck is not None:
            stuck.append(old.name)
        return False
    _sweep(gone, stuck)
    return True


def _mark_half_finished(dest: Path, kind: str, exc: BaseException) -> None:
    """287 (T-release-guard-uto-287): a half-finished new backup that cannot be renamed (a file open in it) keeps its
    stamp name; a manifest that says it failed makes the failed backups' cap remove it later, instead of a folder
    without a manifest counting as a good backup."""
    log.warning("backup: the half-finished backup %s could not be removed; it is marked as failed: %s: %s", dest,
                type(exc).__name__, exc)
    try:
        (dest / "manifest.json").write_text(json.dumps({"created_at": _now(), "dir": str(dest), "kind": kind, "ok": False,
                                                        "error": f"half-finished: {type(exc).__name__}: {exc}"},
                                                       ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError as err:
        log.warning("backup: the half-finished backup %s could not be marked either: %s: %s", dest, type(err).__name__, err)


def _sweep(path: Path, stuck: list[str] | None) -> bool:
    """287: a leftover removed (a renamed old backup, a stale `.part` copy); one that cannot be removed yet stays for a
    later run, with a warning, and its name goes into `stuck`."""
    try:
        shutil.rmtree(path)
    except OSError as exc:
        unknown = ""
        try:
            gone = not path.exists() and path.parent.is_dir()
        except OSError as err:  # whether it is still there cannot be told: it is not counted as removed
            gone, unknown = False, f" (whether it is still there could not be told: {type(err).__name__}: {err})"
        if gone:
            return True  # another run removed it meanwhile (a second location out of reach is no removal)
        log.warning("backup: the leftover %s could not be removed yet, a later backup tries again: %s: %s%s", path,
                    type(exc).__name__, exc, unknown)
        if stuck is not None:
            stuck.append(path.name)
        return False
    return True


def settings_problem() -> str | None:
    """Release review F1: why the local settings file cannot be read now, or None. Every process starting now, the
    daily backup's included, would stop at loading it (`jav.core.config`), so the running service says it beside the
    backup's status."""
    path, _values, exc = _read_settings()
    return None if exc is None else f"{path}: {type(exc).__name__}: {exc}"


def _manifest(backup_dir: Path) -> dict[str, Any] | None:
    """286 (review): a backup folder's manifest, read once for each question asked of it: {} when the folder has none
    (an old backup), None when it cannot be read or is not an object (its own reader: the shared tolerant one,
    `jsonfile.read_tolerant`, cannot tell a missing manifest from an unreadable one)."""
    path = backup_dir / "manifest.json"
    try:  # T-backup-uto-286: its existence asked inside the guard too (a refused stat is "cannot be read")
        if not path.is_file():
            return {}
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        log.warning("backup: the manifest of %s could not be read: %s", backup_dir, exc)
        return None
    return manifest if isinstance(manifest, dict) else None


def _known_failed(backup_dir: Path) -> bool:
    """286 (review F2): the backup's manifest was read and says it failed. Only such a backup may be removed by the cap
    on failed backups; one whose manifest cannot be read (a moment's error on a network place) is kept."""
    manifest = _manifest(backup_dir)
    return manifest is not None and manifest.get("ok") is False


def _failed(backup_dir: Path) -> bool:
    """The backup's manifest says the integrity check failed (an old folder without a manifest: not failed); one that
    cannot be read is not necessarily a good backup, so it does not count as one."""
    manifest = _manifest(backup_dir)
    return manifest is None or manifest.get("ok") is False


__all__ = ["ANSWER_ARCHIVES", "DOCS_ARCHIVE", "ENV_ARCHIVE", "KEEP", "KINDS", "NATIVE_ANSWERS_ARCHIVE",
           "NATIVE_KIND_PREFIX", "answers_held", "archive_of_kind", "backup",
           "configured_keep", "default_root", "env_files",
           "scheduled", "status"]
