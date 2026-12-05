"""M1 eval: detect golden set from the legacy type-labelled manifests + corpus walk with report + manual sample."""

from __future__ import annotations

import json
import random
import statistics
import time
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from jav.ai import engine as engines
from jav.ai.policy import detect_low_confidence  # 066 Á38: the threshold comes from the policy (227: when asked)
from jav.core import store
from jav.core.config import GOLDEN_MANIFEST, OLD_PROJECT_ROOT, RUNS_DIR
from jav.ai.doc_types import DOC_TYPE_KEYS, OLD_TYPE_MAP

TRIAGE_MANIFEST = OLD_PROJECT_ROOT / "flows" / "doc-triage-bare" / "golden" / "manifest.json"


@dataclass
class DetectCase:
    case_id: str
    path: Path
    expected: str  # in our taxonomy
    old_type: str
    expected_detail: str | None = None  # 122: a local case list may name the expected detailed type (pack) too


def load_case_file(path: Path) -> list[DetectCase]:
    """122: a local case list (`{"cases": [{"case_id", "path", "expected", "expected_detail"?}]}`), kept outside git
    because it names real documents. The expectations are the measurer's own reading of each document, not a golden
    label; a missing file is skipped."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    out = []
    for c in data["cases"]:
        p = Path(c["path"])
        if p.exists():
            out.append(DetectCase(case_id=c["case_id"], path=p, expected=c["expected"], old_type="",
                                  expected_detail=c.get("expected_detail")))
    return out


def load_detect_cases() -> list[DetectCase]:
    """Union: doc-triage golden set (60, type label) + doc-extract golden set (type = type_key). Deduplicated by
    path."""
    seen: dict[Path, DetectCase] = {}
    for manifest, label_key in ((TRIAGE_MANIFEST, "expected"), (GOLDEN_MANIFEST, "type_key")):
        if not manifest.exists():
            continue
        m = json.loads(manifest.read_text(encoding="utf-8"))
        for c in m.get("cases", []):
            old = c.get(label_key) or c.get("type_key")
            path = OLD_PROJECT_ROOT / c["input_ref"].lstrip("/")
            if path.suffix.lower() != ".pdf" or not path.exists() or path in seen:
                continue
            mapped = OLD_TYPE_MAP.get(old, "other")
            seen[path] = DetectCase(case_id=c["id"], path=path, expected=mapped, old_type=old)
    return list(seen.values())


def detect_golden(use_cache: bool = True, *, engine: str = "jev", descriptions: bool = True,
                  budget_usd: Decimal | None = None, cases: list[DetectCase] | None = None,
                  label: str = "golden") -> list[dict[str, Any]]:
    """`engine` (265): the AI engine measured; one without a judgement service (086: until 265 `jev=False`) has GPT
    recognise the type (`jav/ai/detect_gpt.py`), where `descriptions=False` offers the types by their keys only (the
    measured alternative). `budget_usd`: a hard budget for the whole measurement (the owner's sub-budget), for the
    budget of the provider that answers (122; 265: `jav.ai.engine.Engine.answerer`); the other providers and Azure get
    none, so they cannot be called. A GPT call over it is a `detect:gpt_failed` row. `cases` / `label` (122):
    a local case list instead of the golden set (`load_case_file`), and the name of the output file."""
    from jav.ai import detect_gpt
    from jav.flows.flow_detect import run_detect
    from jav.core import calls, providers

    e = engines.get(engine)
    cases = load_detect_cases() if cases is None else cases
    rows: list[dict[str, Any]] = []
    stamp = f"{datetime.now():%Y%m%d_%H%M%S}"
    limits = {providers.budget_of(e.answerer): budget_usd} if budget_usd is not None else {}
    if not limits:  # 160 (review AI-8): without a budget only earlier answers count
        print(calls.NO_BUDGET_NOTE)
    with (calls.measurement(f"measure-{stamp}-detect", limits, reuse=use_cache),
          detect_gpt.use_type_descriptions(descriptions)):
        for case in cases:
            t0 = time.perf_counter()
            st = run_detect(str(case.path), use_cache=use_cache, engine=e.id)
            r, d = st.result, st.detail
            rows.append({
                "case_id": case.case_id, "expected": case.expected, "old_type": case.old_type,
                "expected_detail": case.expected_detail,
                "got": r.doc_type if r else None, "confidence": r.confidence if r else None,
                "issuer_hu": r.issuer_hu if r else None, "language": r.language if r else None,
                "status": st.final_status, "seconds": round(time.perf_counter() - t0, 2),
                "top3": dict(sorted(r.probabilities.items(), key=lambda kv: -kv[1])[:3]) if r else {},
                "parent": r.parent if r else None, "parent_prob": r.parent_prob if r else None,
                # 086: which engine answered, whether its confidence was measurable, the detailed type and the cost
                "engine": r.engine if r else e.id, "measured": r.measured if r else None,
                "detail_type": d.key if d else None, "detail_method": d.method if d else None,
                "detail_conf": d.confidence if d else None, "cost_usd": r.call.cost_usd if r else None,
                "review_reasons": list(st.review_reasons) + list(st.detail_reasons),
            })
    RUNS_DIR.mkdir(exist_ok=True)
    variant = e.runs + ("" if e.judged or descriptions else "_keys")
    out = RUNS_DIR / f"{stamp}_detect_{label}{variant}.jsonl"
    out.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")
    print_detect_report(rows, label)
    print(f"\nRaw runs: {out}")
    return rows


def detect_determinism(n: int = 3, limit: int | None = None, *, engine: str = "jev") -> None:
    """n repeated runs WITHOUT cache on the detect golden set (under `no_cache_write()`, the reference cache is
    untouched): type flips per case, confidence spread. The rows fit the determinism section of the eval report.
    `engine` (265): the AI engine measured; without a judgement service (160-D) GPT recognises the type, every run a
    live call (a measurement reuses no earlier answer)."""
    from jav.flows.flow_detect import run_detect

    cases = load_detect_cases()
    if limit:
        cases = cases[:limit]
    per_case: dict[str, list[dict[str, Any]]] = defaultdict(list)
    with engines.no_cache_write(engine):
        for k in range(n):
            for case in cases:
                st = run_detect(str(case.path), use_cache=False, engine=engine)
                r = st.result
                if r is None:
                    continue
                per_case[case.case_id].append({
                    "case_id": case.case_id, "expected": case.expected, "old_type": case.old_type, "got": r.doc_type,
                    "confidence": r.confidence, "issuer_hu": r.issuer_hu, "language": r.language, "status": st.final_status,
                    "top3": dict(sorted(r.probabilities.items(), key=lambda kv: -kv[1])[:3]), "parent": r.parent, "parent_prob": r.parent_prob,
                    "run_no": k + 1,
                })
            print(f"  {k + 1}/{n} round(s) done")
    flips = 0
    stds: list[float] = []
    for cid, rs in per_case.items():
        if len({r["got"] for r in rs}) > 1:
            flips += 1
            print(f"  FLIP {cid}: {[r['got'] for r in rs]} conf={[r['confidence'] for r in rs]}")
        if len(rs) > 1:
            stds.append(statistics.pstdev(r["confidence"] for r in rs))
    print(f"\n### Detect determinism - {len(per_case)} case(s) × {n} run(s) (without the cache)")
    print(f"**Flips (another type between runs):** {flips}/{len(per_case)}")
    if stds:
        print(f"**Choice confidence spread:** mean {statistics.mean(stds):.4f}, max {max(stds):.4f}")
    RUNS_DIR.mkdir(exist_ok=True)
    out = RUNS_DIR / f"{datetime.now():%Y%m%d_%H%M%S}_detect_determinism{engines.get(engine).runs}.jsonl"
    out.write_text("\n".join(json.dumps(r, ensure_ascii=False) for rs in per_case.values() for r in rs) + "\n", encoding="utf-8")
    print(f"Raw runs: {out}")


def print_detect_report(rows: list[dict[str, Any]], label: str = "golden") -> None:
    scored = [r for r in rows if r["status"] == "done"]
    ocr = [r for r in rows if r["status"] == "needs_ocr"]
    print(f"\n### Detect golden - {len(scored)} case(s) with text (+{len(ocr)} needs_ocr, left out)\n")
    print("| expected type | n | as expected | mean conf | mistakes |\n|---|---|---|---|---|")
    by_exp: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in scored:
        by_exp[r["expected"]].append(r)
    total_ok = 0
    for exp, rs in sorted(by_exp.items()):
        ok = sum(r["got"] == exp for r in rs)
        total_ok += ok
        wrong = Counter(r["got"] for r in rs if r["got"] != exp)
        print(f"| {exp} | {len(rs)} | {ok / len(rs):.0%} | {statistics.mean(r['confidence'] for r in rs):.2f} | "
              f"{', '.join(f'{k}×{v}' for k, v in wrong.items()) or '-'} |")
    print(f"\n**In all:** {total_ok}/{len(scored)} = {total_ok / max(len(scored), 1):.1%}")
    low = [r for r in scored if r["confidence"] < detect_low_confidence()]
    print(f"**confidence < 0,6:** {len(low)}/{len(scored)}")
    from jav.evals.goldens import disputes  # 313: the owner's disputed labels, said beside the case

    apart = disputes("types") if label == "golden" else {}  # a local case list (--cases) is not the golden set
    for r in scored:
        if r["got"] != r["expected"]:
            d = apart.get(r["case_id"])  # a dispute holds only while the case keeps the label it disputes (as `measure`)
            said = ("" if d is None else
                    " - a disputed label, not counted by `measure` (configs/golden_disputes.json)" if r["expected"] == d["label"]
                    else f" - its dispute names {d['label']}, a label it no longer has: counted by `measure`")
            print(f"  - {r['case_id']}: expected {r['expected']}, got {r['got']} ({r['confidence']:.2f}) top3={r['top3']}{said}")
    detailed = [r for r in scored if r.get("expected_detail")]
    if detailed:  # 122: a case list may name the expected detailed type; an open one (None) is counted as such
        same = sum(r.get("detail_type") == r["expected_detail"] for r in detailed)
        print(f"**detailed type as expected:** {same}/{len(detailed)}")
        for r in detailed:
            if r.get("detail_type") != r["expected_detail"]:
                print(f"  - {r['case_id']}: expected {r['expected_detail']}, got {r.get('detail_type')} ({r.get('detail_method')})")


# --- corpus walk -------------------------------------------------------------------------------


def iter_pdfs(root: Path) -> list[Path]:
    return sorted({p for p in root.rglob("*") if p.suffix.lower() == ".pdf"})


def _already_detected() -> set[str]:
    with store.connect() as c:
        return {r["source_path"] for r in c.execute("SELECT source_path FROM documents WHERE doc_type IS NOT NULL OR has_text = 0")}


def detect_corpus(root: Path, *, limit: int | None = None, force: bool = False, use_cache: bool = True, redo_unknown: bool = False,
                  engine: str = "jev") -> None:
    from jav.flows.flow_detect import run_detect

    pdfs = iter_pdfs(root)
    if redo_unknown:
        # JEV's 'unknown' results (typically a broken text layer): again with the stricter has_text_layer test
        with store.connect() as c:
            redo = {r["source_path"] for r in c.execute("SELECT source_path FROM documents WHERE doc_type = 'unknown' OR type_conf < ?", (detect_low_confidence(),))}
        todo = [p for p in pdfs if str(p) in redo]
    else:
        done_paths = set() if force else _already_detected()
        todo = [p for p in pdfs if str(p) not in done_paths]
    if limit:
        todo = todo[:limit]
    print(f"{len(pdfs)} PDF(s), to process: {len(todo)} (done: {len(pdfs) - len(todo)})")
    t0 = time.perf_counter()
    errors: list[str] = []
    for i, p in enumerate(todo, 1):
        try:
            st = run_detect(str(p), use_cache=use_cache, engine=engine)
            tag = st.result.doc_type if st.result else st.final_status
            conf = f"{st.result.confidence:.2f}" if st.result else "-"
        except Exception as exc:  # noqa: BLE001 - one faulty PDF must not stop the walk
            errors.append(f"{p.name}: {type(exc).__name__}: {exc}")
            tag, conf = "ERROR", "-"
        if i % 25 == 0 or i == len(todo):
            print(f"  {i}/{len(todo)}  {time.perf_counter() - t0:6.0f}s  last: {p.name[:50]} -> {tag} {conf}")
    if errors:
        print(f"\nErrors ({len(errors)}):")
        for e in errors[:20]:
            print("  - " + e)
    print_corpus_report(root)


def print_corpus_report(root: Path) -> None:
    with store.connect() as c:
        rows = [dict(r) for r in c.execute("SELECT * FROM documents WHERE source_path LIKE ?", (str(root) + "%",))]
    if not rows:
        print("no data")
        return
    years = sorted({r["year"] for r in rows if r["year"]}, key=int)
    types = [t for t in DOC_TYPE_KEYS if any(r["doc_type"] == t for r in rows)] + ["needs_ocr"]
    print(f"\n### Corpus - {len(rows)} document(s), type × year\n")
    print("| type | " + " | ".join(str(y) for y in years) + " | total | mean conf |\n|---|" + "---|" * (len(years) + 2))
    for t in types:
        rs = [r for r in rows if (r["doc_type"] == t) or (t == "needs_ocr" and r["has_text"] == 0)]
        if not rs:
            continue
        cells = [str(sum(1 for r in rs if r["year"] == y)) for y in years]
        confs = [r["type_conf"] for r in rs if r["type_conf"] is not None]
        print(f"| {t} | " + " | ".join(cells) + f" | {len(rs)} | {statistics.mean(confs):.2f} |" if confs else f"| {t} | " + " | ".join(cells) + f" | {len(rs)} | - |")
    low = [r for r in rows if r["type_conf"] is not None and r["type_conf"] < detect_low_confidence()]
    print(f"\n**confidence < 0,6:** {len(low)}/{len(rows)}  ·  **nyitott review:** {store.stats()['review_open']}")
    for r in sorted(low, key=lambda r: r["type_conf"])[:15]:
        print(f"  - {Path(r['source_path']).name[:60]}: {r['doc_type']} ({r['type_conf']:.2f})")


def write_manual_sample(root: Path, n: int = 40, seed: int = 1) -> Path:
    """Manual check list in Markdown: stratified random sample (proportional per type, at least 2)."""
    from jav.documents.pdf import read_document

    with store.connect() as c:
        rows = [dict(r) for r in c.execute("SELECT * FROM documents WHERE doc_type IS NOT NULL AND source_path LIKE ?", (str(root) + "%",))]
    random.seed(seed)
    by_type: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        by_type[r["doc_type"]].append(r)
    sample: list[dict[str, Any]] = []
    for t, rs in by_type.items():
        k = max(2, round(n * len(rs) / max(len(rows), 1)))
        sample.extend(random.sample(rs, min(k, len(rs))))
    sample = sample[:n] if len(sample) > n else sample
    lines = [f"# Detect manual check - {len(sample)} sample(s) ({datetime.now():%Y-%m-%d})", "",
             "Mark: ✅ right / ❌ wrong (+ the right type). The file name opens in OneDrive.", "",
             "| # | right? | prediction | conf | issuer_hu | file | first lines |", "|---|---|---|---|---|---|---|"]
    for i, r in enumerate(sorted(sample, key=lambda r: (r["doc_type"], r["type_conf"])), 1):
        try:
            head = " ⏎ ".join(read_document(r["source_path"]).lines[:3])[:140].replace("|", "¦")
        except Exception:  # noqa: BLE001
            head = "(unreadable)"
        lines.append(f"| {i} | | {r['doc_type']} | {r['type_conf']:.2f} | {r['issuer_hu']:.2f} | {Path(r['source_path']).name[:60].replace('|', '¦')} | {head} |")
    RUNS_DIR.mkdir(exist_ok=True)
    out = RUNS_DIR / f"{datetime.now():%Y%m%d_%H%M%S}_detect_manual_sample.md"
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out
