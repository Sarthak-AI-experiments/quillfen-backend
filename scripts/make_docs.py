"""Write the three templates from the source legal text, properly structured.

The clause WORDING is carried over verbatim; only the structure is rebuilt —
real Heading styles, genuine Word numbering, and placeholders written into
their own runs so an edit can never split one.

A clause like "Confidential Information: As used herein..." has its title
inline in the source. Here the title becomes a bold lead-in run, which is what
makes it a defined term rather than incidental emphasis.
"""
import io
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from build_templates import (  # noqa: E402
    OUT, _base_document, _numbering_xml, _numbered, _title, _h2, _body,
    _signature_block, _add_runs,
)
from docx import Document  # noqa: E402

SRC = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "source_structure.json")))

# Dates and party names in the source are literal. These are the placeholders
# that replace them — deliberately placed, not substituted over whatever text
# happened to sit there.
DATE_RE = re.compile(r"Aug\s*2\s*6\s*th,?\s*2026|24th Aug 202\s*6", re.I)


def clause_with_leadin(text: str) -> str:
    """Bold the "Title:" lead-in that names a defined term."""
    m = re.match(r"^([A-Z][A-Za-z /\-]{2,60}?):\s+(.*)$", text, re.S)
    if m:
        return f"**{m.group(1)}:** {m.group(2)}"
    return text


def build_nda() -> bytes:
    d = _base_document()
    nid = _numbering_xml(d)
    src = SRC["nda"]["paras"]

    _title(d, "MUTUAL NON-DISCLOSURE AGREEMENT")

    # The parties clause, with placeholders where the source had literals.
    _body(
        d,
        "This Non-Disclosure Agreement (“Agreement”) is entered into as of "
        "**{{ agreement_date }}**, between **{{ vendor_name }}**, "
        "{{ vendor_address }}, and its assigns/affiliates (“Vendor”) and "
        "**{{ client_name }}**, including its assigns/affiliates (“Client”). "
        "The Client and Vendor are individually referred to as a “Party” and "
        "collectively as the “Parties”.",
    )

    for p in src:
        t = p["text"]
        if DATE_RE.search(t) or t.startswith("MUTUAL NON-DISCLOSURE"):
            continue  # handled above
        if p["numbered"]:
            _numbered(d, clause_with_leadin(t), nid, p["level"] or 0)
        else:
            _body(d, clause_with_leadin(t))

    _signature_block(d)
    buf = io.BytesIO(); d.save(buf); return buf.getvalue()


def build_msa() -> bytes:
    d = _base_document()
    nid = _numbering_xml(d)
    src = SRC["msa"]["paras"]

    _title(d, "MASTER SERVICES AGREEMENT")
    _body(
        d,
        "This Master Services Agreement (the “Agreement”) is made on "
        "**{{ agreement_date }}** between **{{ vendor_name }}**, having its "
        "registered office at {{ vendor_address }} (herein referred to as the "
        "“Vendor”, the expression of which shall mean and include all its legal "
        "entities and authorised representatives), and **{{ client_name }}** "
        "with registration no. {{ client_registration_no }}, having its "
        "registered office at {{ client_address }} (herein referred to as the "
        "“Client”), collectively referred to herein as the “Parties”.",
    )

    skip_until_recitals = True
    for p in src:
        t = p["text"]
        if skip_until_recitals:
            # Everything before the WHEREAS recitals is the parties clause,
            # which is written above with placeholders.
            if t.startswith("WHEREAS"):
                skip_until_recitals = False
            else:
                continue
        if t.startswith("MASTER SERVICES AGREEMENT"):
            continue
        if p["numbered"]:
            lvl = p["level"] or 0
            # A level-0 numbered item that is short and title-like is a section
            # heading in the source; make it a real one.
            if lvl == 0 and len(t) < 60 and not t.endswith("."):
                _h2(d, t)
            else:
                _numbered(d, clause_with_leadin(t), nid, lvl)
        else:
            _body(d, clause_with_leadin(t))

    _signature_block(d)
    buf = io.BytesIO(); d.save(buf); return buf.getvalue()


def build_sow() -> bytes:
    d = _base_document()
    nid = _numbering_xml(d)

    _title(d, "STATEMENT OF WORK")
    _body(
        d,
        "This Statement of Work (“SOW”) is governed by the general terms and "
        "conditions specified in the Agreement dated **{{ agreement_date }}** "
        "between **{{ vendor_name }}** and **{{ client_name }}**, "
        "{{ client_address }}. {{ vendor_name }} is referred to in this SOW as "
        "the Vendor and {{ client_name }} as the Client. The purpose of this "
        "document is to provide the Vendor all the necessary details about the "
        "project scope and the approach to be adopted.",
    )

    _h2(d, "Overview")
    _body(
        d,
        "The effective date of this Statement of Work is "
        "**{{ billing_start }}**. This SOW is governed by the terms and "
        "conditions of the Agreement executed between the Parties. In the "
        "event of any conflict, inconsistency or discrepancy between the "
        "provisions of this SOW and the Agreement, the provisions of this SOW "
        "shall prevail to the extent of such conflict.",
    )

    _h2(d, "SOW Details")
    rows = [
        ("Contractor name", "{{ contractor_name }}"),
        ("Role", "{{ role }}"),
        ("Description",
         "IT development and services work to be provided by {{ contractor_name }} "
         "in the role of {{ role }}, performing all assigned duties and "
         "responsibilities in their full professional capacity for the duration "
         "specified in this SOW."),
        ("Work location", "{{ work_location }}"),
        ("Onboarding date", "{{ onboarding_date }}"),
        ("Billing start date", "{{ billing_start }}"),
        ("Billing end date", "{{ billing_end }}"),
        ("Consideration",
         "The Contractor will be awarded {{ consideration_words }} for their "
         "full-time effort on the project."),
    ]
    t = d.add_table(rows=0, cols=2)
    t.style = "Table Grid"
    for label, value in rows:
        cells = t.add_row().cells
        _add_runs(cells[0].paragraphs[0], f"**{label}**")
        _add_runs(cells[1].paragraphs[0], value)

    _h2(d, "Commercial Terms")
    _numbered(
        d,
        "**Billing terms:** The Vendor shall submit an invoice to the Client at "
        "the end of each month. The Client will process the invoice and release "
        "payment within {{ payment_terms_days }} days from the date of invoice "
        "submission by the Vendor.",
        nid, 0,
    )
    _numbered(
        d,
        "**Notice period:** If the Vendor has to make a change request or "
        "replace the resource(s) provided under this SOW, the Vendor shall "
        "provide written notice of {{ notice_period_days }} days to the Client.",
        nid, 0,
    )

    _signature_block(d)
    buf = io.BytesIO(); d.save(buf); return buf.getvalue()


if __name__ == "__main__":
    for kind, fn in (("nda", build_nda), ("msa", build_msa), ("sow", build_sow)):
        blob = fn()
        path = os.path.join(OUT, f"{kind.upper()}_template.docx")
        open(path, "wb").write(blob)
        d = Document(io.BytesIO(blob))
        numbered = sum(1 for p in d.paragraphs if p._p.pPr is not None and p._p.pPr.numPr is not None)
        heads = [p.style.name for p in d.paragraphs if p.style.name.startswith("Heading")]
        bold = sum(1 for p in d.paragraphs for r in p.runs if r.bold)
        print(f"{kind.upper():4} {len(blob):>7} bytes | {len(d.paragraphs):3} paras | "
              f"{numbered:3} numbered | {len(heads):2} headings | {bold:3} bold | "
              f"{len(d.tables)} table(s)")
    print(f"\nwritten to {OUT}")
