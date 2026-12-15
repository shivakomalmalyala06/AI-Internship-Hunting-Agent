"""Shared single-column PDF 1.4 writer helper using reportlab or stdlib FlateDecode."""

from __future__ import annotations

import textwrap
import zlib
from pathlib import Path


def to_ascii_safe(text: str) -> str:
    """Normalize punctuation for clean single-column Latin-1 PDF Type1 rendering."""
    return (
        text.replace("—", "-")
        .replace("–", "-")
        .replace("’", "'")
        .replace("‘", "'")
        .replace("“", '"')
        .replace("”", '"')
        .replace("•", "-")
        .replace("₹", "INR ")
    )


def write_structured_pdf(
    blocks: list[tuple[str, str]],
    output_path: Path,
    *,
    title: str,
    subject: str,
) -> None:
    """Render `(kind, text)` blocks into a clean single-column Helvetica PDF."""
    output_path.parent.mkdir(parents=True, exist_ok=True)

    try:
        from reportlab.lib.pagesizes import A4  # type: ignore[import-not-found]
        from reportlab.pdfgen import canvas  # type: ignore[import-not-found]

        c = canvas.Canvas(str(output_path), pagesize=A4)
        c.setTitle(to_ascii_safe(title))
        c.setSubject(to_ascii_safe(subject))
        _, height = A4
        y = height - 48
        left = 48

        for kind, raw_text in blocks:
            text = to_ascii_safe(raw_text)
            is_bold = kind in {"name", "title", "heading", "subheading"}
            font_name = "Helvetica-Bold" if is_bold else "Helvetica"
            font_size = 15 if kind in {"name", "title"} else (11 if kind == "heading" else 10)
            c.setFont(font_name, font_size)

            prefix = "- " if kind == "bullet" else ""
            wrapped = textwrap.wrap(f"{prefix}{text}", width=92) or [""]
            if kind == "heading":
                y -= 6
            for line in wrapped:
                if y < 48:
                    c.showPage()
                    y = height - 48
                    c.setFont(font_name, font_size)
                c.drawString(left, y, line)
                y -= 14 if font_size <= 11 else 18

        c.save()
        return
    except ImportError:
        pass

    lines_spec: list[tuple[str, int, str]] = []
    for kind, raw_text in blocks:
        text = to_ascii_safe(raw_text)
        font = "F2" if kind in {"name", "title", "heading", "subheading"} else "F1"
        size = 15 if kind in {"name", "title"} else (11 if kind == "heading" else 10)
        prefix = "- " if kind == "bullet" else ""
        if kind == "heading":
            lines_spec.append(("F1", 10, ""))
        for line in textwrap.wrap(f"{prefix}{text}", width=88) or [""]:
            lines_spec.append((font, size, line))

    pages_lines: list[list[tuple[str, int, str]]] = []
    current_page: list[tuple[str, int, str]] = []
    y_cursor = 750
    for font, size, line in lines_spec:
        step = 18 if size >= 15 else 14
        if y_cursor < 50:
            pages_lines.append(current_page)
            current_page = []
            y_cursor = 750
        current_page.append((font, size, line))
        y_cursor -= step
    if current_page:
        pages_lines.append(current_page)

    objects: list[bytes] = []
    page_obj_nums: list[int] = []
    content_streams: list[bytes] = []

    for page in pages_lines:
        ops = ["BT"]
        y = 750
        for font, size, line in page:
            escaped = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
            ops.append(f"/{font} {size} Tf")
            ops.append(f"1 0 0 1 48 {y} Tm")
            ops.append(f"({escaped}) Tj")
            y -= 18 if size >= 15 else 14
        ops.append("ET")
        content_streams.append(zlib.compress("\n".join(ops).encode("latin-1", errors="replace")))

    first_page_num = 6
    for idx in range(len(pages_lines)):
        page_obj_nums.append(first_page_num + idx * 2)

    kids_str = " ".join(f"{num} 0 R" for num in page_obj_nums)
    safe_title = to_ascii_safe(title).replace("(", "[").replace(")", "]")
    safe_subject = to_ascii_safe(subject).replace("(", "[").replace(")", "]")

    objects.append(b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n")
    objects.append(
        f"2 0 obj << /Type /Pages /Kids [{kids_str}] /Count {len(page_obj_nums)} >> endobj\n".encode(
            "ascii"
        )
    )
    objects.append(b"3 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj\n")
    objects.append(b"4 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >> endobj\n")
    objects.append(
        f"5 0 obj << /Title ({safe_title}) /Subject ({safe_subject}) >> endobj\n".encode(
            "latin-1", errors="replace"
        )
    )

    for idx, compressed in enumerate(content_streams):
        page_num = first_page_num + idx * 2
        content_num = page_num + 1
        objects.append(
            (
                f"{page_num} 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
                f"/Contents {content_num} 0 R /Resources << /Font << /F1 3 0 R /F2 4 0 R >> >> >> endobj\n"
            ).encode("ascii")
        )
        objects.append(
            f"{content_num} 0 obj << /Length {len(compressed)} /Filter /FlateDecode >>\nstream\n".encode(
                "ascii"
            )
            + compressed
            + b"\nendstream\nendobj\n"
        )

    pdf = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = [0]
    for obj in objects:
        offsets.append(len(pdf))
        pdf.extend(obj)

    xref_pos = len(pdf)
    pdf.extend(f"xref\n0 {len(offsets)}\n".encode("ascii"))
    pdf.extend(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        pdf.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    pdf.extend(
        f"trailer << /Size {len(offsets)} /Root 1 0 R /Info 5 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode(
            "ascii"
        )
    )
    output_path.write_bytes(bytes(pdf))
