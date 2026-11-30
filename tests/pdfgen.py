"""Synthetic PDF with a text layer for the tests (no external package). ASCII text only, in Helvetica."""

from pathlib import Path


def _escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def write_text_pdf(path: Path, lines: list[str]) -> Path:
    stream = "BT /F1 11 Tf 14 TL 50 800 Td " + " ".join(f"({_escape(line)}) Tj T*" for line in lines) + " ET"
    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        f"<< /Length {len(stream.encode('latin-1'))} >>\nstream\n{stream}\nendstream",
    ]
    return write_objects(path, [body.encode("latin-1") for body in objects])


def write_objects(path: Path, objects: list[bytes]) -> Path:
    """The PDF file of `objects`, numbered from 1 (object 1 is the catalogue), with its cross-reference table and
    trailer: the one writer of the hand-built test PDFs."""
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    out += "".join(f"{o:010d} 00000 n \n" for o in offsets).encode()
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    path.write_bytes(bytes(out))
    return path


SCAN_DPI = 150  # the scanned page's picture: an A4 page at 150 DPI (1240 x 1754 pixels)


def _scan_picture(lines: list[str]) -> tuple[int, int, bytes]:
    """A grey A4 page picture with `lines` drawn large and black, as a scanner would give a printed page."""
    from PIL import Image, ImageDraw, ImageFont

    width, height = round(595 * SCAN_DPI / 72), round(842 * SCAN_DPI / 72)
    picture = Image.new("L", (width, height), 255)
    draw, font = ImageDraw.Draw(picture), ImageFont.load_default(size=36)
    for i, line in enumerate(lines):
        draw.text((120, 160 + 64 * i), line, fill=0, font=font)
    return width, height, picture.tobytes()


def write_mixed_pdf(path: Path, pages: list[tuple[str, list[str]] | tuple[str, list[str], tuple[int, int]]]) -> Path:
    """282: a PDF whose pages are either text (`("text", lines)`: Helvetica, a text layer of its own) or scans
    (`("scan", lines)`: a full-page picture of the lines, no text layer), in the given order. The scans' words are known,
    so a recognition of them can be measured against `lines`. A `("stamped", lines)` page is a scan of `lines[1:]` with
    `lines[0]` over it in the text layer, as an electronic signature stamps a scanned page. A page is A4 unless a third
    item gives its size in points (`("text", lines, (2380, 3368))`). A `("logo", lines)` page is a text page with a
    small picture in its top right corner, as a letterhead's logo: not a scan. ASCII text only; built by hand, like
    `write_text_pdf`."""
    import zlib

    n = len(pages)
    objects: dict[int, bytes] = {
        1: b"<< /Type /Catalog /Pages 2 0 R >>",
        2: f"<< /Type /Pages /Kids [{' '.join(f'{4 + 3 * i} 0 R' for i in range(n))}] /Count {n} >>".encode(),
        3: b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    }
    for i, spec in enumerate(pages):
        kind, lines = spec[0], spec[1]
        width_pt, height_pt = spec[2] if len(spec) > 2 else (595, 842)
        page, contents, picture = 4 + 3 * i, 5 + 3 * i, 6 + 3 * i
        if kind in ("scan", "stamped"):
            width, height, pixels = _scan_picture(lines[1:] if kind == "stamped" else lines)
            data = zlib.compress(pixels)
            objects[picture] = (f"<< /Type /XObject /Subtype /Image /Width {width} /Height {height} /ColorSpace /DeviceGray"
                                f" /BitsPerComponent 8 /Filter /FlateDecode /Length {len(data)} >>\nstream\n").encode()
            objects[picture] += data + b"\nendstream"
            stream = f"q {width_pt} 0 0 {height_pt} 0 0 cm /Scan Do Q".encode()
            resources = f"/XObject << /Scan {picture} 0 R >>"
            if kind == "stamped":
                stream += f" BT /F1 8 Tf 40 30 Td ({_escape(lines[0])}) Tj ET".encode("latin-1")
                resources += " /Font << /F1 3 0 R >>"
        elif kind in ("text", "logo"):
            objects[picture] = b"<< >>"  # keeps the numbering regular
            stream = (f"BT /F1 11 Tf 14 TL 50 {height_pt - 42} Td " + " ".join(f"({_escape(ln)}) Tj T*" for ln in lines) + " ET").encode("latin-1")
            resources = "/Font << /F1 3 0 R >>"
            if kind == "logo":
                data = zlib.compress(bytes([0, 128] * 32 * 16))
                objects[picture] = (b"<< /Type /XObject /Subtype /Image /Width 32 /Height 32 /ColorSpace /DeviceGray"
                                    b" /BitsPerComponent 8 /Filter /FlateDecode /Length " + str(len(data)).encode()
                                    + b" >>\nstream\n" + data + b"\nendstream")
                stream += f" q 60 0 0 60 {width_pt - 100} {height_pt - 100} cm /Logo Do Q".encode()
                resources += f" /XObject << /Logo {picture} 0 R >>"
        else:
            raise ValueError(f"a page is text, scan, stamped or logo, not {kind!r}")
        objects[page] = (f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {width_pt} {height_pt}] /Resources << {resources} >>"
                         f" /Contents {contents} 0 R >>").encode()
        objects[contents] = f"<< /Length {len(stream)} >>\nstream\n".encode() + stream + b"\nendstream"
    return write_objects(path, [objects[number] for number in range(1, len(objects) + 1)])


INVOICE_LINES = [
    "SZAMLA",
    "Szamlaszam: MINTA-2026-001",
    "Elado: Minta Kereskedelmi Kft.",
    "Adoszam: 13570008-1-13",
    "Vevo: Proba Szolgaltato Bt.",
    "Kelt: 2026.09.01.  Teljesites: 2026.09.01.  Fizetesi hatarido: 2026.09.15.",
    "Netto osszeg: 10 000 Ft   AFA 27%: 2 700 Ft",
    "Brutto osszesen: 12 700 Ft",
    "Fizetesi mod: atutalas",
]
