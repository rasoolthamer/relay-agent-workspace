"""Bounded, in-memory rendering. Titles never become filesystem paths."""

import csv
import hashlib
import io
import json
import re
import textwrap
from pathlib import Path
from threading import Lock

from sqlalchemy import func, select

from .db import artifacts, files
from .tools import ToolError

FORMATS = {"txt", "md", "py", "js", "ts", "csv", "json", "xlsx", "docx", "pptx", "pdf", "png"}
font_lock = Lock()


def lines(text, width):
    return [part for line in text.splitlines() for part in (textwrap.wrap(line, width) or [""])]


def pdf(stream, text):
    import arabic_reshaper
    from bidi.algorithm import get_display
    from pypdf import PdfReader
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.pdfgen.canvas import Canvas

    with font_lock:
        font = next(
            (
                p
                for p in ("C:/Windows/Fonts/arial.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")
                if Path(p).exists()
            ),
            None,
        )
        if font is None:
            raise ToolError("PDF rendering requires Arial or DejaVu Sans")
        pdfmetrics.registerFont(TTFont("Relay", font))
        page = Canvas(stream, pagesize=(612, 792))
        for i, line in enumerate(lines(text, 52)):
            if i and i % 39 == 0:
                page.showPage()
            page.setFont("Relay", 10)
            y = 740 - 18 * (i % 39)
            if re.search(r"[\u0600-\u06ff]", line):
                page.drawRightString(566, y, get_display(arabic_reshaper.reshape(line)))
            else:
                page.drawString(46, y, line)
        page.save()
    if not PdfReader(stream).pages:
        raise ValueError()


def render(fmt, text):
    buf = io.BytesIO()
    if not text.strip() or len(text) > 64000 or text.count("\n") > 1500:
        raise ValueError()
    if fmt in ("csv", "xlsx"):
        rows = [
            [
                ("'" if c.lstrip().startswith(("=", "+", "-", "@")) or c.startswith(("\t", "\r")) else "") + c
                for c in row
            ]
            for row in csv.reader(io.StringIO(text), strict=True)
        ]
        if any(len(row) > 256 or any(len(cell) > 32767 for cell in row) for row in rows):
            raise ValueError()
        if fmt == "csv":
            output = io.StringIO()
            csv.writer(output).writerows(rows)
            return output.getvalue().encode("utf-8-sig")
        from openpyxl import Workbook, load_workbook

        book = Workbook()
        for row in rows:
            book.active.append(row)
        book.save(buf)
        load_workbook(buf, read_only=True).close()
    elif fmt == "pptx":
        from pptx import Presentation
        from pptx.util import Pt

        deck = Presentation()
        for section in re.split(r"(?m)^#{1,3}\s+", text):
            if not section.strip():
                continue
            head, *body = lines(section.strip(), 42)
            chunks = [body[i : i + 10] for i in range(0, len(body), 10)] or [[]]
            for chunk in chunks:
                if len(deck.slides) >= 60:
                    raise ValueError()
                slide = deck.slides.add_slide(deck.slide_layouts[1])
                for shape, value, points in [
                    (slide.shapes.title, head, 26),
                    (slide.placeholders[1], "\n".join(chunk), 17),
                ]:
                    shape.text = value
                    for para in shape.text_frame.paragraphs:
                        para.font.size = Pt(points)
        deck.save(buf)
        if not Presentation(buf).slides:
            raise ValueError()
    elif fmt == "docx":
        from docx import Document

        doc = Document()
        for line in text.splitlines():
            if line.startswith("# "):
                doc.add_heading(line[2:], level=1)
            else:
                doc.add_paragraph(line)
        doc.save(buf)
        if not Document(buf).paragraphs:
            raise ValueError()
    elif fmt == "pdf":
        pdf(buf, text)
    elif fmt == "png":
        from PIL import Image, ImageDraw, ImageFont

        content = lines(text, 64)
        if len(content) > 50:
            raise ValueError()
        img = Image.new("RGB", (1300, 100 + 40 * len(content)), "white")
        ImageDraw.Draw(img).multiline_text(
            (32, 32), "\n".join(content), font=ImageFont.load_default(size=26), fill="black"
        )
        img.save(buf, "PNG")
        Image.open(buf).verify()
    elif fmt == "json":
        return json.dumps(json.loads(text), allow_nan=False, ensure_ascii=False, indent=2).encode()
    elif fmt in FORMATS:
        return text.encode()
    else:
        raise ValueError()
    return buf.getvalue()


def persist(conn, run, identifier, title, text):
    ext = title.rpartition(".")[2].lower() if "." in title else "txt"
    fmt = ext if ext in FORMATS else "txt"
    try:
        data = render(fmt, text)
        if not data or len(data) > 4_000_000:
            raise ValueError()
    except Exception as exc:
        raise ToolError("File validation failed for " + fmt) from exc
    version = conn.scalar(
        select(func.count())
        .select_from(artifacts)
        .where(artifacts.c.owner == run.owner, artifacts.c.run_id == run.id, artifacts.c.title == title)
    )
    meta = dict(id=identifier, format=fmt, version=version, sha256=hashlib.sha256(data).hexdigest())
    conn.execute(files.insert().values(**meta, owner=run.owner, payload=data))
    return dict(**meta, size=len(data), title=title)
