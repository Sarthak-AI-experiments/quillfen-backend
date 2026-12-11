"""DOCX renderer for the NSS layout — mirrors the HTML/PDF template programmatically.

Strategy: build the document with python-docx so the output opens in Word and
keeps the same brand band, two-column layout, square bullets, and Technical
Skills table without any external converter.

Fonts/colors are taken from the source NSS template:
  body            = Calibri 11pt black
  big heading     = Calibri Light 18pt bold navy #214782
  mid heading     = Calibri 12pt bold black
  sub-label       = Calibri 10pt gray #A5A5A5
  brand band      = navy #1f2954 fill, white 24pt bold name + 11pt subtitle
  sidebar fill    = light blue #eaeef7
  table label     = light blue #eaeef7 fill, navy bold text
"""
from __future__ import annotations

import io
from pathlib import Path
from typing import Any, Iterable, Optional

from docx import Document
from docx.enum.table import WD_ALIGN_VERTICAL, WD_ROW_HEIGHT_RULE
from docx.enum.text import WD_PARAGRAPH_ALIGNMENT, WD_TAB_ALIGNMENT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Pt, RGBColor, Cm, Inches, Mm, Emu


# ─── Palette / fonts ───────────────────────────────────────────────────────
NAVY        = RGBColor(0x1F, 0x29, 0x54)   # band + headings
NAVY_DEEP   = RGBColor(0x21, 0x47, 0x82)   # alt heading color from source
ORANGE      = RGBColor(0xD9, 0x77, 0x06)   # sidebar labels (Total Experience, etc.)
LIGHT_BLUE  = "EAEEF7"                      # sidebar + table label fill (hex without #)
GRAY_SUB    = RGBColor(0xA5, 0xA5, 0xA5)
BORDER      = "CBD0D9"
WHITE       = RGBColor(0xFF, 0xFF, 0xFF)
BLACK       = RGBColor(0x1F, 0x29, 0x37)   # near-black, matches CSS

FONT_BODY   = "Calibri"
FONT_HEAD   = "Calibri Light"

# House plain layout — navy accent, near-black body, gray meta.
BON_NAVY    = RGBColor(0x1F, 0x38, 0x64)
BON_BODY    = RGBColor(0x22, 0x22, 0x22)
BON_MUTED   = RGBColor(0x55, 0x55, 0x55)

ASSET_DIR = Path(__file__).resolve().parent.parent / "templates" / "resume" / "assets"


# ─── Low-level XML helpers ────────────────────────────────────────────────
def _shade_cell(cell, hex_no_hash: str) -> None:
    """Set background shading on a table cell."""
    tcPr = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), hex_no_hash)
    tcPr.append(shd)


def _set_cell_borders(cell, color: str = BORDER, sz: int = 4) -> None:
    """Add hairline borders on all 4 sides of a cell."""
    tcPr = cell._tc.get_or_add_tcPr()
    tcBorders = OxmlElement("w:tcBorders")
    for side in ("top", "left", "bottom", "right"):
        b = OxmlElement(f"w:{side}")
        b.set(qn("w:val"), "single")
        b.set(qn("w:sz"), str(sz))
        b.set(qn("w:color"), color)
        tcBorders.append(b)
    tcPr.append(tcBorders)


def _no_borders(cell) -> None:
    tcPr = cell._tc.get_or_add_tcPr()
    tcBorders = OxmlElement("w:tcBorders")
    for side in ("top", "left", "bottom", "right"):
        b = OxmlElement(f"w:{side}")
        b.set(qn("w:val"), "nil")
        tcBorders.append(b)
    tcPr.append(tcBorders)


def _set_cell_margins(cell, top=80, left=120, bottom=80, right=120) -> None:
    """Margins in twentieths of a point. 120 ≈ 6pt ≈ 2.1mm."""
    tcPr = cell._tc.get_or_add_tcPr()
    tcMar = OxmlElement("w:tcMar")
    for side, val in (("top", top), ("left", left), ("bottom", bottom), ("right", right)):
        node = OxmlElement(f"w:{side}")
        node.set(qn("w:w"), str(val))
        node.set(qn("w:type"), "dxa")
        tcMar.append(node)
    tcPr.append(tcMar)


def _set_cell_side_border(cell, side: str, *, val: str = "dotted",
                          color: str = "B9D6E5", sz: int = 4) -> None:
    """Set ONE side of a cell's border (top/left/bottom/right). `val` is the
    Word border style: 'dotted', 'single', 'dashed', 'nil'."""
    tcPr = cell._tc.get_or_add_tcPr()
    tcBorders = tcPr.find(qn("w:tcBorders"))
    if tcBorders is None:
        tcBorders = OxmlElement("w:tcBorders")
        tcPr.append(tcBorders)
    # Remove existing entry for this side, if any.
    existing = tcBorders.find(qn(f"w:{side}"))
    if existing is not None:
        tcBorders.remove(existing)
    b = OxmlElement(f"w:{side}")
    b.set(qn("w:val"), val)
    b.set(qn("w:sz"), str(sz))
    b.set(qn("w:color"), color)
    tcBorders.append(b)


def _underline_paragraph_bottom(p, *, color: str = "B0B0B0", sz: int = 8) -> None:
    """Add a thin gray bottom border to a paragraph (used for 'Summary' /
    'Tech Stack' sub-headings)."""
    pPr = p._p.get_or_add_pPr()
    pBdr = pPr.find(qn("w:pBdr"))
    if pBdr is None:
        pBdr = OxmlElement("w:pBdr")
        pPr.append(pBdr)
    bottom = pBdr.find(qn("w:bottom"))
    if bottom is None:
        bottom = OxmlElement("w:bottom")
        pBdr.append(bottom)
    bottom.set(qn("w:val"), "single")
    bottom.set(qn("w:sz"), str(sz))
    bottom.set(qn("w:space"), "1")
    bottom.set(qn("w:color"), color)


def _add_inline_picture(p, img_path: Path, height_cm: float = 0.32):
    """Insert a small inline picture into paragraph p (used for ring-bullet)."""
    if not img_path.exists():
        return None
    from docx.shared import Cm as _Cm
    run = p.add_run()
    run.add_picture(str(img_path), height=_Cm(height_cm))
    return run


def _set_table_width_full(table) -> None:
    """Make a table span the full content area (page width minus margins)."""
    tbl = table._tbl
    tblPr = tbl.find(qn("w:tblPr"))
    if tblPr is None:
        tblPr = OxmlElement("w:tblPr")
        tbl.insert(0, tblPr)
    tblW = tblPr.find(qn("w:tblW"))
    if tblW is None:
        tblW = OxmlElement("w:tblW")
        tblPr.append(tblW)
    tblW.set(qn("w:w"), "5000")
    tblW.set(qn("w:type"), "pct")


def _set_table_fixed_cols(table, widths_cm) -> None:
    """Lock a table to fixed column widths that Word will honour exactly.

    python-docx's ``table.columns[i].width`` only writes the grid definition,
    which Word often ignores when the values don't reconcile with the table
    width — the result is an overflowing last column that gets clipped at the
    page margin. This sets ``tblLayout=fixed``, a fixed (dxa) table width equal
    to the sum of the columns, an explicit ``w:gridCol`` for every column, and
    a per-cell ``w:tcW`` on every cell so the layout is unambiguous in both
    Word and LibreOffice. Pass widths in centimetres; their sum must fit inside
    the printable area (A4 minus L/R margins; ~17.4cm with 18mm margins).
    """
    tbl = table._tbl
    tblPr = tbl.find(qn("w:tblPr"))
    if tblPr is None:
        tblPr = OxmlElement("w:tblPr")
        tbl.insert(0, tblPr)

    # Fixed layout: honour explicit column widths instead of auto-fitting.
    layout = tblPr.find(qn("w:tblLayout"))
    if layout is None:
        layout = OxmlElement("w:tblLayout")
        tblPr.append(layout)
    layout.set(qn("w:type"), "fixed")

    # dxa = twentieths of a point; 1 cm = 567 dxa.
    widths_dxa = [int(round(w * 567)) for w in widths_cm]
    total_dxa = sum(widths_dxa)

    tblW = tblPr.find(qn("w:tblW"))
    if tblW is None:
        tblW = OxmlElement("w:tblW")
        tblPr.append(tblW)
    tblW.set(qn("w:w"), str(total_dxa))
    tblW.set(qn("w:type"), "dxa")

    # Rewrite the grid so every gridCol matches the requested width.
    grid = tbl.find(qn("w:tblGrid"))
    if grid is None:
        grid = OxmlElement("w:tblGrid")
        tbl.insert(list(tbl).index(tblPr) + 1, grid)
    for col in list(grid.findall(qn("w:gridCol"))):
        grid.remove(col)
    for w in widths_dxa:
        gc = OxmlElement("w:gridCol")
        gc.set(qn("w:w"), str(w))
        grid.append(gc)

    # Per-cell width on every cell so merged/spanning cells stay in bounds.
    for row in table.rows:
        for idx, cell in enumerate(row.cells):
            if idx >= len(widths_dxa):
                break
            tcPr = cell._tc.get_or_add_tcPr()
            tcW = tcPr.find(qn("w:tcW"))
            if tcW is None:
                tcW = OxmlElement("w:tcW")
                tcPr.append(tcW)
            tcW.set(qn("w:w"), str(widths_dxa[idx]))
            tcW.set(qn("w:type"), "dxa")
    # Mirror onto python-docx's own column objects for consistency.
    try:
        for i, w in enumerate(widths_cm):
            table.columns[i].width = Cm(w)
    except (IndexError, ValueError):
        pass


def _section_no_margins(section, *, top_mm=12, bottom_mm=12, left_mm=10, right_mm=10) -> None:
    section.top_margin = Mm(top_mm)
    section.bottom_margin = Mm(bottom_mm)
    section.left_margin = Mm(left_mm)
    section.right_margin = Mm(right_mm)


def _add_run(p, text: str, *, font=FONT_BODY, size=11, bold=False, italic=False,
             color: Optional[RGBColor] = None):
    r = p.add_run(text)
    r.font.name = font
    # Word needs the East Asian rFonts hint too for full font lock-in
    rFonts = r._element.rPr.rFonts if r._element.rPr is not None and r._element.rPr.rFonts is not None else None
    if rFonts is None:
        rPr = r._element.get_or_add_rPr()
        rFonts = OxmlElement("w:rFonts")
        rPr.append(rFonts)
    rFonts.set(qn("w:ascii"), font)
    rFonts.set(qn("w:hAnsi"), font)
    rFonts.set(qn("w:cs"), font)
    r.font.size = Pt(size)
    r.bold = bold
    r.italic = italic
    if color is not None:
        r.font.color.rgb = color
    return r


def _set_paragraph_spacing(p, *, before_pt=0, after_pt=0, line=1.15) -> None:
    pf = p.paragraph_format
    pf.space_before = Pt(before_pt)
    pf.space_after = Pt(after_pt)
    pf.line_spacing = line


# ─── Building blocks ───────────────────────────────────────────────────────
def _add_brand_band(parent, name: str, role: str, logo_path: Optional[Path]) -> None:
    """Two-column table with navy fill: name+role on left, logo on right.
    `parent` may be a Document OR a section Header. Header's add_table requires
    an explicit width argument (Documents infer from page settings)."""
    try:
        table = parent.add_table(rows=1, cols=2)  # Document path
    except TypeError:
        # BlockItemContainer (e.g. _Header) signature: add_table(rows, cols, width)
        table = parent.add_table(rows=1, cols=2, width=Cm(18.5))
    _set_table_width_full(table)
    # Column widths roughly 70/30
    table.columns[0].width = Cm(13)
    table.columns[1].width = Cm(5.5)

    left, right = table.rows[0].cells
    for c in (left, right):
        _no_borders(c)
        _shade_cell(c, "1F2954")
        _set_cell_margins(c, top=240, bottom=240, left=240, right=240)
    left.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
    right.vertical_alignment = WD_ALIGN_VERTICAL.CENTER

    # Left: name + role
    left.paragraphs[0].text = ""
    p_name = left.paragraphs[0]
    _set_paragraph_spacing(p_name, before_pt=0, after_pt=0, line=1.0)
    _add_run(p_name, name or "Candidate Name",
             font=FONT_HEAD, size=24, bold=True, color=WHITE)
    if role:
        p_role = left.add_paragraph()
        _set_paragraph_spacing(p_role, before_pt=2, after_pt=0, line=1.0)
        _add_run(p_role, role, font=FONT_BODY, size=11, color=RGBColor(0xCD, 0xD5, 0xE8))

    # Right: logo
    p_logo = right.paragraphs[0]
    p_logo.alignment = WD_PARAGRAPH_ALIGNMENT.RIGHT
    _set_paragraph_spacing(p_logo, before_pt=0, after_pt=0, line=1.0)
    if logo_path and logo_path.exists():
        run = p_logo.add_run()
        try:
            run.add_picture(str(logo_path), height=Cm(1.4))
        except Exception:
            pass


def _add_sidebar_label(cell, text: str, *, blue: bool = False) -> None:
    p = cell.add_paragraph()
    _set_paragraph_spacing(p, before_pt=4, after_pt=2, line=1.15)
    _add_run(p, text, font=FONT_BODY, size=11, bold=True, color=NAVY if blue else ORANGE)


def _add_sidebar_value(cell, text: str, *, bold=False, gray=False) -> None:
    p = cell.add_paragraph()
    _set_paragraph_spacing(p, before_pt=0, after_pt=0, line=1.25)
    _add_run(
        p, text,
        font=FONT_BODY, size=10, bold=bold,
        color=GRAY_SUB if gray else BLACK,
    )


def _add_sidebar_bullet(cell, text: str, *, bold=False) -> None:
    """Square-bullet via inline ■ — keeps fidelity without numbering definitions."""
    p = cell.add_paragraph()
    _set_paragraph_spacing(p, before_pt=0, after_pt=0, line=1.25)
    _add_run(p, "■  ", font=FONT_BODY, size=8, color=BLACK)
    _add_run(p, text, font=FONT_BODY, size=10, bold=bold, color=BLACK)


def _add_section_heading(cell_or_doc, text: str, *, size=18) -> None:
    p = cell_or_doc.add_paragraph()
    _set_paragraph_spacing(p, before_pt=0, after_pt=4, line=1.05)
    _add_run(p, text, font=FONT_HEAD, size=size, bold=True, color=NAVY_DEEP)


def _add_body_paragraph(cell_or_doc, text: str, *, size=10, italic=False) -> None:
    p = cell_or_doc.add_paragraph()
    _set_paragraph_spacing(p, before_pt=0, after_pt=4, line=1.35)
    _add_run(p, text, font=FONT_BODY, size=size, italic=italic, color=BLACK)


def _add_bullet(cell_or_doc, text: str) -> None:
    p = cell_or_doc.add_paragraph()
    _set_paragraph_spacing(p, before_pt=0, after_pt=2, line=1.3)
    _add_run(p, "■  ", font=FONT_BODY, size=8, color=BLACK)
    _add_run(p, text, font=FONT_BODY, size=10, color=BLACK)


def _add_skills_table(parent_cell, rows: list[dict]) -> None:
    """Two-column technical-skills table inside a parent cell (right column)."""
    if not rows:
        return
    tbl = parent_cell.add_table(rows=len(rows), cols=2)
    tbl.autofit = False
    tbl.columns[0].width = Cm(4.6)
    tbl.columns[1].width = Cm(8.4)
    for i, row in enumerate(rows):
        lbl_cell, val_cell = tbl.rows[i].cells
        _shade_cell(lbl_cell, LIGHT_BLUE)
        _set_cell_borders(lbl_cell)
        _set_cell_borders(val_cell)
        _set_cell_margins(lbl_cell, top=40, bottom=40, left=140, right=80)
        _set_cell_margins(val_cell, top=40, bottom=40, left=140, right=80)
        # Label
        lbl_p = lbl_cell.paragraphs[0]
        lbl_p.text = ""
        _set_paragraph_spacing(lbl_p, line=1.2)
        _add_run(lbl_p, row.get("label", ""), font=FONT_BODY, size=9, bold=True, color=NAVY)
        # Value
        val_p = val_cell.paragraphs[0]
        val_p.text = ""
        _set_paragraph_spacing(val_p, line=1.2)
        _add_run(val_p, row.get("value", ""), font=FONT_BODY, size=9, color=BLACK)


def _add_project_block(doc: Document, j: dict) -> None:
    """One project: 2x2 mini-table (Project Details / Name / Employer / Role) +
    Responsibilities heading + bullets."""
    tbl = doc.add_table(rows=2, cols=2)
    _set_table_width_full(tbl)
    tbl.autofit = False
    tbl.columns[0].width = Cm(4.6)
    tbl.columns[1].width = Cm(13)

    # Row 0
    c00, c01 = tbl.rows[0].cells
    _shade_cell(c00, LIGHT_BLUE)
    _set_cell_borders(c00); _set_cell_borders(c01)
    _set_cell_margins(c00, top=60, bottom=60, left=140, right=80)
    _set_cell_margins(c01, top=60, bottom=60, left=140, right=80)
    p = c00.paragraphs[0]; p.text = ""
    _set_paragraph_spacing(p, line=1.2)
    _add_run(p, "Project Details", font=FONT_BODY, size=10, bold=True, color=NAVY)

    p = c01.paragraphs[0]; p.text = ""
    _set_paragraph_spacing(p, line=1.2)
    _add_run(p, "Project Name: ", font=FONT_BODY, size=10, bold=True, color=BLACK)
    _add_run(p, j.get("company") or "", font=FONT_BODY, size=10, bold=True, color=BLACK)
    if j.get("start") or j.get("end"):
        end = j.get("end") or "Present"
        _add_run(p, f"  <{j.get('start') or ''} – {end}>",
                 font=FONT_BODY, size=10, italic=True, color=RGBColor(0x4B, 0x55, 0x63))

    # Row 1
    c10, c11 = tbl.rows[1].cells
    _shade_cell(c10, LIGHT_BLUE)
    _set_cell_borders(c10); _set_cell_borders(c11)
    _set_cell_margins(c10, top=60, bottom=60, left=140, right=80)
    _set_cell_margins(c11, top=60, bottom=60, left=140, right=80)
    p = c10.paragraphs[0]; p.text = ""
    _set_paragraph_spacing(p, line=1.2)
    _add_run(p, "Employer Name: ", font=FONT_BODY, size=10, bold=True, color=NAVY)
    _add_run(p, j.get("location") or "NSS", font=FONT_BODY, size=10, color=BLACK)

    p = c11.paragraphs[0]; p.text = ""
    _set_paragraph_spacing(p, line=1.2)
    _add_run(p, "Role: ", font=FONT_BODY, size=10, bold=True, color=BLACK)
    _add_run(p, j.get("title") or "", font=FONT_BODY, size=10, color=BLACK)

    # Responsibilities + bullets
    p = doc.add_paragraph()
    _set_paragraph_spacing(p, before_pt=4, after_pt=2, line=1.15)
    _add_run(p, "Responsibilities", font=FONT_BODY, size=12, bold=True, color=BLACK)
    for b in (j.get("bullets") or []):
        _add_bullet(doc, b)


# ─── Public entry point ───────────────────────────────────────────────────
def render_docx(template_code: str, resume: dict) -> bytes:
    """Public dispatcher — picks the right renderer per template_code."""
    from app.services.resume_renderer import _normalize_experience
    resume = _normalize_experience(resume)
    if template_code == "nss_qa":
        return _render_nss(resume)
    if template_code == "house":
        return _render_house(resume)
    if template_code == "appinventiv":
        return _render_appinventiv(resume)
    if template_code == "zs":
        return _render_zs(resume)
    raise ValueError(f"Unsupported template_code for docx renderer: {template_code!r}")


def _render_nss(resume: dict) -> bytes:
    doc = Document()
    section = doc.sections[0]
    # Top margin must be tall enough to host the running brand band header.
    _section_no_margins(section, top_mm=32)
    # Header offset from page top (where the band sits inside the header area).
    section.header_distance = Mm(8)

    # Set defaults at the document level so any fallback runs use Calibri 11
    style = doc.styles["Normal"]
    style.font.name = FONT_BODY
    style.font.size = Pt(11)
    rPr = style.element.get_or_add_rPr()
    rFonts = rPr.find(qn("w:rFonts"))
    if rFonts is None:
        rFonts = OxmlElement("w:rFonts")
        rPr.append(rFonts)
    for attr in ("ascii", "hAnsi", "cs"):
        rFonts.set(qn(f"w:{attr}"), FONT_BODY)

    # 1) Brand band — placed in the section HEADER so Word repeats it on every page
    logo = ASSET_DIR / "nss_logo.png"
    header = section.header
    # Section headers come with a default empty paragraph; remove it so the table
    # sits at the very top of the header area.
    if header.paragraphs and not header.paragraphs[0].runs:
        p = header.paragraphs[0]._element
        p.getparent().remove(p)
    _add_brand_band(header, resume.get("name") or "", resume.get("title") or "", logo)

    # 2) Two-column body
    body = doc.add_table(rows=1, cols=2)
    _set_table_width_full(body)
    body.autofit = False
    body.columns[0].width = Cm(5.6)
    body.columns[1].width = Cm(13)
    left, right = body.rows[0].cells
    for c in (left, right):
        _no_borders(c)
    _shade_cell(left, LIGHT_BLUE)
    _set_cell_margins(left, top=160, bottom=160, left=200, right=160)
    _set_cell_margins(right, top=160, bottom=160, left=240, right=80)
    left.vertical_alignment = WD_ALIGN_VERTICAL.TOP
    right.vertical_alignment = WD_ALIGN_VERTICAL.TOP

    # Sidebar (left)
    if left.paragraphs and not left.paragraphs[0].runs:
        # remove the default empty paragraph that python-docx puts in a fresh cell
        p = left.paragraphs[0]._element
        p.getparent().remove(p)

    if resume.get("years_experience"):
        _add_sidebar_label(left, "Total Experience")
        _add_sidebar_value(left, resume["years_experience"])

    education = resume.get("education") or []
    if education:
        _add_sidebar_label(left, "Education")
        for ed in education:
            if ed.get("level"):
                _add_sidebar_value(left, ed["level"], gray=True)
            _add_sidebar_value(left, ed.get("degree") or "", bold=True)
            if ed.get("institution"):
                _add_sidebar_value(left, ed["institution"])
            if ed.get("year"):
                _add_sidebar_value(left, f"({ed['year']})")

    achievements = resume.get("key_achievements") or []
    if achievements:
        _add_sidebar_label(left, "Key Achievements")
        for r in achievements[:5]:
            if ":" in r:
                head, tail = r.split(":", 1)
                _add_sidebar_value(left, head + ":", bold=True)
                _add_sidebar_value(left, tail.strip())
            else:
                _add_sidebar_value(left, r)

    skills = resume.get("skills") or []
    title = resume.get("title")
    if title or skills:
        _add_sidebar_label(left, "Technical and functional expertise", blue=True)
        if title:
            _add_sidebar_bullet(left, title, bold=True)
        for s in skills[:10]:
            _add_sidebar_bullet(left, s)

    # Right column
    if right.paragraphs and not right.paragraphs[0].runs:
        p = right.paragraphs[0]._element
        p.getparent().remove(p)

    if resume.get("summary"):
        _add_section_heading(right, "Profile")
        _add_body_paragraph(right, resume["summary"])

    if resume.get("experience"):
        _add_section_heading(right, "Professional expertise")
        all_bullets: list[str] = []
        for j in resume["experience"]:
            for b in (j.get("bullets") or [])[:3]:
                all_bullets.append(b)
        for b in all_bullets[:8]:
            _add_bullet(right, b)

    skills_grouped = resume.get("skills_grouped") or []
    if skills_grouped:
        _add_section_heading(right, "Technical Skills")
        _add_skills_table(right, skills_grouped)
    elif skills:
        _add_section_heading(right, "Technical Skills")
        _add_skills_table(right, [{"label": "Skills", "value": ", ".join(skills)}])

    # Projects flow naturally; Word breaks pages as needed. Brand band repeats
    # via the section header.
    if resume.get("experience"):
        spacer = doc.add_paragraph()
        _set_paragraph_spacing(spacer, before_pt=4, after_pt=4)
        for j in resume["experience"]:
            _add_project_block(doc, j)

    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()


# ─── House (plain) layout ────────────────────────────────────────────────
def _render_house(resume: dict) -> bytes:
    """Plain House layout — mirrors house.html.

    Centred name over "title | skills | years"; caps section headings with a
    navy hairline rule; Technical Skills as bold-label lines (no table);
    projects with the duration right-tabbed onto the heading line, then
    Description / Tech Stack / bullets; Education as a single line."""
    doc = Document()
    section = doc.sections[0]
    _section_no_margins(section, top_mm=14, bottom_mm=13, left_mm=15, right_mm=15)

    # Default style → Calibri 10.5pt
    style = doc.styles["Normal"]
    style.font.name = FONT_BODY
    style.font.size = Pt(10.5)
    rPr = style.element.get_or_add_rPr()
    rFonts = rPr.find(qn("w:rFonts"))
    if rFonts is None:
        rFonts = OxmlElement("w:rFonts")
        rPr.append(rFonts)
    for attr in ("ascii", "hAnsi", "cs"):
        rFonts.set(qn(f"w:{attr}"), FONT_BODY)

    # ── Header (centred, no graphics) ────────────────────────────────────
    p = doc.add_paragraph()
    p.alignment = WD_PARAGRAPH_ALIGNMENT.CENTER
    _set_paragraph_spacing(p, before_pt=0, after_pt=0, line=1.15)
    _add_run(p, resume.get("name") or "Candidate Name",
             font=FONT_BODY, size=17, bold=True, color=BON_NAVY)

    # "title | skills | years" — the skills strip falls back to the first
    # skills group when the model didn't supply an explicit headline.
    skills_grouped = resume.get("skills_grouped") or []
    strip = resume.get("headline_skills")
    if not strip and skills_grouped:
        strip = skills_grouped[0].get("value")
    sub_parts = [x for x in (resume.get("title"), strip, resume.get("years_experience")) if x]
    if sub_parts:
        p = doc.add_paragraph()
        p.alignment = WD_PARAGRAPH_ALIGNMENT.CENTER
        _set_paragraph_spacing(p, before_pt=0, after_pt=4, line=1.35)
        _add_run(p, " | ".join(sub_parts), font=FONT_BODY, size=10.5, color=BON_MUTED)

    # ── Professional Summary ─────────────────────────────────────────────
    # House format: bullets ONLY (no intro paragraph). If only a `summary`
    # paragraph came back from the model, split it into sentence-bullets so
    # the section still renders in the right style.
    bullets = resume.get("summary_bullets") or []
    if not bullets and resume.get("summary"):
        bullets = [s.strip() + ("" if s.strip().endswith(".") else ".")
                   for s in resume["summary"].split(". ") if s.strip()]
    if bullets:
        _house_section(doc, "Professional Summary")
        for b in bullets:
            _house_bullet(doc, b)

    # ── Technical Skills — bold label + value, no table ──────────────────
    if skills_grouped:
        _house_section(doc, "Technical Skills")
        for row in skills_grouped:
            p = doc.add_paragraph()
            _set_paragraph_spacing(p, before_pt=0, after_pt=2, line=1.45)
            _add_run(p, f"{row.get('label', '')}: ",
                     font=FONT_BODY, size=10.5, bold=True, color=BON_NAVY)
            _add_run(p, row.get("value", ""), font=FONT_BODY, size=10.5, color=BON_BODY)

    # ── Projects ─────────────────────────────────────────────────────────
    experience = resume.get("experience") or []
    if experience:
        _house_section(doc, "Projects")
        for i, j in enumerate(experience, start=1):
            # "Project N: <name>" with the duration right-tabbed to the margin.
            p = doc.add_paragraph()
            _set_paragraph_spacing(p, before_pt=6, after_pt=2, line=1.2)
            _add_right_tab(p, section)
            _add_run(p, f"Project {i}: {j.get('company') or ''}",
                     font=FONT_BODY, size=11, bold=True, color=BON_NAVY)
            if j.get("start") or j.get("end"):
                dur_end = j.get("end") or "Present"
                _add_run(p, f"\t{j.get('start') or ''} – {dur_end}",
                         font=FONT_BODY, size=10, color=BON_MUTED)

            # Description — label and text on one line.
            desc = j.get("summary") or j.get("description")
            if desc:
                p = doc.add_paragraph()
                _set_paragraph_spacing(p, before_pt=0, after_pt=2, line=1.45)
                _add_run(p, "Description: ", font=FONT_BODY, size=10, bold=True, color=BON_MUTED)
                _add_run(p, desc, font=FONT_BODY, size=10, color=BON_BODY)

            # Tech Stack sits above the bullets in this layout.
            if j.get("tech"):
                p = doc.add_paragraph()
                _set_paragraph_spacing(p, before_pt=0, after_pt=2, line=1.45)
                _add_run(p, "Tech Stack: ", font=FONT_BODY, size=10, bold=True, color=BON_MUTED)
                _add_run(p, ", ".join(j["tech"]), font=FONT_BODY, size=10, color=BON_MUTED)

            for b in (j.get("bullets") or []):
                _house_bullet(doc, b)

    # ── Education — one line per entry ───────────────────────────────────
    education = resume.get("education") or []
    if education:
        _house_section(doc, "Education")
        for ed in education:
            line = ed.get("degree") or ""
            if ed.get("institution"):
                line = f"{line}, {ed['institution']}" if line else ed["institution"]
            if not line:
                continue
            p = doc.add_paragraph()
            _set_paragraph_spacing(p, before_pt=0, after_pt=2, line=1.45)
            _add_run(p, line, font=FONT_BODY, size=10.5, color=BON_BODY)
            if ed.get("year"):
                _add_run(p, f" ({ed['year']})", font=FONT_BODY, size=10.5, color=BON_MUTED)

    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()


def _add_right_tab(p, section) -> None:
    """Right-aligned tab stop at the right margin, so a project's duration
    lands flush right on the heading line (matches the source docx)."""
    usable = section.page_width - section.left_margin - section.right_margin
    p.paragraph_format.tab_stops.add_tab_stop(usable, WD_TAB_ALIGNMENT.RIGHT)


def _house_section(doc: Document, title: str) -> None:
    """Caps navy heading with a hairline rule underneath."""
    p = doc.add_paragraph()
    _set_paragraph_spacing(p, before_pt=10, after_pt=3, line=1.15)
    _add_run(p, title.upper(), font=FONT_BODY, size=11, bold=True, color=BON_NAVY)
    _p_bottom_border(p, color="1F3864", sz=4)
    p.paragraph_format.keep_with_next = True


def _p_bottom_border(p, *, color: str = "1F3864", sz: int = 4) -> None:
    pPr = p._p.get_or_add_pPr()
    pBdr = OxmlElement("w:pBdr")
    bottom = OxmlElement("w:bottom")
    bottom.set(qn("w:val"), "single")
    bottom.set(qn("w:sz"), str(sz))
    bottom.set(qn("w:space"), "2")
    bottom.set(qn("w:color"), color)
    pBdr.append(bottom)
    pPr.append(pBdr)


def _house_bullet(doc: Document, text: str) -> None:
    p = doc.add_paragraph()
    _set_paragraph_spacing(p, before_pt=0, after_pt=1, line=1.45)
    p.paragraph_format.left_indent = Cm(0.5)
    _add_run(p, "• ", font=FONT_BODY, size=10, color=BON_NAVY)
    _add_run(p, text, font=FONT_BODY, size=10, color=BON_BODY)


# ─── Appinventiv (16:9 landscape, multi-page) ────────────────────────────
APPI_BLUE       = RGBColor(0x00, 0x92, 0xFF)   # accent
APPI_BLUE_BG    = "DFF1FF"                       # section header background
APPI_BLUE_RING  = "B9D6E5"                       # dotted dividers (not used in docx)
APPI_TEXT       = RGBColor(0x2A, 0x2A, 0x2A)     # primary text
APPI_BODY       = RGBColor(0x3A, 0x3A, 0x3A)     # body text


def _add_corner_image(parent_paragraph, img_path: Path, width_cm: float,
                      *, anchor: str) -> None:
    """Insert a floating image anchored to a page corner. `anchor` ∈
    ('top-left','bottom-right'). Uses the section's page bounds via OOXML
    'page' relativeFrom so the picture sits at an exact offset from the page."""
    if not img_path.exists():
        return
    from docx.shared import Cm as _Cm

    # First add an inline picture (python-docx handles relationship + sizing),
    # then convert it to a floating anchor.
    run = parent_paragraph.add_run()
    inline_shape = run.add_picture(str(img_path), width=_Cm(width_cm))
    inline = run._element.find(qn("w:drawing")).find(qn("wp:inline"),
                                                     namespaces={"wp": "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"})
    if inline is None:
        return

    # Build an <wp:anchor> wrapper around the inline content.
    nsmap = {
        "wp": "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing",
        "a":  "http://schemas.openxmlformats.org/drawingml/2006/main",
        "r":  "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    }
    wp = "{%s}" % nsmap["wp"]

    # Pull pieces we need from the inline node.
    extent = inline.find(f"{wp}extent")
    docPr = inline.find(f"{wp}docPr")
    cNvGraphicFramePr = inline.find(f"{wp}cNvGraphicFramePr")
    graphic = inline.find("{http://schemas.openxmlformats.org/drawingml/2006/main}graphic")

    cx = int(extent.get("cx"))
    cy = int(extent.get("cy"))

    # Page is 405pt × 720pt for appinventiv. Convert to EMU (1pt = 12700 EMU).
    PT = 12700
    page_w_emu = 720 * PT
    page_h_emu = 405 * PT

    if anchor == "top-left":
        pos_x = 0
        pos_y = 0
    else:  # bottom-right
        pos_x = page_w_emu - cx
        pos_y = page_h_emu - cy

    # Replace the inline element with an anchor element.
    anchor_xml = f'''
<wp:anchor xmlns:wp="{nsmap['wp']}"
           distT="0" distB="0" distL="0" distR="0"
           simplePos="0" relativeHeight="1" behindDoc="1" locked="0"
           layoutInCell="1" allowOverlap="1">
  <wp:simplePos x="0" y="0"/>
  <wp:positionH relativeFrom="page"><wp:posOffset>{pos_x}</wp:posOffset></wp:positionH>
  <wp:positionV relativeFrom="page"><wp:posOffset>{pos_y}</wp:posOffset></wp:positionV>
  <wp:extent cx="{cx}" cy="{cy}"/>
  <wp:effectExtent l="0" t="0" r="0" b="0"/>
  <wp:wrapNone/>
</wp:anchor>'''.strip()

    from lxml import etree
    anchor_el = etree.fromstring(anchor_xml)
    # Append the docPr, cNvGraphicFramePr, graphic from the inline back into the anchor.
    if docPr is not None: anchor_el.append(docPr)
    if cNvGraphicFramePr is not None: anchor_el.append(cNvGraphicFramePr)
    if graphic is not None: anchor_el.append(graphic)

    # Swap inline → anchor
    drawing = inline.getparent()
    drawing.remove(inline)
    drawing.append(anchor_el)


def _appi_drop_corners_and_logo(parent, *, with_logo: bool = True) -> None:
    """Insert the bottom-right logo image + the two corner brackets as floating
    images anchored to the page. `parent` must be a Document or a section
    Header (anything with add_paragraph). Returns nothing.

    For headers (recommended), Word repeats them on every page automatically."""
    # Use ONE host paragraph that contains all three floating runs; saves a few
    # paragraphs of vertical space in the header.
    p = parent.add_paragraph()
    _set_paragraph_spacing(p, before_pt=0, after_pt=0, line=1.0)
    pf = p.paragraph_format
    # Remove any indent
    pf.left_indent = Pt(0)

    tl = ASSET_DIR / "appinventiv_corner_tl.png"
    br = ASSET_DIR / "appinventiv_corner_br.png"
    _add_corner_image(p, tl, width_cm=1.7, anchor="top-left")
    _add_corner_image(p, br, width_cm=1.7, anchor="bottom-right")

    if with_logo:
        # The appinventiv PNG already contains both the icon and the wordmark,
        # so we render it ONCE and don't add a separate text wordmark.
        logo = ASSET_DIR / "appinventiv_logo.png"
        if logo.exists():
            run = p.add_run()
            from docx.shared import Cm as _Cm
            # Width chosen to render at ~110px in HTML; scale comparable in docx
            run.add_picture(str(logo), width=_Cm(2.6))
            inline = run._element.find(qn("w:drawing")).find(
                "{http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing}inline"
            )
            if inline is not None:
                wp = "{http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing}"
                extent = inline.find(f"{wp}extent")
                cx = int(extent.get("cx"))
                cy = int(extent.get("cy"))
                PT = 12700
                pos_x = 720 * PT - cx - 70 * PT  # 70pt inset from right edge
                pos_y = 405 * PT - cy - 18 * PT  # 18pt inset from bottom
                docPr = inline.find(f"{wp}docPr")
                cNvGraphicFramePr = inline.find(f"{wp}cNvGraphicFramePr")
                graphic = inline.find("{http://schemas.openxmlformats.org/drawingml/2006/main}graphic")
                from lxml import etree
                anchor_el = etree.fromstring(f'''
<wp:anchor xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
           distT="0" distB="0" distL="0" distR="0"
           simplePos="0" relativeHeight="2" behindDoc="0" locked="0"
           layoutInCell="1" allowOverlap="1">
  <wp:simplePos x="0" y="0"/>
  <wp:positionH relativeFrom="page"><wp:posOffset>{pos_x}</wp:posOffset></wp:positionH>
  <wp:positionV relativeFrom="page"><wp:posOffset>{pos_y}</wp:posOffset></wp:positionV>
  <wp:extent cx="{cx}" cy="{cy}"/>
  <wp:effectExtent l="0" t="0" r="0" b="0"/>
  <wp:wrapNone/>
</wp:anchor>'''.strip())
                if docPr is not None: anchor_el.append(docPr)
                if cNvGraphicFramePr is not None: anchor_el.append(cNvGraphicFramePr)
                if graphic is not None: anchor_el.append(graphic)
                drawing = inline.getparent()
                drawing.remove(inline)
                drawing.append(anchor_el)


def _appi_section_header(doc, title: str) -> None:
    """Pale-blue section header bar with blue bold text."""
    tbl = doc.add_table(rows=1, cols=1)
    tbl.autofit = False
    tbl.columns[0].width = Cm(13)
    cell = tbl.rows[0].cells[0]
    _no_borders(cell)
    _shade_cell(cell, APPI_BLUE_BG)
    _set_cell_margins(cell, top=80, bottom=80, left=160, right=160)
    p = cell.paragraphs[0]; p.text = ""
    _set_paragraph_spacing(p, before_pt=0, after_pt=0, line=1.0)
    _add_run(p, title, font=FONT_BODY, size=16, bold=True, color=APPI_BLUE)


def _appi_bullet(doc, text: str) -> None:
    p = doc.add_paragraph()
    _set_paragraph_spacing(p, before_pt=0, after_pt=2, line=1.35)
    _add_run(p, "• ", font=FONT_BODY, size=11, color=APPI_BODY)
    _add_run(p, text, font=FONT_BODY, size=11, color=APPI_BODY)


_RING_BULLET = ASSET_DIR / "appinventiv_ring_bullet.png"


def _appi_dot_item(p, text: str, *, label_bold: bool = False, label: str = "") -> None:
    """Open-ring blue bullet (real image) followed by text. If `label` is
    provided it's rendered bold blue before the text (e.g. for Skills rows
    'Programming: Python, ...')."""
    _add_inline_picture(p, _RING_BULLET, height_cm=0.32)
    _add_run(p, "  ", font=FONT_BODY, size=11)
    if label:
        _add_run(p, f"{label}: ", font=FONT_BODY, size=11, bold=True, color=APPI_BLUE)
    _add_run(p, text, font=FONT_BODY, size=11, color=APPI_BODY)


def _render_appinventiv(resume: dict) -> bytes:
    from docx.enum.section import WD_ORIENTATION

    doc = Document()
    section = doc.sections[0]
    # Match HTML PDF page (720pt × 405pt landscape).
    section.orientation = WD_ORIENTATION.LANDSCAPE
    section.page_width = Pt(720)
    section.page_height = Pt(405)
    section.top_margin = Mm(20)
    section.bottom_margin = Mm(18)
    section.left_margin = Mm(18)
    section.right_margin = Mm(18)
    section.header_distance = Mm(0)
    section.footer_distance = Mm(0)
    # Different headers/footers per page break aren't needed — section-level
    # header repeats automatically.

    # Default style → Calibri 11
    style = doc.styles["Normal"]
    style.font.name = FONT_BODY
    style.font.size = Pt(11)
    rPr = style.element.get_or_add_rPr()
    rFonts = rPr.find(qn("w:rFonts"))
    if rFonts is None:
        rFonts = OxmlElement("w:rFonts"); rPr.append(rFonts)
    for attr in ("ascii","hAnsi","cs"):
        rFonts.set(qn(f"w:{attr}"), FONT_BODY)

    # Drop corner brackets + logo into the header so Word repeats them on
    # every page. Empty header paragraph is removed first.
    header = section.header
    if header.paragraphs and not header.paragraphs[0].runs:
        p = header.paragraphs[0]._element
        p.getparent().remove(p)
    _appi_drop_corners_and_logo(header, with_logo=True)

    # ── Page 1: Header + Professional Summary ────────────────────────────
    name_p = doc.add_paragraph()
    _set_paragraph_spacing(name_p, before_pt=0, after_pt=8, line=1.0)
    _add_run(name_p, resume.get("name") or "Candidate",
             font=FONT_BODY, size=28, color=APPI_BLUE)

    # Header row: Position | Experience  (with dotted vertical divider)
    hdr_tbl = doc.add_table(rows=1, cols=2)
    hdr_tbl.autofit = False
    hdr_tbl.columns[0].width = Cm(11)
    hdr_tbl.columns[1].width = Cm(7)
    for c in hdr_tbl.rows[0].cells:
        _no_borders(c)
        _set_cell_margins(c, top=20, bottom=20, left=0, right=200)
    # Dotted divider between the two columns
    _set_cell_side_border(hdr_tbl.rows[0].cells[0], "right",
                          val="dotted", color="B9D6E5", sz=8)
    if resume.get("title"):
        p = hdr_tbl.rows[0].cells[0].paragraphs[0]; p.text = ""
        _set_paragraph_spacing(p, line=1.0)
        _add_run(p, "Position : ", font=FONT_BODY, size=12, color=APPI_BLUE)
        _add_run(p, resume["title"], font=FONT_BODY, size=12, bold=True, color=APPI_TEXT)
    if resume.get("years_experience"):
        p = hdr_tbl.rows[0].cells[1].paragraphs[0]; p.text = ""
        _set_paragraph_spacing(p, line=1.0)
        _add_run(p, "Experience: ", font=FONT_BODY, size=12, color=APPI_BLUE)
        _add_run(p, resume["years_experience"], font=FONT_BODY, size=12, bold=True, color=APPI_TEXT)

    _appi_section_header(doc, "Professional Summary")

    # Two-column body table  (dotted divider between summary and Domain Expertise)
    body_tbl = doc.add_table(rows=1, cols=2)
    body_tbl.autofit = False
    body_tbl.columns[0].width = Cm(17)
    body_tbl.columns[1].width = Cm(8)
    left, right = body_tbl.rows[0].cells
    for c in (left, right):
        _no_borders(c)
        _set_cell_margins(c, top=40, bottom=40, left=0, right=200)
    # Dotted vertical divider before the right column
    _set_cell_side_border(right, "left", val="dotted", color="B9D6E5", sz=8)
    _set_cell_margins(right, top=40, bottom=40, left=240, right=120)
    left.vertical_alignment = WD_ALIGN_VERTICAL.TOP
    right.vertical_alignment = WD_ALIGN_VERTICAL.TOP

    # Left: summary + bullet list
    if left.paragraphs and not left.paragraphs[0].runs:
        p0 = left.paragraphs[0]._element; p0.getparent().remove(p0)
    if resume.get("summary"):
        p = left.add_paragraph()
        _set_paragraph_spacing(p, before_pt=0, after_pt=4, line=1.4)
        _add_run(p, resume["summary"], font=FONT_BODY, size=11, color=APPI_BODY)
    # Prefer elaborate `summary_bullets` over flat `skills` (skills_grouped
    # already covers the technical chips on page 2).
    page1_lines = resume.get("summary_bullets") or resume.get("skills") or []
    for s in page1_lines[:12]:
        p = left.add_paragraph()
        _set_paragraph_spacing(p, before_pt=0, after_pt=2, line=1.35)
        _add_run(p, "• ", font=FONT_BODY, size=11, color=APPI_BODY)
        _add_run(p, s, font=FONT_BODY, size=11, color=APPI_BODY)

    # Right: Domain Expertise
    if right.paragraphs and not right.paragraphs[0].runs:
        p0 = right.paragraphs[0]._element; p0.getparent().remove(p0)
    domain = resume.get("domain_expertise") or []
    if domain:
        # mini section header
        p = right.add_paragraph()
        _set_paragraph_spacing(p, before_pt=0, after_pt=4, line=1.0)
        _add_run(p, "Domain Expertise", font=FONT_BODY, size=12, bold=True, color=APPI_BLUE)
        for d in domain[:6]:
            p = right.add_paragraph()
            _set_paragraph_spacing(p, before_pt=0, after_pt=4, line=1.3)
            _appi_dot_item(p, d)

    # ── Page 2: KRA + Skills ─────────────────────────────────────────────
    kras = resume.get("key_responsibilities") or []
    skills_grouped = resume.get("skills_grouped") or []
    if kras or skills_grouped:
        doc.add_page_break()

        if kras:
            _appi_section_header(doc, "KRA (Key Responsibility Area)")
            half = (len(kras) + 1) // 2
            kra_tbl = doc.add_table(rows=1, cols=2)
            kra_tbl.autofit = False
            kra_tbl.columns[0].width = Cm(12)
            kra_tbl.columns[1].width = Cm(12)
            c0, c1 = kra_tbl.rows[0].cells
            for cell in (c0, c1):
                _no_borders(cell)
                _set_cell_margins(cell, top=40, bottom=40, left=0, right=200)
                if cell.paragraphs and not cell.paragraphs[0].runs:
                    p0 = cell.paragraphs[0]._element; p0.getparent().remove(p0)
            _set_cell_side_border(c1, "left", val="dotted", color="B9D6E5", sz=8)
            _set_cell_margins(c1, top=40, bottom=40, left=240, right=200)
            for k in kras[:half]:
                p = c0.add_paragraph()
                _set_paragraph_spacing(p, before_pt=0, after_pt=6, line=1.35)
                _appi_dot_item(p, k)
            for k in kras[half:]:
                p = c1.add_paragraph()
                _set_paragraph_spacing(p, before_pt=0, after_pt=6, line=1.35)
                _appi_dot_item(p, k)

        if skills_grouped:
            _appi_section_header(doc, "Skills")
            skl_tbl = doc.add_table(rows=1, cols=2)
            skl_tbl.autofit = False
            skl_tbl.columns[0].width = Cm(12)
            skl_tbl.columns[1].width = Cm(12)
            c0, c1 = skl_tbl.rows[0].cells
            for cell in (c0, c1):
                _no_borders(cell)
                _set_cell_margins(cell, top=40, bottom=40, left=0, right=200)
                if cell.paragraphs and not cell.paragraphs[0].runs:
                    p0 = cell.paragraphs[0]._element; p0.getparent().remove(p0)
            _set_cell_side_border(c1, "left", val="dotted", color="B9D6E5", sz=8)
            _set_cell_margins(c1, top=40, bottom=40, left=240, right=200)
            half = (len(skills_grouped) + 1) // 2
            for row in skills_grouped[:half]:
                p = c0.add_paragraph()
                _set_paragraph_spacing(p, before_pt=0, after_pt=6, line=1.35)
                _appi_dot_item(p, row.get("value",""), label=row.get("label",""))
            for row in skills_grouped[half:]:
                p = c1.add_paragraph()
                _set_paragraph_spacing(p, before_pt=0, after_pt=6, line=1.35)
                _appi_dot_item(p, row.get("value",""), label=row.get("label",""))

    # ── Page 3+: One project per page ────────────────────────────────────
    for idx, j in enumerate(resume.get("experience") or []):
        doc.add_page_break()
        _appi_section_header(doc, "Professional Experience" if idx == 0 else "Project Highlights & Accomplishment")

        # Project header row: small icon-box on the left, project name on the right
        head_tbl = doc.add_table(rows=1, cols=2)
        head_tbl.autofit = False
        head_tbl.columns[0].width = Cm(2.3)
        head_tbl.columns[1].width = Cm(22)
        ic_cell, nm_cell = head_tbl.rows[0].cells
        # Icon-box cell — light-gray fill, gray border, italic placeholder
        _shade_cell(ic_cell, "F0F0F0")
        _set_cell_borders(ic_cell, color="D8E8F0", sz=6)
        _set_cell_margins(ic_cell, top=120, bottom=120, left=80, right=80)
        ic_cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
        ip = ic_cell.paragraphs[0]; ip.text = ""
        ip.alignment = WD_PARAGRAPH_ALIGNMENT.CENTER
        _set_paragraph_spacing(ip, before_pt=0, after_pt=0, line=1.0)
        _add_run(ip, "SL", font="Brush Script MT", size=18, italic=True, color=RGBColor(0xC8,0xC8,0xC8))
        _add_run(ip, "ₑ", font="Brush Script MT", size=14, italic=True, color=RGBColor(0xC8,0xC8,0xC8))
        # Name cell — no borders, project name + label
        _no_borders(nm_cell)
        _set_cell_margins(nm_cell, top=40, bottom=40, left=240, right=120)
        nm_cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
        np_p = nm_cell.paragraphs[0]; np_p.text = ""
        _set_paragraph_spacing(np_p, before_pt=0, after_pt=0, line=1.1)
        _add_run(np_p, "Project Name : ", font=FONT_BODY, size=14, color=APPI_BLUE)
        _add_run(np_p, j.get("company") or "", font=FONT_BODY, size=14, bold=True, color=APPI_BLUE)

        # Two-col: details / meta
        tbl = doc.add_table(rows=1, cols=2)
        tbl.autofit = False
        tbl.columns[0].width = Cm(17)
        tbl.columns[1].width = Cm(8)
        cL, cR = tbl.rows[0].cells
        for cc in (cL, cR):
            _no_borders(cc)
            _set_cell_margins(cc, top=40, bottom=40, left=0, right=160)
            if cc.paragraphs and not cc.paragraphs[0].runs:
                p0 = cc.paragraphs[0]._element; p0.getparent().remove(p0)

        # Left: Summary + Responsibilities
        desc = j.get("summary") or j.get("description")
        if desc:
            p = cL.add_paragraph()
            _set_paragraph_spacing(p, before_pt=0, after_pt=2, line=1.2)
            _add_run(p, "Summary", font=FONT_BODY, size=12, color=APPI_TEXT)
            _underline_paragraph_bottom(p)
            p = cL.add_paragraph()
            _set_paragraph_spacing(p, before_pt=0, after_pt=4, line=1.4)
            _add_run(p, desc, font=FONT_BODY, size=11, color=APPI_BODY)
        if j.get("bullets"):
            p = cL.add_paragraph()
            _set_paragraph_spacing(p, before_pt=4, after_pt=2, line=1.2)
            _add_run(p, "Responsibilities:", font=FONT_BODY, size=11, bold=True, color=APPI_TEXT)
            for b in j["bullets"]:
                p = cL.add_paragraph()
                _set_paragraph_spacing(p, before_pt=0, after_pt=2, line=1.35)
                _add_run(p, "• ", font=FONT_BODY, size=11, color=APPI_BODY)
                _add_run(p, b, font=FONT_BODY, size=11, color=APPI_BODY)

        # Right: Team Size + Tech Stack
        if j.get("team_size") is not None:
            p = cR.add_paragraph()
            _set_paragraph_spacing(p, before_pt=0, after_pt=4, line=1.3)
            _add_run(p, "Team Size: ", font=FONT_BODY, size=12, bold=True, color=APPI_BLUE)
            _add_run(p, str(j["team_size"]), font=FONT_BODY, size=11, color=APPI_BODY)
        if j.get("tech"):
            p = cR.add_paragraph()
            _set_paragraph_spacing(p, before_pt=0, after_pt=2, line=1.2)
            _add_run(p, "Tech Stack", font=FONT_BODY, size=12, color=APPI_TEXT)
            _underline_paragraph_bottom(p)
            p = cR.add_paragraph()
            _set_paragraph_spacing(p, before_pt=0, after_pt=2, line=1.35)
            _add_run(p, "Tech used : ", font=FONT_BODY, size=11, bold=True, color=APPI_BLUE)
            _add_run(p, ", ".join(j["tech"]), font=FONT_BODY, size=11, color=APPI_BODY)
        if j.get("start") or j.get("end"):
            end = j.get("end") or "Present"
            p = cR.add_paragraph()
            _set_paragraph_spacing(p, before_pt=4, after_pt=2, line=1.3)
            _add_run(p, "Duration : ", font=FONT_BODY, size=11, bold=True, color=APPI_BLUE)
            _add_run(p, f"{j.get('start') or ''} – {end}", font=FONT_BODY, size=11, color=APPI_BODY)

    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()


# ─── ZS layout (Candidate Assessment Form + clean resume) ─────────────────
# Styling chosen to mirror the source docx:
#   • Serif body font (Times-style)
#   • Light-gray centred section heading bands (not dark slate)
#   • Light-green label cells in the Page-1 assessment table
#   • Red bold note line under the form
#   • Square (▪) bullets
ZS_FONT_SERIF = "Times New Roman"
ZS_BAND_FILL  = "D9D9D9"   # light gray, matches source section bands
ZS_BAND_BORDER = "B9BEC7"
ZS_FORM_BG    = "E2EFDA"   # light green, matches source assessment label cells
ZS_BORDER     = "8A8A8A"
ZS_NOTE_RED   = RGBColor(0xC0, 0x39, 0x2B)


def _zs_section_band(doc: Document, title: str) -> None:
    """Full-width light-gray band with centred bold title in serif —
    mirrors the HTML template's `h2.section`."""
    tbl = doc.add_table(rows=1, cols=1)
    tbl.autofit = False
    _set_table_fixed_cols(tbl, [17.4])  # align bands with the content tables
    cell = tbl.rows[0].cells[0]
    _set_cell_borders(cell, color=ZS_BAND_BORDER)
    _shade_cell(cell, ZS_BAND_FILL)
    _set_cell_margins(cell, top=80, bottom=80, left=120, right=120)
    p = cell.paragraphs[0]; p.text = ""
    p.alignment = WD_PARAGRAPH_ALIGNMENT.CENTER
    _set_paragraph_spacing(p, before_pt=0, after_pt=0, line=1.0)
    _add_run(p, title, font=ZS_FONT_SERIF, size=13, bold=True, color=BLACK)


def _zs_bullet(doc: Document, text: str) -> None:
    p = doc.add_paragraph()
    _set_paragraph_spacing(p, before_pt=0, after_pt=1, line=1.4)
    _add_run(p, "▪ ", font=ZS_FONT_SERIF, size=11, color=BLACK)
    _add_run(p, text, font=ZS_FONT_SERIF, size=11, color=BLACK)


def _render_zs(resume: dict) -> bytes:
    """ZS submission format. Page 1 is the Candidate Assessment Form
    (key/value table). Page 2+ is the resume body (centred header, Skill Set
    table with fixed labels, Work Experience grouped by employer).

    Styling matches the source docx: serif body font, light-gray section
    bands, light-green label cells in the page-1 form, red bold attach-note,
    and a banner image above the form (loaded from
    crm-api/app/templates/resume/assets/zs_banner.png if present)."""
    doc = Document()
    section = doc.sections[0]
    _section_no_margins(section, top_mm=18, bottom_mm=16, left_mm=18, right_mm=18)

    # Default style → Times-style serif at 11pt
    style = doc.styles["Normal"]
    style.font.name = ZS_FONT_SERIF
    style.font.size = Pt(11)
    rPr = style.element.get_or_add_rPr()
    rFonts = rPr.find(qn("w:rFonts"))
    if rFonts is None:
        rFonts = OxmlElement("w:rFonts"); rPr.append(rFonts)
    for attr in ("ascii", "hAnsi", "cs"):
        rFonts.set(qn(f"w:{attr}"), ZS_FONT_SERIF)

    form = resume.get("assessment_form") or {}

    # ── Page 1: title + banner image (optional) ─────────────────────────
    p = doc.add_paragraph()
    p.alignment = WD_PARAGRAPH_ALIGNMENT.CENTER
    _set_paragraph_spacing(p, before_pt=0, after_pt=4, line=1.15)
    _add_run(p, "Candidate Assessment Form",
             font=ZS_FONT_SERIF, size=14, bold=True, color=BLACK)

    # Accept either .jpg (extracted from the source docx) or .png.
    banner_path = None
    for fname in ("zs_banner.jpg", "zs_banner.jpeg", "zs_banner.png"):
        candidate = ASSET_DIR / fname
        if candidate.exists():
            banner_path = candidate
            break
    if banner_path is not None:
        bp = doc.add_paragraph()
        bp.alignment = WD_PARAGRAPH_ALIGNMENT.CENTER
        _set_paragraph_spacing(bp, before_pt=0, after_pt=6, line=1.0)
        run = bp.add_run()
        try:
            # Width chosen to span the printable area on A4 with 18mm margins.
            run.add_picture(str(banner_path), width=Cm(17.4))
        except Exception:
            pass

    rows = [
        ("Name of the Candidate (as per Aadhar Card)", form.get("full_name") or resume.get("name") or ""),
        ("Skillset",                                   form.get("skillset") or ""),
        ("Total Years of Experience",                  form.get("total_years") or ""),
        ("Relevant Years of Experience",               form.get("relevant_years") or ""),
        ("Email ID",                                   form.get("email") or resume.get("email") or ""),
        ("Mobile No",                                  form.get("mobile") or resume.get("phone") or ""),
        ("Current Company",                            form.get("current_company") or ""),
        ("Notice Period",                              form.get("notice_period") or ""),
        ("Date of Availability to Join",               form.get("availability_date") or ""),
        ("Highest Education Qualification",            form.get("highest_education") or ""),
        ("Current Location",                           form.get("current_location") or resume.get("location") or ""),
        ("Ready to relocate (Yes/No)",                 form.get("ready_to_relocate") or ""),
        ("Ready to work in Shift (Yes/No)",            form.get("ready_to_shift") or ""),
        ("Has the candidate ever worked with ZS (Yes/No)", form.get("worked_with_zs") or ""),
        ("If Yes – provide ZS Emp ID",                 form.get("zs_emp_id") or ""),
        ("Primary Skill:",                             form.get("primary_skill") or ""),
        ("Secondary Skill 1",                          form.get("secondary_skill_1") or ""),
        ("Secondary Skill 2",                          form.get("secondary_skill_2") or ""),
        ("Additional Details",                         form.get("additional_details") or ""),
    ]
    tbl = doc.add_table(rows=len(rows), cols=2)
    tbl.autofit = False
    # 8.0 + 9.4 = 17.4cm = printable width; avoids clipping the value column.
    _set_table_fixed_cols(tbl, [8.0, 9.4])
    for i, (k, v) in enumerate(rows):
        kc, vc = tbl.rows[i].cells
        _shade_cell(kc, ZS_FORM_BG)
        _set_cell_borders(kc, color=ZS_BORDER); _set_cell_borders(vc, color=ZS_BORDER)
        _set_cell_margins(kc, top=80, bottom=80, left=160, right=120)
        _set_cell_margins(vc, top=80, bottom=80, left=160, right=120)
        kp = kc.paragraphs[0]; kp.text = ""
        _set_paragraph_spacing(kp, line=1.2)
        _add_run(kp, k, font=ZS_FONT_SERIF, size=11, bold=True, color=BLACK)
        vp = vc.paragraphs[0]; vp.text = ""
        _set_paragraph_spacing(vp, line=1.2)
        _add_run(vp, v, font=ZS_FONT_SERIF, size=11, color=BLACK)

    # Red bold attach note under the form.
    note_p = doc.add_paragraph()
    _set_paragraph_spacing(note_p, before_pt=4, after_pt=0, line=1.2)
    _add_run(
        note_p,
        "*Resume content to be attached below and should not contain logo/watermark of your firm.",
        font=ZS_FONT_SERIF, size=10, bold=True, color=ZS_NOTE_RED,
    )

    # ── Page break before the resume body ───────────────────────────────
    doc.add_page_break()

    # ── Resume header (left-aligned, bold serif — matches source) ──────
    p = doc.add_paragraph()
    _set_paragraph_spacing(p, before_pt=0, after_pt=1, line=1.1)
    _add_run(p, resume.get("name") or "Candidate Name",
             font=ZS_FONT_SERIF, size=26, bold=True, color=BLACK)
    if resume.get("title"):
        p = doc.add_paragraph()
        _set_paragraph_spacing(p, before_pt=0, after_pt=1, line=1.15)
        _add_run(p, resume["title"], font=ZS_FONT_SERIF, size=16, bold=True, color=BLACK)
    if resume.get("location"):
        p = doc.add_paragraph()
        _set_paragraph_spacing(p, before_pt=2, after_pt=4, line=1.15)
        _add_run(p, resume["location"], font=ZS_FONT_SERIF, size=12, bold=True, color=BLACK)

    # ── Professional Summary ────────────────────────────────────────────
    summary = resume.get("summary")
    if summary:
        _zs_section_band(doc, "Professional Summary")
        p = doc.add_paragraph()
        _set_paragraph_spacing(p, before_pt=0, after_pt=2, line=1.4)
        _add_run(p, summary, font=ZS_FONT_SERIF, size=11, color=BLACK)

    # ── Skill Set table (3-col layout: 'Skill Set' heading | label | value)
    # Reference template renders "Skill Set" inline on the same row as the
    # first ("Technologies") row, then spans the rest of the section below.
    skills_grouped = resume.get("skills_grouped") or []
    sk: dict[str, str] = {}
    for row in skills_grouped:
        lbl = (row.get("label") or "").strip().lower()
        sk[lbl] = row.get("value") or ""
    skills_flat = ", ".join(resume.get("skills") or [])
    fixed = [
        ("Technologies",     sk.get("technologies") or skills_flat),
        ("Technical Skills", sk.get("technical skills") or "NA"),
        ("OS",               sk.get("os") or sk.get("operating systems") or ""),
        ("Tools",            sk.get("tools") or ""),
        ("Frameworks",       sk.get("frameworks") or "NA"),
        ("Databases",        sk.get("databases") or ""),
    ]
    if any(v for _, v in fixed) or skills_grouped:
        tbl = doc.add_table(rows=len(fixed), cols=3)
        tbl.autofit = False
        # Columns sum to 17.4cm = printable width on A4 with 18mm L/R margins,
        # so the value column no longer overflows and gets clipped by Word.
        # Apply fixed widths *before* merging col 0 (per-cell tcW must be set
        # on the individual cells, not the merged span).
        _set_table_fixed_cols(tbl, [3.5, 3.9, 10.0])
        # Merge column 0 across all rows to form the inline "Skill Set" band.
        heading_cell = tbl.cell(0, 0)
        for r in range(1, len(fixed)):
            heading_cell = heading_cell.merge(tbl.cell(r, 0))
        _shade_cell(heading_cell, ZS_BAND_FILL)
        _set_cell_borders(heading_cell, color=ZS_BAND_BORDER)
        _set_cell_margins(heading_cell, top=80, bottom=80, left=120, right=120)
        hp = heading_cell.paragraphs[0]; hp.text = ""
        hp.alignment = WD_PARAGRAPH_ALIGNMENT.CENTER
        _set_paragraph_spacing(hp, line=1.2)
        _add_run(hp, "Skill Set", font=ZS_FONT_SERIF, size=13, bold=True, color=BLACK)
        for i, (k, v) in enumerate(fixed):
            kc, vc = tbl.rows[i].cells[1], tbl.rows[i].cells[2]
            _set_cell_borders(kc, color=ZS_BAND_BORDER); _set_cell_borders(vc, color=ZS_BAND_BORDER)
            _set_cell_margins(kc, top=60, bottom=60, left=140, right=80)
            _set_cell_margins(vc, top=60, bottom=60, left=140, right=80)
            kp = kc.paragraphs[0]; kp.text = ""
            _set_paragraph_spacing(kp, line=1.2)
            _add_run(kp, k, font=ZS_FONT_SERIF, size=11, bold=True, color=BLACK)
            vp = vc.paragraphs[0]; vp.text = ""
            _set_paragraph_spacing(vp, line=1.2)
            _add_run(vp, v, font=ZS_FONT_SERIF, size=11, color=BLACK)

    # ── Work Experience — grouped by employer ───────────────────────────
    experience = resume.get("experience") or []
    if experience:
        _zs_section_band(doc, "Work Experience")
        prev_company = None
        for j in experience:
            employer = j.get("location") or j.get("employer") or ""
            if employer and employer != prev_company:
                prev_company = employer
                dates = ""
                if j.get("start") or j.get("end"):
                    end = j.get("end") or "Present"
                    dates = f" ({j.get('start') or ''}{' – ' if j.get('start') else ''}{end})"
                p = doc.add_paragraph()
                _set_paragraph_spacing(p, before_pt=4, after_pt=2, line=1.2)
                _add_run(p, (employer or "").upper() + dates,
                         font=ZS_FONT_SERIF, size=12, bold=True, color=BLACK)

            # "Project:" label
            p = doc.add_paragraph()
            _set_paragraph_spacing(p, before_pt=2, after_pt=0, line=1.2)
            _add_run(p, "Project:", font=ZS_FONT_SERIF, size=11, bold=True, color=BLACK)
            # Project name on the next line (bold serif), matching the source.
            p = doc.add_paragraph()
            _set_paragraph_spacing(p, before_pt=0, after_pt=2, line=1.2)
            _add_run(p, j.get("company") or "",
                     font=ZS_FONT_SERIF, size=14, bold=True, color=BLACK)

            # Description
            desc = j.get("summary") or j.get("description")
            if desc:
                p = doc.add_paragraph()
                _set_paragraph_spacing(p, before_pt=0, after_pt=1, line=1.2)
                _add_run(p, "Description:", font=ZS_FONT_SERIF, size=11, bold=True, color=BLACK)
                p = doc.add_paragraph()
                _set_paragraph_spacing(p, before_pt=0, after_pt=2, line=1.4)
                _add_run(p, desc, font=ZS_FONT_SERIF, size=11, color=BLACK)

            # Responsibilities bullets
            if j.get("bullets"):
                p = doc.add_paragraph()
                _set_paragraph_spacing(p, before_pt=2, after_pt=1, line=1.2)
                _add_run(p, "Responsibilities:", font=ZS_FONT_SERIF, size=12, bold=True, color=BLACK)
                for b in j["bullets"]:
                    _zs_bullet(doc, b)

            # Tech Stack
            if j.get("tech"):
                p = doc.add_paragraph()
                _set_paragraph_spacing(p, before_pt=2, after_pt=4, line=1.2)
                _add_run(p, "Tech Stack: ", font=ZS_FONT_SERIF, size=11, bold=True, color=BLACK)
                _add_run(p, ", ".join(j["tech"]), font=ZS_FONT_SERIF, size=11, color=BLACK)

    # ── Education ───────────────────────────────────────────────────────
    education = resume.get("education") or []
    if education:
        _zs_section_band(doc, "Education")
        for ed in education:
            if ed.get("degree"):
                p = doc.add_paragraph()
                _set_paragraph_spacing(p, before_pt=0, after_pt=0, line=1.2)
                _add_run(p, ed["degree"], font=ZS_FONT_SERIF, size=11, bold=True, color=BLACK)
            if ed.get("institution"):
                p = doc.add_paragraph()
                _set_paragraph_spacing(p, before_pt=0, after_pt=0, line=1.2)
                _add_run(p, ed["institution"], font=ZS_FONT_SERIF, size=11, color=BLACK)
            if ed.get("year"):
                p = doc.add_paragraph()
                _set_paragraph_spacing(p, before_pt=0, after_pt=2, line=1.2)
                _add_run(p, f"({ed['year']})", font=ZS_FONT_SERIF, size=11, color=BLACK)

    # ── Certifications (optional) ───────────────────────────────────────
    certs = resume.get("certifications") or []
    if certs:
        _zs_section_band(doc, "Certifications")
        for c in certs:
            _zs_bullet(doc, c)

    # ── Personal Details (matches reference template) ───────────────────
    _zs_section_band(doc, "Personal Details")
    personal_rows = [
        ("Name",   form.get("full_name") or resume.get("name") or ""),
        ("Gender", form.get("gender") or ""),
    ]
    ptbl = doc.add_table(rows=len(personal_rows), cols=2)
    ptbl.autofit = False
    _set_table_fixed_cols(ptbl, [5.2, 12.2])  # 17.4cm printable width
    for i, (k, v) in enumerate(personal_rows):
        kc, vc = ptbl.rows[i].cells
        _set_cell_borders(kc, color=ZS_BAND_BORDER); _set_cell_borders(vc, color=ZS_BAND_BORDER)
        _set_cell_margins(kc, top=60, bottom=60, left=140, right=80)
        _set_cell_margins(vc, top=60, bottom=60, left=140, right=80)
        kp = kc.paragraphs[0]; kp.text = ""
        _set_paragraph_spacing(kp, line=1.2)
        _add_run(kp, k, font=ZS_FONT_SERIF, size=11, bold=True, color=BLACK)
        vp = vc.paragraphs[0]; vp.text = ""
        _set_paragraph_spacing(vp, line=1.2)
        _add_run(vp, v, font=ZS_FONT_SERIF, size=11, color=BLACK)

    # ── Declaration (matches reference template) ────────────────────────
    _zs_section_band(doc, "Declaration")
    p = doc.add_paragraph()
    _set_paragraph_spacing(p, before_pt=4, after_pt=6, line=1.4)
    _add_run(
        p,
        "I hereby declare that the above-furnished details are true to the best of my knowledge.",
        font=ZS_FONT_SERIF, size=11, color=BLACK,
    )
    dtbl = doc.add_table(rows=2, cols=2)
    dtbl.autofit = False
    _set_table_fixed_cols(dtbl, [5.2, 12.2])  # 17.4cm printable width
    decl_rows = [
        ("Name", form.get("full_name") or resume.get("name") or ""),
        ("Date", ""),
    ]
    for i, (k, v) in enumerate(decl_rows):
        kc, vc = dtbl.rows[i].cells
        _set_cell_borders(kc, color=ZS_BAND_BORDER); _set_cell_borders(vc, color=ZS_BAND_BORDER)
        _set_cell_margins(kc, top=60, bottom=60, left=140, right=80)
        _set_cell_margins(vc, top=60, bottom=60, left=140, right=80)
        kp = kc.paragraphs[0]; kp.text = ""
        _set_paragraph_spacing(kp, line=1.2)
        _add_run(kp, k, font=ZS_FONT_SERIF, size=11, bold=True, color=BLACK)
        vp = vc.paragraphs[0]; vp.text = ""
        _set_paragraph_spacing(vp, line=1.2)
        _add_run(vp, v, font=ZS_FONT_SERIF, size=11, color=BLACK)

    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()
