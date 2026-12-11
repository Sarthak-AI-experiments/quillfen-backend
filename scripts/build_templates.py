"""Build the NDA / MSA / SOW templates from scratch, properly styled.

The originals were Word files that grew organically: paragraph styles were
literally lowercase "normal", headings were bold Normal paragraphs rather than
real Heading styles, and clause numbering came from ad-hoc numbering
definitions. That is why they render badly as HTML and edit unpredictably.

These are built instead: real Heading 1/2/3, a defined Normal, genuine
multi-level clause numbering, and placeholders placed deliberately rather than
substituted over whatever text happened to be there.

The legal wording is carried over verbatim from the source documents — this
rebuilds the STRUCTURE, not the contract.
"""
import json
import os

from docx import Document
from docx.enum.style import WD_STYLE_TYPE
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, Pt, RGBColor

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.expanduser("~/Downloads/acme-agreement-templates-v2")
os.makedirs(OUT, exist_ok=True)

BODY_FONT = "Calibri"
BODY_SIZE = Pt(10.5)


def _base_document() -> Document:
    """A document with the styles these contracts actually need."""
    d = Document()

    # Page setup — a contract wants room to breathe and margins a printer likes.
    for s in d.sections:
        s.top_margin = Inches(1)
        s.bottom_margin = Inches(1)
        s.left_margin = Inches(1)
        s.right_margin = Inches(1)

    normal = d.styles["Normal"]
    normal.font.name = BODY_FONT
    normal.font.size = BODY_SIZE
    normal.paragraph_format.space_after = Pt(6)
    normal.paragraph_format.line_spacing = 1.15
    normal.paragraph_format.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY

    # Real headings, so HTML conversion and Word's navigation both work.
    for name, size, before, after, caps in (
        ("Heading 1", 16, 0, 12, True),
        ("Heading 2", 12, 12, 6, False),
        ("Heading 3", 11, 8, 4, False),
    ):
        st = d.styles[name]
        st.font.name = BODY_FONT
        st.font.size = Pt(size)
        st.font.bold = True
        st.font.color.rgb = RGBColor(0x00, 0x00, 0x00)  # black, not Word's blue
        st.paragraph_format.space_before = Pt(before)
        st.paragraph_format.space_after = Pt(after)
        st.paragraph_format.keep_with_next = True
        st.paragraph_format.alignment = WD_ALIGN_PARAGRAPH.LEFT
        if caps:
            st.paragraph_format.alignment = WD_ALIGN_PARAGRAPH.CENTER

    # A style for the numbered clause bodies, indented under their heading.
    if "Clause" not in [s.name for s in d.styles]:
        cl = d.styles.add_style("Clause", WD_STYLE_TYPE.PARAGRAPH)
        cl.base_style = d.styles["Normal"]
        cl.paragraph_format.left_indent = Inches(0.35)
        cl.paragraph_format.space_after = Pt(6)

    # Signature-block style: no justification, tight.
    if "Signature" not in [s.name for s in d.styles]:
        sg = d.styles.add_style("Signature", WD_STYLE_TYPE.PARAGRAPH)
        sg.base_style = d.styles["Normal"]
        sg.paragraph_format.alignment = WD_ALIGN_PARAGRAPH.LEFT
        sg.paragraph_format.space_after = Pt(2)

    return d


def _numbering_xml(d: Document) -> int:
    """A real multi-level numbering definition: 1. / 1.1 / 1.1.1.

    Word stores numbering as a definition paragraphs point at, not as text.
    Building it properly is the difference between clauses that renumber
    themselves when one is inserted and clauses whose numbers are typed in.
    """
    numbering = d.part.numbering_part.element

    abstract_id = 100
    abs_el = OxmlElement("w:abstractNum")
    abs_el.set(qn("w:abstractNumId"), str(abstract_id))

    for lvl_i, (fmt, text, indent) in enumerate((
        ("decimal", "%1.", 0.0),
        ("decimal", "%1.%2", 0.35),
        ("decimal", "%1.%2.%3", 0.7),
    )):
        lvl = OxmlElement("w:lvl")
        lvl.set(qn("w:ilvl"), str(lvl_i))
        start = OxmlElement("w:start"); start.set(qn("w:val"), "1"); lvl.append(start)
        numfmt = OxmlElement("w:numFmt"); numfmt.set(qn("w:val"), fmt); lvl.append(numfmt)
        lvltext = OxmlElement("w:lvlText"); lvltext.set(qn("w:val"), text); lvl.append(lvltext)
        just = OxmlElement("w:lvlJc"); just.set(qn("w:val"), "left"); lvl.append(just)
        ppr = OxmlElement("w:pPr")
        ind = OxmlElement("w:ind")
        ind.set(qn("w:left"), str(int((indent + 0.35) * 1440)))
        ind.set(qn("w:hanging"), str(int(0.35 * 1440)))
        ppr.append(ind); lvl.append(ppr)
        abs_el.append(lvl)

    numbering.insert(0, abs_el)

    num_id = 100
    num_el = OxmlElement("w:num")
    num_el.set(qn("w:numId"), str(num_id))
    abs_ref = OxmlElement("w:abstractNumId")
    abs_ref.set(qn("w:val"), str(abstract_id))
    num_el.append(abs_ref)
    numbering.append(num_el)
    return num_id


def _numbered(d: Document, text: str, num_id: int, level: int = 0, style: str = "Clause"):
    """A paragraph that carries a real Word number."""
    p = d.add_paragraph(style=style)
    _add_runs(p, text)
    ppr = p._p.get_or_add_pPr()
    numpr = OxmlElement("w:numPr")
    ilvl = OxmlElement("w:ilvl"); ilvl.set(qn("w:val"), str(level)); numpr.append(ilvl)
    nid = OxmlElement("w:numId"); nid.set(qn("w:val"), str(num_id)); numpr.append(nid)
    ppr.append(numpr)
    return p


def _add_runs(p, text: str):
    """Write text, bolding anything in **double asterisks** and keeping
    placeholders in their own run so an edit cannot split them."""
    import re

    for part in re.split(r"(\*\*[^*]+\*\*|\{\{[^}]+\}\})", text):
        if not part:
            continue
        if part.startswith("**") and part.endswith("**"):
            r = p.add_run(part[2:-2]); r.bold = True
        elif part.startswith("{{"):
            p.add_run(part)  # its own run — never split by an edit
        else:
            p.add_run(part)
    return p


def _title(d: Document, text: str):
    return d.add_paragraph(text, style="Heading 1")


def _h2(d: Document, text: str):
    return d.add_paragraph(text, style="Heading 2")


def _body(d: Document, text: str, style: str = "Normal"):
    p = d.add_paragraph(style=style)
    _add_runs(p, text)
    return p


def _signature_block(d: Document):
    """Two-column signature table — the shape all three documents end with."""
    d.add_paragraph()
    _body(d, "**IN WITNESS WHEREOF**, the Parties have executed this Agreement "
             "as of the date first written above.")
    t = d.add_table(rows=1, cols=2)
    t.style = "Table Grid"
    left, right = t.rows[0].cells
    for cell, who in ((left, "client"), (right, "vendor")):
        cell.paragraphs[0].style = d.styles["Signature"]
        if who == "client":
            lines = [
                "**For {{ client_name }}**", "", "", "_______________________",
                "Name: {{ client_signatory_name }}",
                "Title: {{ client_signatory_title }}", "Date:",
            ]
        else:
            lines = [
                "**For {{ vendor_name }}**", "", "", "_______________________",
                "Name:", "Title:", "Date:",
            ]
        first = True
        for line in lines:
            p = cell.paragraphs[0] if first else cell.add_paragraph()
            p.style = d.styles["Signature"]
            _add_runs(p, line)
            first = False
    return t
