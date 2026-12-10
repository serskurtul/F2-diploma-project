"""Assemble thesis Markdown files into one .docx.

Usage:
    python tools/md2docx.py OUTPUT.docx docs/1_analysis.md [docs/2_design.md ...] [--img-dir docs/img]

Supported Markdown: headings, paragraphs, **bold**, *italic*, `code`, links,
bullet and numbered lists, pipe tables, fenced code blocks, images.
A ```mermaid block is replaced by `<img-dir>/<file-stem>-<n>.png` when that
file exists (n counts mermaid blocks in the file from 1); otherwise the
diagram source is kept as a code block.
"""

import re
import sys
from pathlib import Path

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml.ns import qn
from docx.shared import Cm, Pt

INLINE = re.compile(r"(\*\*[^*]+\*\*|\*[^*\s][^*]*\*|`[^`]+`|\[[^\]]+\]\([^)]+\)|<https?://[^>]+>)")


def add_inline(paragraph, text):
    for part in INLINE.split(text):
        if not part:
            continue
        if part.startswith("**"):
            paragraph.add_run(part[2:-2]).bold = True
        elif part.startswith("`"):
            run = paragraph.add_run(part[1:-1])
            run.font.name = "Courier New"
        elif part.startswith("*"):
            paragraph.add_run(part[1:-1]).italic = True
        elif part.startswith("["):
            label = part[1 : part.index("]")]
            paragraph.add_run(label)
        elif part.startswith("<http"):
            paragraph.add_run(part[1:-1])
        else:
            paragraph.add_run(part)


def setup(document):
    style = document.styles["Normal"]
    style.font.name = "Times New Roman"
    style.element.rPr.rFonts.set(qn("w:eastAsia"), "Times New Roman")
    style.font.size = Pt(14)
    style.paragraph_format.line_spacing = 1.5
    style.paragraph_format.space_after = Pt(0)
    for level in range(1, 5):
        h = document.styles[f"Heading {level}"]
        h.font.name = "Times New Roman"
        h.font.size = Pt(16 if level == 1 else 14)
        h.font.bold = True
        h.font.color.rgb = None
    section = document.sections[0]
    section.left_margin = Cm(3)
    section.right_margin = Cm(1.5)
    section.top_margin = Cm(2)
    section.bottom_margin = Cm(2)


def add_table(document, rows):
    cells = [[c.strip() for c in r.strip().strip("|").split("|")] for r in rows]
    header, body = cells[0], cells[2:]
    table = document.add_table(rows=1 + len(body), cols=len(header))
    table.style = "Table Grid"
    for i, row in enumerate([header] + body):
        for j, text in enumerate(row[: len(header)]):
            cell = table.cell(i, j)
            cell.text = ""
            p = cell.paragraphs[0]
            p.paragraph_format.line_spacing = 1.0
            add_inline(p, text)
            for run in p.runs:
                run.font.size = Pt(11)
                if i == 0:
                    run.bold = True
    document.add_paragraph()


def add_code(document, lines):
    for line in lines or [""]:
        p = document.add_paragraph()
        p.paragraph_format.line_spacing = 1.0
        run = p.add_run(line)
        run.font.name = "Courier New"
        run.font.size = Pt(9)


def convert(document, path, img_dir):
    lines = Path(path).read_text(encoding="utf-8").splitlines()
    stem = Path(path).stem
    mermaid_n = 0
    i = 0
    while i < len(lines):
        line = lines[i]
        if line.startswith("```"):
            lang = line[3:].strip()
            block = []
            i += 1
            while i < len(lines) and not lines[i].startswith("```"):
                block.append(lines[i])
                i += 1
            i += 1
            if lang == "mermaid":
                mermaid_n += 1
                img = Path(img_dir) / f"{stem}-{mermaid_n}.png" if img_dir else None
                if img and img.exists():
                    document.add_picture(str(img), width=Cm(16))
                    document.paragraphs[-1].alignment = WD_ALIGN_PARAGRAPH.CENTER
                    continue
            add_code(document, block)
            continue
        if line.startswith("|"):
            rows = []
            while i < len(lines) and lines[i].startswith("|"):
                rows.append(lines[i])
                i += 1
            add_table(document, rows)
            continue
        m = re.match(r"^(#{1,4})\s+(.*)", line)
        if m:
            document.add_heading(m.group(2), level=len(m.group(1)))
        elif re.match(r"^\s*[-*]\s+", line):
            p = document.add_paragraph(style="List Bullet")
            add_inline(p, re.sub(r"^\s*[-*]\s+", "", line))
        elif re.match(r"^\s*\d+\.\s+", line):
            p = document.add_paragraph(style="List Number")
            add_inline(p, re.sub(r"^\s*\d+\.\s+", "", line))
        elif m := re.match(r"^!\[[^\]]*\]\(([^)]+)\)", line):
            img = Path(path).parent / m.group(1)
            if img.exists():
                document.add_picture(str(img), width=Cm(16))
                document.paragraphs[-1].alignment = WD_ALIGN_PARAGRAPH.CENTER
        elif line.startswith(">"):
            p = document.add_paragraph()
            add_inline(p, line.lstrip("> "))
        elif line.strip():
            p = document.add_paragraph()
            p.paragraph_format.first_line_indent = Cm(1.25)
            p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
            add_inline(p, line)
        i += 1


def main(argv):
    args = list(argv)
    img_dir = None
    if "--img-dir" in args:
        k = args.index("--img-dir")
        img_dir = args[k + 1]
        del args[k : k + 2]
    out, inputs = args[0], args[1:]
    document = Document()
    setup(document)
    for n, path in enumerate(inputs):
        if n:
            document.add_page_break()
        convert(document, path, img_dir)
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    document.save(out)
    print(f"wrote {out}")


if __name__ == "__main__":
    main(sys.argv[1:])
