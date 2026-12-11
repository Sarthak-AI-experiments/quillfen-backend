"""Inline formatting for email copy.

The same contract the agreement-template editor uses (services/template_edit):
a strict allowlist of inline marks, everything else escaped to its text. A
paste from Word or a website cannot smuggle styling — or a script — into an
email, and the layout stays the template's job rather than the author's.

Two hardenings the audit added:

- Marks are BALANCED on output. An admin who types "<strong>Friday" and forgets
  the close would otherwise bold the entire rest of the email card; a stray
  "</em>" could close one of the template's own tags. Opens are tracked on a
  stack, stray closes dropped, unclosed marks closed at the end of the string.

- Links only resolve for OUR hosts. The lead is not purely admin copy: notify()
  appends user-written content (discussion text), and a JD title lands in the
  heading — so an <a> in the input may come from a user or a vendor. Escaping
  everything again would kill the feature; instead the href must point at one
  of the caller's trusted hosts (or mailto:), and anything else is stripped to
  its words. The worst a hostile author can do is link to our own app.
"""
import re
from typing import Iterable, Optional
from urllib.parse import urlsplit

from markupsafe import Markup, escape

# Tag -> the tag we emit. Aliases collapse so <b> and <strong> mean one thing.
_ALLOWED = {
    "strong": "strong", "b": "strong",
    "em": "em", "i": "em",
    "u": "u",
}
_TAG_RE = re.compile(r"<(/?)(strong|b|em|i|u)\s*/?>", re.I)
_LINK_RE = re.compile(r'<a\s+href="([^"]*)"[^>]*>(.*?)</a>', re.I | re.S)
_ANY_TAG_RE = re.compile(r"<[^>]+>")


def _host_allowed(href: str, link_hosts: Iterable[str]) -> bool:
    href = href.strip()
    if href.lower().startswith("mailto:"):
        return True
    if not re.match(r"^https?://", href, re.I):
        return False        # javascript:, data:, protocol-relative — never
    host = (urlsplit(href).hostname or "").lower()
    return any(host == h or host.endswith("." + h) for h in link_hosts if h)


def sanitize_inline(source: Optional[str], *, link_hosts: Iterable[str] = ()) -> Markup:
    """Escaped HTML, keeping only the allowed inline marks and trusted links.

    Returns Markup, so the caller can render it without Jinja re-escaping —
    everything inside has already been escaped or explicitly allowed.
    """
    if not source:
        return Markup("")

    out: list[str] = []
    pos = 0
    for m in _LINK_RE.finditer(source):
        out.append(str(_marks_only(source[pos:m.start()])))
        href, inner = m.group(1), m.group(2)
        if _host_allowed(href, link_hosts):
            out.append(
                f'<a href="{escape(href.strip())}" style="color:#0d7377;">'
                f"{_marks_only(inner)}</a>"
            )
        else:
            out.append(str(_marks_only(inner)))   # keep the words, drop the link
        pos = m.end()
    out.append(str(_marks_only(source[pos:])))
    return Markup("".join(out))


def _marks_only(source: str) -> Markup:
    """Escape everything, keeping the allowed marks — balanced on the way out."""
    out: list[str] = []
    stack: list[str] = []
    pos = 0

    def text(chunk: str) -> None:
        if chunk:
            out.append(str(Markup("<br>").join(escape(p) for p in chunk.split("\n"))))

    for m in _TAG_RE.finditer(source):
        text(source[pos:m.start()])
        closing, tag = m.group(1), _ALLOWED[m.group(2).lower()]
        if closing:
            if tag in stack:
                # Close everything opened above it too, so nesting stays valid.
                while stack:
                    t = stack.pop()
                    out.append(f"</{t}>")
                    if t == tag:
                        break
            # A close with no matching open is simply dropped.
        else:
            stack.append(tag)
            out.append(f"<{tag}>")
        pos = m.end()
    text(source[pos:])
    while stack:                      # an open the author forgot to close
        out.append(f"</{stack.pop()}>")
    return Markup("".join(out))


def to_plain_text(source: Optional[str]) -> str:
    """The same copy with the marks removed, for the plain-text alternative."""
    if not source:
        return ""
    text = _LINK_RE.sub(lambda m: f"{m.group(2)} ({m.group(1)})", source)
    return _ANY_TAG_RE.sub("", text)
