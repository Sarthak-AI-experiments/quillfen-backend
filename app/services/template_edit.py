"""Editing a template's words without disturbing the document.

The reason this exists rather than "download, edit in Word, re-upload": an
uploaded .docx brings its own styles, numbering definitions and section breaks,
and Word splits a sentence across internal runs — which is exactly how the
placeholders got mangled the first time these templates were prepared.

So editing here only ever REPLACES TEXT inside the existing file. The document,
its styles, its embedded image and its table survive untouched; only the words
change. That is a narrower capability than Word and a much safer one.

What it cannot do, stated plainly so the UI can say so too: restructure
numbered clause hierarchies, change fonts or margins, reorganise the table, or
move the image. Those need Word, which is what the demoted upload is for.
"""
import copy
import html as html_mod
import io
import logging
import re
from typing import List, Optional

from docx import Document as Docx

log = logging.getLogger(__name__)

# The inline marks a contract actually uses. Deliberately short: bold marks a
# defined term, italic a reference, underline a signature line. Anything richer
# (colour, size, fonts) has no place in a clause and would only give someone a
# way to make one paragraph disagree with the rest of the document.
_MARKS = (("bold", "strong"), ("italic", "em"), ("underline", "u"))

_TAG_RE = re.compile(r"<(/?)(strong|b|em|i|u)\s*/?>", re.I)
_ANY_TAG_RE = re.compile(r"<[^>]+>")
_TAG_TO_MARK = {
    "strong": "bold", "b": "bold",
    "em": "italic", "i": "italic",
    "u": "underline",
}


def runs_to_html(para) -> str:
    """A paragraph's runs as inline HTML.

    Word stores "**Confidential Information**: as used herein" as two runs, one
    bold. Flattening to `para.text` drops that distinction, which is why the
    editor could never show — or preserve — a defined term's emphasis.

    Adjacent runs sharing formatting are merged, because Word splits runs for
    reasons of its own (a spell-check pass, an edit session) and the seams are
    meaningless to a reader.
    """
    parts: List[str] = []
    for r in para.runs:
        marks = tuple(m for m, _ in _MARKS if getattr(r.font, m, None) or getattr(r, m, None))
        if parts and parts[-1][0] == marks:
            parts[-1] = (marks, parts[-1][1] + r.text)
        else:
            parts.append((marks, r.text))

    out = []
    for marks, text in parts:
        esc = html_mod.escape(text, quote=False)
        tags = [t for m, t in _MARKS if m in marks]
        for t in tags:
            esc = f"<{t}>{esc}</{t}>"
        out.append(esc)
    return "".join(out)


def html_to_runs(para, source: str) -> None:
    """Rewrite a paragraph's runs from inline HTML.

    Only the tags in `_MARKS` are honoured; anything else a browser sneaks in
    (a pasted `<span style=…>`, a stray `<div>`) is stripped to its text rather
    than trusted, so a paste from Word or a website cannot smuggle formatting
    into a contract.
    """
    segments: List[tuple[set, str]] = []
    active: List[str] = []
    pos = 0
    for m in _TAG_RE.finditer(source):
        chunk = source[pos:m.start()]
        if chunk:
            segments.append((set(active), chunk))
        closing, tag = m.group(1), m.group(2).lower()
        mark = _TAG_TO_MARK[tag]
        if closing:
            if mark in active:
                # Remove the most recent occurrence — nested identical tags are
                # malformed but shouldn't lose the rest of the paragraph.
                for i in range(len(active) - 1, -1, -1):
                    if active[i] == mark:
                        active.pop(i)
                        break
        else:
            active.append(mark)
        pos = m.end()
    if source[pos:]:
        segments.append((set(active), source[pos:]))

    # Strip anything else, then unescape — order matters, or an escaped
    # `&lt;b&gt;` in the contract text would become a real tag.
    segments = [
        (marks, html_mod.unescape(_ANY_TAG_RE.sub("", text)))
        for marks, text in segments
    ]
    segments = [(marks, text) for marks, text in segments if text]

    if not segments:
        for r in list(para.runs)[1:]:
            r._element.getparent().remove(r._element)
        if para.runs:
            para.runs[0].text = ""
        return

    # Keep run[0] as the template for the paragraph's base formatting (font,
    # size, colour) so rewriting doesn't reset it to the style default.
    template = para.runs[0] if para.runs else None
    for r in list(para.runs)[1:]:
        r._element.getparent().remove(r._element)

    first = True
    for marks, text in segments:
        if first and template is not None:
            r = template
            r.text = text
            first = False
        else:
            r = para.add_run(text)
            if template is not None:
                r.font.name = template.font.name
                r.font.size = template.font.size
        for mark, _ in _MARKS:
            setattr(r, mark, mark in marks or None)
    if first and template is not None:
        template.text = ""


def _list_level(para) -> int:
    """The paragraph's clause nesting depth, or -1 if it isn't numbered."""
    pPr = para._p.pPr
    if pPr is None or pPr.numPr is None:
        return -1
    ilvl = pPr.numPr.ilvl
    return int(ilvl.val) if ilvl is not None and ilvl.val is not None else 0


def extract_blocks(blob: bytes) -> List[dict]:
    """The document as an ordered list of editable blocks.

    Each block carries the index it lives at, so writing back is positional and
    cannot silently reorder the contract. Empty paragraphs are kept — they are
    the spacing between clauses, and dropping them would reflow the document.
    """
    d = Docx(io.BytesIO(blob))
    blocks: List[dict] = []
    p_idx = 0
    t_idx = 0
    for el in d.element.body.iterchildren():
        tag = el.tag.split("}")[-1]
        if tag == "p":
            from docx.text.paragraph import Paragraph

            para = Paragraph(el, d)
            style = (para.style.name or "Normal") if para.style else "Normal"
            blocks.append({
                "kind": "paragraph",
                "index": p_idx,
                "text": para.text,
                "html": runs_to_html(para),
                "style": style,
                "heading": "heading" in style.lower() or "title" in style.lower(),
                # Word keeps the clause number in a numbering definition, never
                # as text — so without this the editor cannot tell clause 4.2
                # from a loose paragraph. -1 means "not numbered".
                "list_level": _list_level(para),
            })
            p_idx += 1
        elif tag == "tbl":
            from docx.table import Table

            table = Table(el, d)
            blocks.append({
                "kind": "table",
                "index": t_idx,
                "rows": [[c.text for c in r.cells] for r in table.rows],
            })
            t_idx += 1
    return blocks


def _set_paragraph_text(para, text: str) -> None:
    """Replace a paragraph's words while keeping as much formatting as possible.

    Word splits a sentence across runs and gives each its own formatting — the
    NDA has a clause with 10 runs and bold on 5 of them, marking defined terms.
    Collapsing to a single run made that whole clause bold, which is how an
    edit silently damaged a contract.

    So: when the text is unchanged, touch nothing. When only one run's text
    changed, rewrite that run alone. Only a change that cannot be attributed
    to a single run falls back to collapsing, and even then the first run's
    formatting is kept rather than the paragraph's default.
    """
    if para.text == text:
        return  # untouched — do not rewrite runs for nothing

    runs = list(para.runs)
    if len(runs) > 1:
        old = para.text
        # Find the single changed span: the common prefix and suffix bound it.
        pre = 0
        while pre < min(len(old), len(text)) and old[pre] == text[pre]:
            pre += 1
        suf = 0
        while (
            suf < min(len(old), len(text)) - pre
            and old[len(old) - 1 - suf] == text[len(text) - 1 - suf]
        ):
            suf += 1
        change_end = len(old) - suf  # end of the changed span in the OLD text

        # If one run covers that whole span, the edit is that run's alone and
        # every other run — with its own bold, italic, spacing — is untouched.
        pos = 0
        for r in runs:
            r_start, r_end = pos, pos + len(r.text)
            if r_start <= pre and change_end <= r_end:
                head = r.text[: pre - r_start]
                tail = r.text[change_end - r_start :]
                r.text = head + text[pre : len(text) - suf] + tail
                return
            pos = r_end

    # Fall back: rewrite as one run, keeping run[0]'s formatting.
    for r in runs[1:]:
        r._element.getparent().remove(r._element)
    if para.runs:
        para.runs[0].text = text
    elif text:
        para.add_run(text)


def _clone_source(block: dict, para_blocks: List[dict], originals, new_elements):
    """Which existing paragraph a new one should copy its formatting from.

    A new clause has to come from somewhere — a bare paragraph carries no
    numbering, and Word would leave it unnumbered in the middle of a numbered
    run. The best source is an existing paragraph at the SAME level, because
    that is what the author asked for: a clause at depth 1 should look like the
    other clauses at depth 1, not like whatever happens to sit above it.

    Falling back to "the previous paragraph" alone gets this wrong at the top
    of the document, where the previous paragraph is the title — which is how
    an inserted clause silently became a Heading 1.
    """
    want_level = block.get("list_level", -1)
    want_heading = bool(block.get("heading"))

    # Prefer a real paragraph matching the requested shape.
    for other in para_blocks:
        idx = other.get("index")
        if idx is None or other.get("new"):
            continue
        if not (0 <= int(idx) < len(originals)):
            continue
        if (other.get("list_level", -1) == want_level
                and bool(other.get("heading")) == want_heading):
            return originals[int(idx)]._p

    # Nothing matches: take a plain body paragraph over a heading, so an
    # inserted line defaults to prose rather than to a title.
    for other in para_blocks:
        idx = other.get("index")
        if idx is None or other.get("new"):
            continue
        if not (0 <= int(idx) < len(originals)):
            continue
        if not other.get("heading") and other.get("list_level", -1) < 0:
            return originals[int(idx)]._p

    if new_elements:
        return new_elements[-1]
    return originals[0]._p if originals else None


def _apply_structural(blob: bytes, blocks: List[dict]) -> bytes:
    """Rebuild the body's paragraph order from a payload that adds or removes.

    Paragraphs are MOVED, never recreated: an existing paragraph keeps the very
    XML element it had, so its style, numbering, indentation and spacing come
    along untouched. A new paragraph is a deep copy of the one it was added
    after, which is what makes an inserted clause inherit that clause's
    numbering — Word then renumbers the whole run itself, because the number
    was never text to begin with.

    Deleting is the dangerous direction, so it is the narrow one: an element is
    removed only when the payload omits an index it previously sent. Tables are
    never moved or removed here — they are addressed separately and by
    position, and a reordering payload has no way to express one.
    """
    from docx.text.paragraph import Paragraph

    d = Docx(io.BytesIO(blob))
    body = d.element.body
    originals = list(d.paragraphs)

    para_blocks = [b for b in blocks if b.get("kind") == "paragraph"]

    # Anchor: where the paragraph run sits among the body's children, so
    # rebuilding it doesn't move the tables or the final sectPr.
    first_p = originals[0]._p if originals else None
    anchor = first_p.getprevious() if first_p is not None else None

    # Detach every existing paragraph; survivors are put back in the new order.
    for p in originals:
        p._p.getparent().remove(p._p)

    new_elements = []
    for b in para_blocks:
        idx = b.get("index")
        is_new = idx is None or b.get("new")
        if not is_new and 0 <= int(idx) < len(originals):
            el = originals[int(idx)]._p
        else:
            src = _clone_source(b, para_blocks, originals, new_elements)
            if src is None:
                continue
            el = copy.deepcopy(src)
        new_elements.append(el)

    for el in new_elements:
        if anchor is None:
            body.insert(0, el)
        else:
            anchor.addnext(el)
        anchor = el

    # Now write each block's content into the element that is finally its own.
    for b, el in zip(para_blocks, new_elements):
        try:
            para = Paragraph(el, d)
            if b.get("html") is not None:
                html_to_runs(para, b["html"])
            elif b.get("text") is not None:
                _set_paragraph_text(para, b["text"])
        except Exception:
            log.exception("could not write paragraph %s", b.get("index"))

    # Tables still go by position — they are not part of the reordering.
    tables = d.tables
    for b in blocks:
        if b.get("kind") != "table":
            continue
        try:
            i = int(b["index"])
            if not (0 <= i < len(tables)):
                continue
            tbl = tables[i]
            for r_i, row in enumerate(b.get("rows") or []):
                if r_i >= len(tbl.rows):
                    break
                cells = tbl.rows[r_i].cells
                for c_i, text in enumerate(row):
                    if c_i >= len(cells):
                        break
                    if cells[c_i].paragraphs:
                        _set_paragraph_text(cells[c_i].paragraphs[0], text)
                        for extra in cells[c_i].paragraphs[1:]:
                            _set_paragraph_text(extra, "")
        except Exception:
            log.exception("could not apply table %s", b.get("index"))

    out = io.BytesIO()
    d.save(out)
    return out.getvalue()


def dropped_placeholders(before: bytes, after: bytes) -> List[str]:
    """Placeholders the edit removed.

    The realistic accident: someone rewrites a clause and the
    `{{ vendor_name }}` that lived inside it goes with the old wording. Nothing
    raises — docxtpl renders a missing name as blank — so every generated
    contract would quietly carry a hole. The caller warns before publishing.
    """
    from app.services.agreements import placeholders_in

    return sorted(placeholders_in(before) - placeholders_in(after))


def apply_blocks(blob: bytes, blocks: List[dict]) -> bytes:
    """Write edited text back into the same document.

    Two shapes are accepted. A payload whose paragraph indexes are all
    existing ones is applied POSITIONALLY, as it always was: a block the
    caller did not send is left exactly as it was, so a partial payload
    cannot blank the rest of the contract.

    A payload that adds or removes paragraphs is applied as the FULL new
    order — see `_apply_structural`. The distinction matters because
    positional writing is only safe while the count is fixed; once a clause
    is inserted, every later index would point one paragraph off and quietly
    scramble the contract.
    """
    d = Docx(io.BytesIO(blob))
    paras = d.paragraphs
    tables = d.tables

    para_blocks = [b for b in blocks if b.get("kind") == "paragraph"]
    sent = {int(b["index"]) for b in para_blocks if b.get("index") is not None}
    added = any(b.get("index") is None or b.get("new") for b in para_blocks)
    removed = sent != set(range(len(paras)))
    # An empty payload is the one case that means "nothing to do" rather than
    # "delete everything" — the editor always sends the whole document, so a
    # payload with no blocks at all is a caller that has nothing to say.
    if blocks and (added or removed):
        return _apply_structural(blob, blocks)

    for b in blocks:
        try:
            if b.get("kind") == "paragraph":
                i = int(b["index"])
                if 0 <= i < len(paras):
                    # `html` carries the inline marks; `text` is the older,
                    # formatting-blind payload. Falling back to the per-run
                    # text path rather than to html_to_runs matters — the
                    # latter would read plain text as "no marks anywhere" and
                    # strip every bold in the paragraph.
                    if b.get("html") is not None:
                        html_to_runs(paras[i], b["html"])
                    else:
                        _set_paragraph_text(paras[i], b.get("text", ""))
            elif b.get("kind") == "table":
                i = int(b["index"])
                if 0 <= i < len(tables):
                    tbl = tables[i]
                    for r_i, row in enumerate(b.get("rows") or []):
                        if r_i >= len(tbl.rows):
                            break
                        cells = tbl.rows[r_i].cells
                        for c_i, text in enumerate(row):
                            if c_i >= len(cells):
                                break
                            cell = cells[c_i]
                            if cell.paragraphs:
                                _set_paragraph_text(cell.paragraphs[0], text)
                                # A cell can hold several paragraphs; the edit
                                # is one string, so the rest are cleared rather
                                # than left as stale duplicates.
                                for extra in cell.paragraphs[1:]:
                                    _set_paragraph_text(extra, "")
        except Exception:
            log.exception("could not apply block %s", b.get("index"))
            continue

    out = io.BytesIO()
    d.save(out)
    return out.getvalue()
