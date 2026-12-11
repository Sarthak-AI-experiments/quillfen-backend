"""Keep the client out of what vendors receive.

A requirement's title is the vendor email's subject and the portal heading;
the team sometimes types the client into it ("AI Scientist - Persistent").
scrub_client() removes the client's name — and its distinctive first word — and
tidies the separators left behind. Descriptions are not scrubbed: mentioning a
client there is a deliberate choice the team may make.
"""
import re

_GENERIC = {"the", "india", "global", "tech", "technologies", "solutions", "systems", "software",
            "services", "labs", "group", "ltd", "llp", "inc", "pvt", "private", "limited", "llc", "co"}


def client_terms(client_name: str | None) -> list[str]:
    """The strings that identify a client: the full name, and its first word
    when that word is distinctive (4+ letters, not a generic company word)."""
    name = (client_name or "").strip()
    if not name:
        return []
    terms = [name]
    first = re.split(r"[\s,.\-–—(]+", name)[0]
    if len(first) >= 4 and first.lower() not in _GENERIC and first.lower() != name.lower():
        terms.append(first)
    return terms


def mentions_client(text: str | None, client_name: str | None) -> bool:
    t = (text or "").lower()
    return any(term.lower() in t for term in client_terms(client_name))


def scrub_client(text: str | None, client_name: str | None) -> str | None:
    if not text:
        return text
    out = text
    for term in sorted(client_terms(client_name), key=len, reverse=True):
        out = re.sub(rf"(?i)(?<![A-Za-z0-9]){re.escape(term)}(?![A-Za-z0-9])", "", out)
    # Separators left dangling: "AI Scientist - " → "AI Scientist"; "() " → ""; "@ " → ""
    out = re.sub(r"\(\s*\)|\[\s*\]", "", out)
    out = re.sub(r"\s*(?:[-–—|/@:]|for|at|with)\s*$", "", out, flags=re.I)
    out = re.sub(r"^\s*(?:[-–—|/@:])\s*", "", out)
    out = re.sub(r"\s*[-–—|/]\s*[-–—|/]\s*", " - ", out)
    out = re.sub(r"\s{2,}", " ", out).strip(" -–—|/:,")
    return out or text.strip()
