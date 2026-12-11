"""Swap the placeholder brand (Acme) for a client's brand across this repo.

The code ships with neutral placeholder names. Run this once per client fork:

    python scripts/rebrand.py \
        --product "Nimbus HR" \
        --company "Nimbus Technologies" \
        --company2 "Nimbus Services" \
        --short "Nimbus" \
        --slug nimbus \
        --domain nimbus.io \
        [--dry-run]

Placeholder -> flag:
    "Acme One"        -> --product   (the app's name: titles, emails, reports)
    "Acme Software"   -> --company   (primary legal entity / outward-facing company)
    "Acme Solutions"  -> --company2  (second legal entity seeded for offers; defaults to --company)
    "Acme"            -> --short     (short name in prose: "Open in Acme")
    "acme"            -> --slug      (asset and bucket names, lowercase wordmark)
    "example.com"     -> --domain    (all hosts and mailboxes: one., crm-backend., hr@, ...)

Images are not regenerated; replace the files listed in BRANDING.md.
Legal identifiers (CIN/PAN/TAN/GSTIN, addresses, signatories) are placeholders
in alembic/versions/0138_offers.py, 0139_offers_terms.py and
app/services/agreements.py; set the client's real values there, or edit the
legal entities in the admin UI after the first migration.
"""
import argparse
import os
import re

SKIP_DIRS = {".git", "node_modules", ".next", "venv", "venv313", ".venv", "__pycache__", "out"}
TEXT_EXT = {".py", ".ts", ".tsx", ".js", ".jsx", ".json", ".md", ".html", ".yml", ".yaml", ".txt", ".css",
            ".svg", ".webmanifest", ".ini", ".toml", ".cfg", ".config", ".conf", ".sh", ".example", ".sql", ""}
# Sample data that merely happens to say Acme; leave it alone.
PROTECTED = ["Acme Corp"]
SELF = os.path.abspath(__file__)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--product", required=True)
    ap.add_argument("--company", required=True)
    ap.add_argument("--company2")
    ap.add_argument("--short", required=True)
    ap.add_argument("--slug", required=True)
    ap.add_argument("--domain", required=True)
    ap.add_argument("--root", default=os.path.dirname(os.path.dirname(SELF)))
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", a.slug):
        ap.error("--slug must be lowercase letters, digits and dashes")

    pairs = [
        ("Acme One", a.product),
        ("Acme Software", a.company),
        ("Acme Solutions", a.company2 or a.company),
        ("ACME", a.slug.upper().replace("-", "_")),
        ("Acme", a.short),
        ("acme", a.slug),
        ("example.com", a.domain),
    ]
    changed = renamed = 0
    for dp, dns, fns in os.walk(a.root):
        dns[:] = [d for d in dns if d not in SKIP_DIRS]
        for fn in fns:
            p = os.path.join(dp, fn)
            if os.path.abspath(p) == SELF or fn == "BRANDING.md":
                continue
            if os.path.splitext(fn)[1] not in TEXT_EXT and not fn.startswith(".env"):
                continue
            try:
                src = open(p, encoding="utf-8").read()
            except (UnicodeDecodeError, OSError):
                continue
            out = src
            for i, prot in enumerate(PROTECTED):
                out = out.replace(prot, f"\x00{i}\x00")
            for old, new in pairs:
                out = out.replace(old, new)
            for i, prot in enumerate(PROTECTED):
                out = out.replace(f"\x00{i}\x00", prot)
            if out != src:
                changed += 1
                print("edit  ", os.path.relpath(p, a.root))
                if not a.dry_run:
                    with open(p, "w", encoding="utf-8") as fh:
                        fh.write(out)
    for dp, dns, fns in os.walk(a.root):
        dns[:] = [d for d in dns if d not in SKIP_DIRS]
        for fn in fns:
            if "acme" in fn:
                new = fn.replace("acme", a.slug)
                renamed += 1
                print("rename", os.path.relpath(os.path.join(dp, fn), a.root), "->", new)
                if not a.dry_run:
                    os.rename(os.path.join(dp, fn), os.path.join(dp, new))
    print(f"{'would change' if a.dry_run else 'changed'} {changed} files, renamed {renamed}")


if __name__ == "__main__":
    main()
