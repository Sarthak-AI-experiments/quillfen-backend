"""DOCX renderer for the house resume layout — mirrors the HTML/PDF template.

Builds the document with python-docx so the output opens in Word without any
external converter. Add a renderer here when a new HTML template needs a
Word export, and dispatch to it from `render_docx`.
"""
from __future__ import annotations

import io
from typing import Optional

from docx import Document
from docx.enum.text import WD_PARAGRAPH_ALIGNMENT, WD_TAB_ALIGNMENT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Pt, RGBColor, Cm, Mm


# ─── Palette / fonts ───────────────────────────────────────────────────────
BLACK       = RGBColor(0x1F, 0x29, 0x37)   # near-black, matches CSS

FONT_BODY   = "Calibri"

# House plain layout — navy accent, near-black body, gray meta.
HOUSE_NAVY    = RGBColor(0x1F, 0x38, 0x64)
HOUSE_BODY    = RGBColor(0x22, 0x22, 0x22)
HOUSE_MUTED   = RGBColor(0x55, 0x55, 0x55)


# ─── Low-level XML helpers ────────────────────────────────────────────────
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
# ─── Public entry point ───────────────────────────────────────────────────
def render_docx(template_code: str, resume: dict) -> bytes:
    """Public dispatcher — picks the right renderer per template_code."""
    from app.services.resume_renderer import _normalize_experience
    resume = _normalize_experience(resume)
    if template_code == "house":
        return _render_house(resume)
    raise ValueError(f"Unsupported template_code for docx renderer: {template_code!r}")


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
             font=FONT_BODY, size=17, bold=True, color=HOUSE_NAVY)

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
        _add_run(p, " | ".join(sub_parts), font=FONT_BODY, size=10.5, color=HOUSE_MUTED)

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
                     font=FONT_BODY, size=10.5, bold=True, color=HOUSE_NAVY)
            _add_run(p, row.get("value", ""), font=FONT_BODY, size=10.5, color=HOUSE_BODY)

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
                     font=FONT_BODY, size=11, bold=True, color=HOUSE_NAVY)
            if j.get("start") or j.get("end"):
                dur_end = j.get("end") or "Present"
                _add_run(p, f"\t{j.get('start') or ''} – {dur_end}",
                         font=FONT_BODY, size=10, color=HOUSE_MUTED)

            # Description — label and text on one line.
            desc = j.get("summary") or j.get("description")
            if desc:
                p = doc.add_paragraph()
                _set_paragraph_spacing(p, before_pt=0, after_pt=2, line=1.45)
                _add_run(p, "Description: ", font=FONT_BODY, size=10, bold=True, color=HOUSE_MUTED)
                _add_run(p, desc, font=FONT_BODY, size=10, color=HOUSE_BODY)

            # Tech Stack sits above the bullets in this layout.
            if j.get("tech"):
                p = doc.add_paragraph()
                _set_paragraph_spacing(p, before_pt=0, after_pt=2, line=1.45)
                _add_run(p, "Tech Stack: ", font=FONT_BODY, size=10, bold=True, color=HOUSE_MUTED)
                _add_run(p, ", ".join(j["tech"]), font=FONT_BODY, size=10, color=HOUSE_MUTED)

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
            _add_run(p, line, font=FONT_BODY, size=10.5, color=HOUSE_BODY)
            if ed.get("year"):
                _add_run(p, f" ({ed['year']})", font=FONT_BODY, size=10.5, color=HOUSE_MUTED)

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
    _add_run(p, title.upper(), font=FONT_BODY, size=11, bold=True, color=HOUSE_NAVY)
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
    _add_run(p, "• ", font=FONT_BODY, size=10, color=HOUSE_NAVY)
    _add_run(p, text, font=FONT_BODY, size=10, color=HOUSE_BODY)
