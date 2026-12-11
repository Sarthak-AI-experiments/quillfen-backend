"""HTML/CSS-based resume renderer.

Source of truth = a Jinja2 HTML template per layout.
LLM emits structured JSON → renderer fills template → HTML preview AND PDF.

This replaces the docxtpl flow for new templates. The old docx flow remains
in place for any existing DB-registered templates that still expect docx.
"""
from __future__ import annotations

import base64
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional

from jinja2 import Environment, FileSystemLoader, select_autoescape

log = logging.getLogger(__name__)

# Templates live alongside the app code. Each template is one .html file,
# referenced by its filename (without extension) as the `template_code`.
_TPL_DIR = Path(__file__).resolve().parent.parent / "templates" / "resume"
_ASSET_DIR = _TPL_DIR / "assets"

_env = Environment(
    loader=FileSystemLoader(str(_TPL_DIR)),
    autoescape=select_autoescape(["html"]),
    trim_blocks=True,
    lstrip_blocks=True,
)


@dataclass
class Template:
    code: str
    name: str
    description: str
    file: str  # filename inside _TPL_DIR


# Registry of HTML templates. Keep this in code for now; promote to DB later
# if a recruiter-facing template manager becomes a feature.
TEMPLATES: Dict[str, Template] = {
    "nss_qa": Template(
        code="nss_qa",
        name="NSS — QA / Engineering",
        description="NSS-branded two-column layout. Header with logo, profile sidebar, "
                    "looped project blocks, footer with company URL.",
        file="nss_qa.html",
    ),
    "appinventiv": Template(
        code="appinventiv",
        name="Appinventiv — Landscape",
        description="Appinventiv 16:9 landscape layout. Page 1 hero + summary + domain "
                    "sidebar, page 2 KRA + skills grid, one page per project with "
                    "Summary/Responsibilities/Tech-stack meta block.",
        file="appinventiv.html",
    ),
    "house": Template(
        code="house",
        name="House — Plain",
        description="House plain layout — no graphics. Centred header (name over "
                    "'role | skills | experience'), caps section headings with a navy "
                    "rule, Professional Summary bullets, Technical Skills as "
                    "label: value lines, looped projects with the duration set right "
                    "on the heading line then Description / Tech Stack / bullets, "
                    "and a single-line education entry.",
        file="house.html",
    ),
    "zs": Template(
        code="zs",
        name="ZS — Assessment Form",
        description="ZS submission format. Page 1 is a Candidate Assessment Form "
                    "(key/value table: name, skillset, YOE, contact, current company, "
                    "notice, availability, ZS history, primary/secondary skills). "
                    "Page 2+ is the resume: centred header, Professional Summary, "
                    "Skill Set table (Technologies/Technical/OS/Tools/Frameworks/"
                    "Databases), Work Experience grouped by employer with each "
                    "Project block carrying Description, Responsibilities bullets "
                    "and Tech Stack.",
        file="zs.html",
    ),
}


def list_templates() -> list[Template]:
    return list(TEMPLATES.values())


def get_template(code: str) -> Optional[Template]:
    return TEMPLATES.get(code)


def _data_uri(path: Path) -> str:
    """Read an asset file and return a base64 data: URI. Lets the rendered
    HTML be self-contained (no external image fetches)."""
    if not path.exists():
        return ""
    suffix = path.suffix.lower().lstrip(".")
    mime = {"png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg", "svg": "image/svg+xml"}.get(suffix, "application/octet-stream")
    b64 = base64.b64encode(path.read_bytes()).decode("ascii")
    return f"data:{mime};base64,{b64}"


import re as _re


def _normalize(s: str) -> str:
    return _re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()


def _is_new(text: str, source_norm: str) -> bool:
    """Heuristic: a bullet is 'new' if at least 4 of its content words don't
    appear in the source. Short bullets (<5 words) need 2 misses."""
    if not text or not source_norm:
        return False
    words = [w for w in _normalize(text).split() if len(w) >= 4]
    if not words:
        return False
    misses = sum(1 for w in words if w not in source_norm)
    threshold = 2 if len(words) < 5 else 4
    return misses >= threshold


def _mark_new_content(resume: dict, original_text: str) -> dict:
    """Return a copy of `resume` where bullets/skills that don't appear in the
    original CV text are wrapped with <mark>…</mark>. The template renders
    these as highlighted so the reader can see what the LLM added."""
    src = _normalize(original_text)
    out = dict(resume)

    # bullets in experience
    new_exp = []
    for j in (out.get("experience") or []):
        nj = dict(j)
        nj["bullets"] = [
            f"<mark>{b}</mark>" if _is_new(b, src) else b
            for b in (j.get("bullets") or [])
        ]
        new_exp.append(nj)
    if new_exp:
        out["experience"] = new_exp

    # skills (flat list)
    skills = out.get("skills") or []
    out["skills"] = [
        f"<mark>{s}</mark>" if _normalize(s) and _normalize(s) not in src else s
        for s in skills
    ]

    # skills_grouped values: mark individual comma-split items
    grouped = []
    for row in (out.get("skills_grouped") or []):
        label = row.get("label", "")
        value = row.get("value", "") or ""
        marked_items = []
        for item in [v.strip() for v in value.split(",") if v.strip()]:
            if _normalize(item) and _normalize(item) not in src:
                marked_items.append(f"<mark>{item}</mark>")
            else:
                marked_items.append(item)
        grouped.append({"label": label, "value": ", ".join(marked_items)})
    if grouped:
        out["skills_grouped"] = grouped

    return out


_SENT_SPLIT = _re.compile(r"(?<=[.!?])\s+(?=[A-Z(])")


def _normalize_bullets(b) -> list[str]:
    """Accept whatever shape the LLM emitted and return a list of short bullets.
    - list[str]: returned as-is, trimmed.
    - str: split on sentence boundaries (so a paragraph becomes 3-5 bullets).
    """
    if not b:
        return []
    if isinstance(b, list):
        return [str(x).strip() for x in b if str(x).strip()]
    if isinstance(b, str):
        text = b.strip()
        # Multi-sentence paragraph → split. Otherwise return single item.
        parts = [p.strip() for p in _SENT_SPLIT.split(text) if p.strip()]
        return parts or [text]
    return [str(b)]


def _normalize_experience(resume: dict) -> dict:
    """Coerce common LLM mishaps:
       - `bullets` returned as a paragraph → split into bullets.
       - work-history items wrongly placed in `projects` → promote to `experience`.
    Returns a NEW dict; doesn't mutate input."""
    out = dict(resume)
    exp = []
    for j in (out.get("experience") or []):
        nj = dict(j)
        nj["bullets"] = _normalize_bullets(j.get("bullets"))
        exp.append(nj)
    # Detect work-history disguised as projects: items with description but
    # no employer-style fields → leave alone. Items that have title-like content
    # in the description and look more like an employment block stay in projects.
    # (We only normalize bullets; promotion would require heuristics that risk
    # false positives. The schema/prompt change is the primary fix.)
    out["experience"] = exp
    return out


def _build_context(template_code: str, resume: dict) -> dict:
    """Template-specific context augmentation. e.g. NSS embeds the company logo."""
    resume = _normalize_experience(resume)
    ctx = dict(resume)  # shallow copy; LLM JSON shape lines up with template variables
    if template_code == "nss_qa":
        ctx["logo_data_uri"] = _data_uri(_ASSET_DIR / "nss_logo.png")
    elif template_code == "appinventiv":
        ctx["logo_data_uri"] = _data_uri(_ASSET_DIR / "appinventiv_logo.png")
        ctx["br_stamp_data_uri"] = _data_uri(_ASSET_DIR / "appinventiv_stamp.png")
    elif template_code == "zs":
        # ZS banner sits above the assessment table on page 1. Accept either
        # .jpg (source docx ships a JPEG) or .png. Empty string if neither is
        # present — the template falls back to a plain title-only header so
        # layout stays intact.
        banner_uri = ""
        for fname in ("zs_banner.jpg", "zs_banner.jpeg", "zs_banner.png"):
            uri = _data_uri(_ASSET_DIR / fname)
            if uri:
                banner_uri = uri
                break
        ctx["banner_data_uri"] = banner_uri
    # Years experience: derive a friendly string if not provided.
    if not ctx.get("years_experience") and ctx.get("experience"):
        try:
            ctx["years_experience"] = f"{len(ctx['experience'])} engagements"
        except Exception:
            pass
    return ctx


def render_html(template_code: str, resume: dict, *, original_text: str | None = None) -> str:
    """Render `resume` through the named HTML template.

    When `original_text` is provided, content not present in the source is
    wrapped in <mark> tags so the preview can highlight what was added/changed.
    """
    tpl_meta = TEMPLATES.get(template_code)
    if not tpl_meta:
        raise ValueError(f"Unknown HTML template: {template_code!r}")
    tpl = _env.get_template(tpl_meta.file)
    payload = _mark_new_content(resume, original_text) if original_text else resume
    ctx = _build_context(template_code, payload)
    return tpl.render(**ctx)


def render_pdf(template_code: str, resume: dict) -> bytes:
    """Render `resume` to PDF.

    - appinventiv: print via headless Chromium (Playwright). The fixed-pixel
      1440×810 design renders pixel-perfectly there; WeasyPrint mangles the
      scaling.
    - everything else: WeasyPrint (already installed, smaller footprint).
    """
    html = render_html(template_code, resume)
    if template_code == "appinventiv":
        return _render_pdf_chromium(html)
    from weasyprint import HTML
    return HTML(string=html, base_url=str(_TPL_DIR)).write_pdf()


def _render_pdf_chromium(html: str) -> bytes:
    """Print HTML to PDF via headless Chromium. To guarantee one .page div =
    one paper page (with absolute-positioned corner brackets and logo aligned
    to the page edges), we split the HTML into per-page documents, render
    each as a single-page PDF, and concatenate.

    `sync_playwright` cannot run inside an asyncio loop, so we offload to a
    thread when called from FastAPI handlers."""
    def _work() -> bytes:
        return _render_pdf_chromium_sync(html)

    try:
        import asyncio
        asyncio.get_running_loop()
        in_loop = True
    except RuntimeError:
        in_loop = False
    if not in_loop:
        return _work()
    import concurrent.futures
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as ex:
        return ex.submit(_work).result()


_PAGE_RE = _re.compile(r'<div class="page">(.*?)</div>\s*(?=<!--|<div class="page">|</body>)', _re.DOTALL)


def _split_into_per_page_docs(html: str) -> list[str]:
    """Pull each `<div class="page">…</div>` block out of the rendered HTML
    and wrap it in its own minimal HTML document with the same <head>.
    Returns a list of full HTML strings, one per page."""
    head_match = _re.search(r"<head>(.*?)</head>", html, _re.DOTALL)
    head = head_match.group(0) if head_match else "<head></head>"
    pages = _PAGE_RE.findall(html)
    if not pages:
        return [html]
    docs: list[str] = []
    for content in pages:
        docs.append(
            f'<!doctype html><html lang="en">{head}<body>'
            f'<div class="page">{content}</div>'
            f'</body></html>'
        )
    return docs


def _render_pdf_chromium_sync(html: str) -> bytes:
    from playwright.sync_api import sync_playwright
    docs = _split_into_per_page_docs(html)
    pdf_bytes_list: list[bytes] = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        try:
            page = browser.new_page()
            for doc in docs:
                page.set_content(doc, wait_until="load")
                # Explicit width/height in inches matches @page size: 1440px 810px
                # at 96 dpi → 15in × 8.4375in. Forcing width+height bypasses
                # Chromium's tendency to add a stray second page from sub-pixel
                # overflow.
                pdf_bytes_list.append(
                    page.pdf(
                        print_background=True,
                        width="1440px",
                        height="810px",
                        margin={"top": "0", "right": "0", "bottom": "0", "left": "0"},
                    )
                )
        finally:
            browser.close()
    if len(pdf_bytes_list) == 1:
        return pdf_bytes_list[0]
    # Merge with pypdf
    import io
    from pypdf import PdfWriter, PdfReader
    writer = PdfWriter()
    for b in pdf_bytes_list:
        reader = PdfReader(io.BytesIO(b))
        for p in reader.pages:
            writer.add_page(p)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()
