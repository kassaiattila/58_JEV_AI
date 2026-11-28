# Pitfalls

**Plain-language summary.** These are traps met in earlier work on PDF reading and OCR, on JEV calls, on Burr and
on the data, each with what to do about it. They are needed only when working on those parts, so they live here
rather than in the always-loaded rules. The traps that matter in every session (encoding, the live service, git
from the tools, the shell, the internal documents) stay in `CLAUDE.md` section 7.

- **PDF and OCR:**
  - `pdfplumber layout=True` glues words together, so word-level reconstruction is needed (`jav/documents/pdf.py`). A broken font triggers OCR; if that yields no text either, the result is `needs_ocr`.
  - tesseract is not on the PATH. The Hungarian language pack is only in `tools/tessdata` (`--tessdata-dir`). `tsv` output needs `-c tessedit_create_tsv=1`.
  - Azure DI is reached only with this installation's own endpoint and key; without them a weak scan keeps its local text with an `ocr:escalation_blocked:not_configured` to-do, and a machine without tesseract has no local OCR (Azure stands in within a run's budget).
- **JEV:**
  - Many candidates plus a long state produce `max_tokens_exceeded` (400); the call site's `request_char_budget` / `option_context_max` settings help.
  - A "different kind of number" (e.g. a phone number offered as a tax number) only gets a probability of 0.57–0.63, so a check-digit validator is mandatory.
  - Any change to a Choice criterion produces a new cache key, so every case becomes a live call. Never mix two registry versions in a determinism measurement.
- **Burr:** needs `[tracking-client,tracking-server]` + `loguru`. The `[start]` extra pulls in streamlit.
- **Data:** the legacy inbox folders only contain attachments; the email bodies stayed in the legacy Postgres. Labelling in Markdown tables does not work; labelling only works with a full-text view.
