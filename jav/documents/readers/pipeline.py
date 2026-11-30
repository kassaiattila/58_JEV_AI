"""Standalone reader delivery for local experiments, without application storage.

Files and decoded email attachments enter the same bounded parser. Outputs are
immutable local artifacts; this module is not a second work queue or JAV store.
"""
from __future__ import annotations

import base64
from dataclasses import dataclass, field
import hashlib
import importlib.metadata
import json
import logging
import os
from pathlib import Path
import stat
import time
from typing import TYPE_CHECKING
from uuid import uuid4

from .contracts import (
    ChildInventory, EvidenceRef, Issue, ParsedDocument, ParseAttempt, Protections,
    ReadLimits, SourceBundle, SourceManifest, SourceObject, SourceOccurrence,
    canonical_bytes, read_bundle, verify_evidence,
)
from .isolation import run
from .limits import DEFAULT_LIMITS, ReadFailure, limited
from .native import evidence_view

if TYPE_CHECKING:
    from collections.abc import Iterable

    from .visual_ocr import LocalOCR

log = logging.getLogger(__name__)


class PageListError(ValueError):
    """282 (V4): a page list (a text PDF's scanned pages for the reader's local OCR, or 284 for a taken-over
    recognition) that cannot be read as asked: no whole page number, one below 1, more than one document, a document
    that is not a PDF, or together with a whole document's OCR."""


def page_list(pages: Iterable[int] | None) -> tuple[int, ...]:
    """282 (V4): a page list, each page once and in order; anything but a whole page number from 1 (a fraction, a text,
    `True`) is a `PageListError`."""
    given = list(pages or ())
    if any(isinstance(p, bool) or not isinstance(p, int) for p in given):
        raise PageListError(f"A page list holds whole page numbers only, not {given!r}")
    taken = tuple(sorted(dict.fromkeys(given)))
    if taken and taken[0] < 1:
        raise PageListError(f"A page number starts at 1, not {taken[0]}")
    return taken


LocalEngine = tuple["LocalOCR | None", "str | None"]


def local_ocr() -> LocalEngine:
    """282 (V4): the reader's local OCR engine, or None with the reason it is unavailable (logged). A reading with the
    local OCR discovers it once: its identity names the engine (`local_ocr_identity`) and `read_files` reads with it."""
    from .visual_ocr import LocalOCR
    try:
        return LocalOCR.discover(), None
    except (ReadFailure, OSError) as exc:
        log.warning("the reader's local OCR is unavailable (%s: %s)", type(exc).__name__, exc)
        return None, str(exc) if isinstance(exc, ReadFailure) else "Local OCR files are unavailable"


def local_ocr_identity(local: LocalEngine) -> str:
    """282 (V4): the engine's fingerprint, or "unavailable": a reading made without the engine (its pages unread) is
    read again once the engine is there."""
    return local[0].fingerprint if local[0] is not None else "unavailable"


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def json_bytes(value) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def implementation_version() -> str:
    sources = {p.name: digest(p.read_bytes()) for p in Path(__file__).parent.glob("*.py")}
    for name in ("pdf.py", "source_layer.py", "ocr.py"):
        path = Path(__file__).parent.parent / name
        sources[f"jav/{name}"] = digest(path.read_bytes())
    packages = {}
    for name in ("openpyxl", "python-docx", "lxml", "defusedxml", "Pillow", "pydantic", "pdfplumber", "pdfminer.six", "pypdfium2"):
        try:
            packages[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            packages[name] = "missing"
    return "native-1:" + digest(json_bytes({"sources": sources, "packages": packages}))


def _place(path: Path) -> Path:
    """Where `path` lies: its own name in its parent folder, the folder taken resolved.

    An ancestor folder reached through a Windows short (8.3) name or a directory link is the same folder, so it does
    not count as a redirection (281, R1; the native results' path guard does the same since D2). The last component
    is not resolved, so a link there, or a name that resolves elsewhere, still differs from this place."""
    absolute = path.absolute()
    return absolute.parent.resolve() / absolute.name


def _redirected(path: Path, place: Path) -> bool:
    """A link (symbolic or junction) at `path` itself, a parent step anywhere in it (281: resolving the parent folder
    would otherwise take `a/b/../c` as `a/c`), or a `path` that resolves elsewhere than `place`."""
    return (".." in path.absolute().parts or path.is_symlink() or path.is_junction()
            or path.resolve() != place)


def bounded_file(path: Path, bound: int, *, within: Path | None = None) -> bytes:
    """Verify the opened Windows handle as well as the proposed path, both against the file's place (`_place`).

    281: `within` is the resolved folder the file must stay in: the folder a walk selected it in (the walk refused
    every linked subfolder when it listed the file, but the file is read later, and its place follows the ancestor
    folders as they are then), or a saved reading's own folder (its objects/, evidence/ … subfolders)."""
    absolute = path.absolute()
    place = _place(absolute)
    if _redirected(absolute, place):
        raise ReadFailure("excluded", "excluded", "Symbolic links and redirected input paths are excluded")
    if within is not None and not place.is_relative_to(within):
        raise ReadFailure("excluded", "excluded", "Input lies outside the folder it must stay in")
    with absolute.open("rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ReadFailure("excluded", "excluded", "Input is not a regular file")
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes
            import msvcrt
            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            method = kernel.GetFinalPathNameByHandleW
            method.argtypes = [wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD]
            method.restype = wintypes.DWORD
            buffer = ctypes.create_unicode_buffer(32768)
            count = method(msvcrt.get_osfhandle(stream.fileno()), buffer, len(buffer), 0)
            if not count or count >= len(buffer):
                raise ReadFailure("excluded", "protection_unavailable", "Could not verify opened input path")
            final = buffer.value
            if final.startswith("\\\\?\\UNC\\"):
                final = "\\\\" + final[8:]
            elif final.startswith("\\\\?\\"):
                final = final[4:]
            if Path(final) != place:
                raise ReadFailure("excluded", "excluded", "Opened input path changed during acquisition")
        limited(os.fstat(stream.fileno()).st_size > bound, "Input byte limit exceeded")
        data = stream.read(bound + 1)
    limited(len(data) > bound, "Input grew beyond the byte limit")
    return data


@dataclass
class Delivery:
    bundle: SourceBundle
    objects: dict[str, bytes] = field(repr=False)
    evidence: dict[str, bytes] = field(repr=False)
    texts: dict[str, bytes] = field(default_factory=dict, repr=False)
    reading_invocations: dict[str, int] = field(default_factory=dict)
    rasters: dict[str, bytes] = field(default_factory=dict, repr=False)
    # 124: original external recognitions (Azure) taken over by a reading, under their digest
    recognitions: dict[str, bytes] = field(default_factory=dict, repr=False)

    def select(self, root_ids: set[str]) -> Delivery:
        """Select complete source trees for a bounded experiment, without rereading."""
        roots = {o.occurrence_id for o in self.bundle.manifest.occurrences if o.parent_id is None}
        if not root_ids or not root_ids <= roots:
            raise ValueError("Selection must name existing root occurrences")
        selected = set(root_ids)
        for _ in range(16):
            selected.update(o.occurrence_id for o in self.bundle.manifest.occurrences if o.parent_id in selected)
        occurrences = tuple(o for o in self.bundle.manifest.occurrences if o.occurrence_id in selected)
        hashes = {o.object_sha256 for o in occurrences if o.object_sha256}
        results = tuple(r for r in self.bundle.results if r.attempt.occurrence_id in selected)
        evidence = {r.raw_evidence.sha256: self.evidence[r.raw_evidence.sha256] for r in results if r.raw_evidence}
        text_keys = {e.locator.text_sha256 for r in results for e in r.elements if e.locator.kind == "text"}
        bundle = SourceBundle(manifest=SourceManifest(
            objects=tuple(o for o in self.bundle.manifest.objects if o.sha256 in hashes), occurrences=occurrences,
            inventories=tuple(i for i in self.bundle.manifest.inventories if i.occurrence_id in selected)), results=results)
        raster_keys = {r["sha256"] for data in evidence.values() for r in json.loads(data).get("rasters", [])}
        recognition_keys = {r.attempt.external_recognition.response_sha256 for r in results
                            if r.attempt.external_recognition}
        result = Delivery(bundle, {h: self.objects[h] for h in hashes}, evidence, {h: self.texts[h] for h in text_keys},
                          rasters={h: self.rasters[h] for h in raster_keys},
                          recognitions={h: self.recognitions[h] for h in recognition_keys})
        result.verify()
        return result

    def verify(self):
        for namespace in (self.objects, self.evidence, self.texts, self.rasters, self.recognitions):
            if any(digest(data) != key for key, data in namespace.items()):
                raise ValueError("Artifact content does not match its address")
        for item in self.bundle.manifest.objects:
            if item.sha256 not in self.objects or len(self.objects[item.sha256]) != item.byte_size:
                raise ValueError("Missing or wrong-size original object")
        for result in self.bundle.results:
            ref = result.raw_evidence
            if ref:
                verify_evidence(ref, self.objects[ref.source_sha256], self.evidence[ref.sha256])
                raw = json.loads(self.evidence[ref.sha256])
                if result.attempt.parser_protections is not None:
                    expected_scopes = {"parser": result.attempt.parser_protections.model_dump(mode="json"),
                                       "recognition": result.attempt.recognition_protections.model_dump(mode="json")}
                    if raw.get("protection_scopes") != expected_scopes:
                        raise ValueError("Execution protection scopes differ from their frozen evidence")
                elif raw.get("protection_scopes") is not None:
                    raise ValueError("Frozen protection scopes are missing from the reading attempt")
                for raster in raw.get("rasters", []):
                    if (raster["sha256"] not in self.rasters
                            or len(self.rasters[raster["sha256"]]) != raster["byte_size"]):
                        raise ValueError("Missing or wrong-size frozen recognition raster")
                if raw.get("source_layers") or any(e.locator.kind == "pdf" for e in result.elements):
                    from .visual import verify_layers
                    verify_layers(raw, ref.source_sha256)
                external = result.attempt.external_recognition
                if external is not None:
                    from .external_recognition import verify as verify_recognition
                    verify_recognition(raw, self.recognitions.get(external.response_sha256), ref.source_sha256,
                                       external, result.attempt.limits)
                elif "recognition" in raw:
                    raise ValueError("A taken-over recognition is missing from its reading attempt")
                if (raw["elements"] != [e.model_dump(mode="json") for e in result.elements]
                        or raw["issues"] != [i.model_dump(mode="json") for i in result.issues]
                        or raw["status"] != result.status):
                    raise ValueError("Structured reading differs from its frozen evidence")
                children = [o for o in self.bundle.manifest.occurrences if o.parent_id == result.attempt.occurrence_id]
                if len(children) != len(raw["children"]):
                    raise ValueError("Child inventory differs from its frozen evidence")
                for child, recorded in zip(children, raw["children"], strict=True):
                    expected_sha = recorded.get("sha256")
                    if expected_sha is None and "data" in recorded:
                        expected_sha = digest(base64.b64decode(recorded["data"], validate=True))
                    if child.object_sha256 != expected_sha or child.original_name != recorded["name"]:
                        raise ValueError("Child occurrence differs from its frozen evidence")
            for element in result.elements:
                if element.locator.kind == "text":
                    loc = element.locator
                    text = self.texts[loc.text_sha256].decode("utf-8")
                    if text[loc.start:loc.end] != element.text:
                        raise ValueError("Text locator no longer identifies its exact value")

    def save(self, destination: Path):
        """Create once. Failure leaves no published bundle, and never replaces one."""
        self.verify()
        destination = Path(destination)
        destination.mkdir(parents=True, exist_ok=False)
        for name, items in (("objects", self.objects), ("evidence", self.evidence), ("texts", self.texts),
                            ("rasters", self.rasters), ("recognitions", self.recognitions)):
            folder = destination / name
            folder.mkdir()
            for key, content in items.items():
                with (folder / key).open("xb") as output:
                    output.write(content)
        payload = canonical_bytes(self.bundle)
        read_bundle(payload)
        with (destination / "bundle.json").open("xb") as output:
            output.write(payload)

    @classmethod
    def load(cls, destination: Path):
        destination = Path(destination)
        inside = destination.resolve()

        def held(path: Path, bound: int) -> bytes:
            # 281: the input guard follows a link in a folder above the file (a store under a short name); a saved
            # reading's own files and subfolders (objects/, evidence/ …) must still lie inside it, as before
            return bounded_file(path, bound, within=inside)

        bundle = read_bundle(held(destination / "bundle.json", 2_000_000))
        # Only content-addressed references in the validated envelope are read.
        object_sizes = {item.sha256: item.byte_size for item in bundle.manifest.objects}
        if (any(size > DEFAULT_LIMITS.input_bytes for size in object_sizes.values())
                or sum(object_sizes.values()) > DEFAULT_LIMITS.expanded_bytes):
            raise ValueError("Saved delivery exceeds the local artifact loading bounds")
        evidence_sizes = {r.raw_evidence.sha256: r.raw_evidence.byte_size for r in bundle.results if r.raw_evidence}
        text_keys = {e.locator.text_sha256 for r in bundle.results for e in r.elements if e.locator.kind == "text"}
        objects = {key: held(destination / "objects" / key, size) for key, size in object_sizes.items()}
        evidence = {key: held(destination / "evidence" / key, size) for key, size in evidence_sizes.items()}
        texts = {key: held(destination / "texts" / key, 400_000) for key in text_keys}
        raster_sizes = {}
        for data in evidence.values():
            for raster in json.loads(data).get("rasters", []):
                key, size = raster["sha256"], raster["byte_size"]
                if (not isinstance(key, str) or len(key) != 64 or any(c not in "0123456789abcdef" for c in key)
                        or type(size) is not int or not 0 < size <= DEFAULT_LIMITS.expanded_bytes):
                    raise ValueError("Invalid saved raster reference")
                if key in raster_sizes and raster_sizes[key] != size:
                    raise ValueError("Conflicting saved raster size")
                raster_sizes[key] = size
        if sum(raster_sizes.values()) + sum(object_sizes.values()) > DEFAULT_LIMITS.expanded_bytes:
            raise ValueError("Saved source and raster bytes exceed the delivery bound")
        rasters = {key: held(destination / "rasters" / key, size) for key, size in raster_sizes.items()}
        # 124: only the recognitions a validated attempt names, each within its stated size
        recognition_sizes = {r.attempt.external_recognition.response_sha256: r.attempt.external_recognition.byte_size
                             for r in bundle.results if r.attempt.external_recognition}
        recognitions = {key: held(destination / "recognitions" / key, size)
                        for key, size in recognition_sizes.items()}
        delivery = cls(bundle, objects, evidence, texts, rasters=rasters, recognitions=recognitions)
        delivery.verify()
        return delivery


def read_files(paths: list[Path], *, limits: ReadLimits = DEFAULT_LIMITS, ocr: bool = False,
               recognition: bytes | None = None, ocr_pages: tuple[int, ...] = (),
               local: LocalEngine | None = None) -> Delivery:
    """124: `recognition` (the canonical bytes of a kept Azure recognition of the root document) is taken over for
    its unread visual pages instead of local OCR, which it excludes. 282 (V4): `ocr_pages` are the root document's
    pages (a text PDF's scanned pages) its local OCR reads, those pages only; they exclude a whole document's OCR. 284
    (W2): with a `recognition` too, the named pages are taken over from it instead (detection's Azure recognition of
    those pages), never recognised locally, and the reading's other visual pages stay as without it. `local` is the engine
    the caller discovered (`local_ocr`) for the identity it gave the reading; without it the engine is discovered here."""
    if recognition is not None and ocr:
        raise ValueError("A taken-over recognition excludes local OCR")
    ocr_pages = page_list(ocr_pages)
    if ocr_pages and ocr:
        raise PageListError("A document's page list excludes a whole document's OCR")
    inputs = []
    selected_in: dict[Path, Path] = {}  # 281: a walked file -> the resolved folder it was selected in
    for selected in map(Path, paths):
        if selected.is_dir() and not selected.is_symlink():
            root = selected.resolve()
            for parent, directories, files in os.walk(selected, followlinks=False):
                for name in sorted(directories):
                    path = Path(parent, name)
                    if _redirected(path, _place(path)):
                        inputs.append(path)
                        directories.remove(name)
                for name in sorted(files):
                    inputs.append(Path(parent, name))
                    selected_in[inputs[-1]] = root
                limited(len(inputs) > 500, "Folder inventory exceeds the 500-file experiment limit")
        else:
            inputs.append(selected)
    if not inputs:
        raise ValueError("No input files were offered")
    if ocr_pages and len(inputs) != 1:
        raise PageListError("A page list names the pages of one document")
    if ocr_pages and inputs[0].suffix.lower() != ".pdf":
        raise PageListError("A page list names a PDF's pages")
    limited(len(inputs) > 500, "Input inventory exceeds the experiment limit")
    version = implementation_version()
    engine, missing_ocr = None, None
    recognises = ocr or (bool(ocr_pages) and recognition is None)  # 284 (W2): taken-over pages need no engine
    if recognises:
        engine, missing_ocr = local if local is not None else local_ocr()
    model_sha = engine.fingerprint if engine else digest(b"ocr-unavailable" if recognises else b"no-models")
    config_sha = (digest(json_bytes({"limits": limits.model_dump(mode="json"), "local_ocr": True})) if ocr
                  else digest(json_bytes({"limits": limits.model_dump(mode="json"), "recognition_pages": list(ocr_pages)}))
                  if ocr_pages and recognition is not None
                  else digest(json_bytes({"limits": limits.model_dump(mode="json"), "local_ocr": True,
                                          "pages": list(ocr_pages)})) if ocr_pages else limits.digest())
    source_version = "intake:" + uuid4().hex
    objects, object_models, evidence, texts, invocations, cache = {}, {}, {}, {}, {}, {}
    rasters, recognitions, externals = {}, {}, {}
    occurrences, inventories, results = [], [], []
    total_bytes = 0
    total_elements = 0

    def append(name, data, *, parent=None, role="document", depth=0, missing=None):
        nonlocal total_bytes, total_elements
        limited(len(occurrences) >= 900, "Source tree occurrence limit exceeded")
        oid = f"o{len(occurrences)}"
        if missing:
            occurrences.append(SourceOccurrence(occurrence_id=oid, parent_id=parent, source_version=source_version,
                original_name=name[:512] or "unnamed", role="email" if name.lower().endswith(".eml") else role,
                acquisition="missing" if missing.code == "download_missing" else "excluded",
                issues=(Issue(stage="acquisition", code=missing.code, message=str(missing)[:512]),)))
            if name.lower().endswith(".eml"):
                inventories.append(ChildInventory(occurrence_id=oid, completeness="unknown", expected_children=None,
                    issues=(Issue(stage="acquisition", code="inventory_unknown", message="Email could not be acquired"),)))
            return
        total_bytes += len(data)
        limited(total_bytes > limits.expanded_bytes, "Whole source tree byte limit exceeded")
        content_sha = digest(data)
        objects[content_sha] = data
        occurrences.append(SourceOccurrence(occurrence_id=oid, parent_id=parent, source_version=source_version,
            original_name=name[:512] or "unnamed", role="email" if name.lower().endswith(".eml") else role,
            acquisition="received", object_sha256=content_sha))
        failure = None
        take_over = recognition is not None and parent is None
        # 282 (V4): the one root document's pages only (a PDF, whose embedded files stay unopened, so no child is read
        # by them); no child is the root itself, so the key needs no pages
        pages = ocr_pages if parent is None else ()
        key = (content_sha, Path(name).suffix.lower(), take_over)
        response = cache.get(key)
        if response is None:
            try:
                if depth >= limits.source_tree_depth:
                    raise ReadFailure("resource_limited", "resource_limit", "Source tree depth limit exceeded")
                invocations[content_sha] = invocations.get(content_sha, 0) + 1
                started = time.monotonic()
                # 284 (W2): the named pages of a take-over come from the recognition, so none is rasterised
                response = run(data, name, limits, recognise=ocr, recognise_pages=() if take_over else pages)
                if take_over:
                    from .external_recognition import finish as take_recognition
                    response, externals[key] = take_recognition(response, content_sha, recognition, limits, pages=pages)
                elif (ocr or pages) and response.get("rasters"):
                    from .visual_ocr import finish
                    response = finish(response, content_sha, engine, limits, started=started, missing=missing_ocr)
                if response.get("ocr"):
                    parser = Protections(**dict.fromkeys(Protections.model_fields, "enforced"))
                    recognition_scope = parser.model_copy(update={"network": "unavailable", "paths": "unavailable"})
                    response["protection_scopes"] = {"parser": parser.model_dump(mode="json"),
                                                       "recognition": recognition_scope.model_dump(mode="json")}
                    response["status"] = "partial"
                    response["issues"].append(Issue(stage="reading", code="protection_unavailable",
                        message="Local OCR enforces resource bounds, but not filesystem or network isolation").model_dump(mode="json"))
                limited(len(json_bytes(evidence_view(response))) > limits.output_bytes,
                        "Reading and recognition evidence exceeds the output bound")
                cache[key] = response
            except ReadFailure as exc:
                failure = exc
        mime = response["mime"] if response else "application/octet-stream"
        object_models[content_sha] = SourceObject(sha256=content_sha, byte_size=len(data), detected_mime=mime)
        protections = Protections(**dict.fromkeys(Protections.model_fields, "enforced" if response else "not_executed"))
        scopes = response.get("protection_scopes") if response else None
        parser_protections = Protections(**scopes["parser"]) if scopes else None
        recognition_protections = Protections(**scopes["recognition"]) if scopes else None
        if scopes:
            protections = parser_protections.combined_with(recognition_protections)
        external = externals.get(key) if response else None
        attempt = ParseAttempt(attempt_id=f"read:{oid}", occurrence_id=oid, source_sha256=content_sha,
            parser_name=response["parser"] if response else "native-unavailable", parser_version=version,
            config_sha256=config_sha, models_sha256=model_sha, execution="reader", limits=limits,
            protections=protections, parser_protections=parser_protections,
            recognition_protections=recognition_protections, external_recognition=external)
        if external is not None:
            recognitions[external.response_sha256] = recognition
        if failure:
            results.append(ParsedDocument(attempt=attempt, status=failure.status,
                issues=(Issue(stage="reading", code=failure.code, message=str(failure)[:512]),)))
            if name.lower().endswith(".eml"):
                inventories.append(ChildInventory(occurrence_id=oid, completeness="unknown", expected_children=None,
                    issues=(Issue(stage="acquisition", code="inventory_unknown", message="Email reading did not establish attachment count"),)))
            return
        raw = json_bytes(evidence_view(response))
        for raster in response.get("rasters", []):
            content = base64.b64decode(raster["data"], validate=True)
            if digest(content) != raster["sha256"] or len(content) != raster["byte_size"]:
                raise ValueError("Frozen raster differs from its reading receipt")
            rasters[raster["sha256"]] = content
        limited(sum(map(len, rasters.values())) + total_bytes > limits.expanded_bytes,
                "Source and raster bytes exceed the delivery bound")
        raw_sha = digest(raw)
        evidence[raw_sha] = raw
        ref = EvidenceRef(sha256=raw_sha, byte_size=len(raw), source_sha256=content_sha,
                          reader_key=attempt.reader_key(), media_type="application/json")
        payload = {"attempt": attempt.model_dump(mode="json"), "status": response["status"],
                   "elements": response["elements"], "issues": response["issues"], "raw_evidence": ref.model_dump(mode="json")}
        result = ParsedDocument.model_validate_json(json_bytes(payload))
        total_elements += len(result.elements)
        limited(total_elements > limits.visited_cells, "Whole source tree element limit exceeded")
        results.append(result)
        texts.update({key: text.encode("utf-8") for key, text in response["texts"].items()})
        children = response["children"]
        if children or name.lower().endswith(".eml"):
            unknown = any("MIME" in i.message for i in result.issues)
            inventories.append(ChildInventory(occurrence_id=oid, completeness="unknown" if unknown else "complete",
                expected_children=None if unknown else len(children), issues=(Issue(stage="acquisition", code="inventory_unknown",
                    message="MIME defects prevent proving the original attachment denominator"),) if unknown else ()))
        for child in children:
            absent = ReadFailure("corrupt", "download_missing", "No decoded attachment bytes") if child.get("missing") else None
            decoded = b"" if absent else base64.b64decode(child["data"], validate=True)
            if not absent and (digest(decoded) != child["sha256"] or len(decoded) != child["byte_size"]):
                raise ValueError("Decoded child differs from its frozen structural evidence")
            append(child["name"], decoded,
                   parent=oid, role=child["role"], depth=depth + 1, missing=absent)

    for path in inputs:
        try:
            data = bounded_file(path, limits.input_bytes, within=selected_in.get(path))
        except (OSError, ReadFailure) as exc:
            failure = exc if isinstance(exc, ReadFailure) else ReadFailure("corrupt", "download_missing", "Input could not be acquired")
            append(path.name, b"", missing=failure)
        else:
            append(path.name, data)
    bundle = SourceBundle(manifest=SourceManifest(objects=tuple(object_models.values()), occurrences=tuple(occurrences),
                                                  inventories=tuple(inventories)), results=tuple(results))
    read_bundle(canonical_bytes(bundle))
    delivery = Delivery(bundle, objects, evidence, texts, invocations, rasters, recognitions)
    delivery.verify()
    return delivery
