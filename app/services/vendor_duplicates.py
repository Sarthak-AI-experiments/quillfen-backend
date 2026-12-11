"""Is this vendor already here? Four signals, weighted by how sure they make us.

  block  — same GSTIN or PAN: the same legal entity, full stop.
  strong — same email domain or website domain (free-mail domains ignored).
  weak   — a similar company name once the generic words are stripped.

Several people scout vendors in parallel; the point is to surface the vendor
that already exists, with its owner, so the second person adds a contact to
it instead of creating a twin. Callers warn on strong/weak and only stop on
block.
"""
import re
from difflib import SequenceMatcher
from typing import Optional

from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.models.company import Company, CompanyContact
from app.models.user import User

FREE_MAIL = {
    "gmail.com", "googlemail.com", "yahoo.com", "yahoo.in", "yahoo.co.in", "outlook.com", "hotmail.com", "live.com",
    "rediffmail.com", "rediff.com", "protonmail.com", "proton.me", "icloud.com", "me.com", "aol.com", "zoho.com", "ymail.com",
}
GENERIC = {
    "pvt", "private", "ltd", "limited", "llp", "llc", "inc", "co", "company", "corp", "corporation", "the", "and", "&",
    "technologies", "technology", "tech", "solutions", "solution", "systems", "system", "services", "service", "software",
    "consulting", "consultants", "consultancy", "staffing", "recruitment", "recruiters", "hr", "global", "india", "international",
    "group", "labs", "infotech", "info", "digital", "innovations", "enterprises", "ventures",
}


def is_free_mail(email: Optional[str]) -> bool:
    e = (email or "").strip().lower()
    return "@" in e and e.rsplit("@", 1)[1] in FREE_MAIL


FREE_MAIL_MESSAGE = "Vendors register with a company email address — personal mailboxes (gmail, yahoo, outlook, hotmail, rediff…) aren't accepted."


def email_domain(email: Optional[str]) -> Optional[str]:
    e = (email or "").strip().lower()
    if "@" not in e:
        return None
    d = e.rsplit("@", 1)[1]
    return None if d in FREE_MAIL or not d else d


def site_domain(url: Optional[str]) -> Optional[str]:
    u = (url or "").strip().lower()
    if not u:
        return None
    u = re.sub(r"^[a-z]+://", "", u).split("/")[0].split("?")[0]
    u = u[4:] if u.startswith("www.") else u
    return u or None


def name_key(name: Optional[str]) -> str:
    toks = re.findall(r"[a-z0-9]+", (name or "").lower())
    kept = [t for t in toks if t not in GENERIC]
    return " ".join(kept or toks)


def names_similar(a: Optional[str], b: Optional[str]) -> float:
    ka, kb = name_key(a), name_key(b)
    if not ka or not kb:
        return 0.0
    if ka == kb:
        return 1.0
    sa, sb = set(ka.split()), set(kb.split())
    if sa and sb and (sa <= sb or sb <= sa):
        return 0.92
    return SequenceMatcher(None, ka, kb).ratio()


def find_vendor_duplicates(db: Session, *, email: Optional[str] = None, website: Optional[str] = None,
                           name: Optional[str] = None, gstin: Optional[str] = None, pan: Optional[str] = None,
                           exclude_company_id: Optional[str] = None, exclude_registration_id: Optional[str] = None) -> dict:
    dom = email_domain(email)
    site = site_domain(website)
    g = (gstin or "").strip().upper() or None
    p = (pan or "").strip().upper() or None

    vendors = (db.query(Company).filter(Company.company_type == "vendor", Company.deleted_at.is_(None))
               .filter(Company.id != exclude_company_id) if exclude_company_id else
               db.query(Company).filter(Company.company_type == "vendor", Company.deleted_at.is_(None))).all()
    contact_domains: dict[str, set[str]] = {}
    if dom:
        for cid, cemail in db.query(CompanyContact.company_id, CompanyContact.email).filter(CompanyContact.email.isnot(None)).all():
            d = email_domain(cemail)
            if d:
                contact_domains.setdefault(cid, set()).add(d)

    hits: list[dict] = []
    for v in vendors:
        reasons: list[tuple[str, str]] = []   # (strength, reason)
        cf = v.custom_fields or {}
        if g and (cf.get("gstin") or "").strip().upper() == g:
            reasons.append(("block", f"same GSTIN {g}"))
        if p and (cf.get("pan") or "").strip().upper() == p:
            reasons.append(("block", f"same PAN {p}"))
        if dom:
            vdoms = {email_domain(v.spoc_email), email_domain(v.primary_email), site_domain(v.website)} | contact_domains.get(v.id, set())
            if dom in vdoms:
                reasons.append(("strong", f"same email domain {dom}"))
        if site:
            vsite = site_domain(v.website)
            if vsite and (vsite == site or vsite == email_domain(f"x@{site}")):
                reasons.append(("strong", f"same website {site}"))
            elif dom and vsite == dom:
                reasons.append(("strong", f"their website is {dom}"))
        if name:
            score = names_similar(name, v.name)
            if score >= 0.82 and not any(r[0] != "weak" for r in reasons):
                reasons.append(("weak", f"similar name ({int(score * 100)}%)"))
        if reasons:
            order = {"block": 0, "strong": 1, "weak": 2}
            reasons.sort(key=lambda r: order[r[0]])
            hits.append({"company_id": v.id, "name": v.name, "status": v.status, "owner_id": v.owner_id,
                         "spoc_name": v.spoc_name, "spoc_email": v.spoc_email, "website": v.website,
                         "strength": reasons[0][0], "reasons": [r[1] for r in reasons]})

    # In-flight registrations by anyone — the "someone already invited them" case.
    regs_out: list[dict] = []
    try:
        from app.models.vendor_registration import VendorRegistration
        q = db.query(VendorRegistration).filter(VendorRegistration.status.in_(("invited", "submitted", "changes_requested")))
        if exclude_registration_id:
            q = q.filter(VendorRegistration.id != exclude_registration_id)
        for r in q.all():
            pl = r.payload or {}
            rname = (pl.get("company") or {}).get("legal_name") or r.company_hint
            reasons = []
            rdom = email_domain(r.contact_email) or email_domain((pl.get("contacts") or {}).get("spoc_email"))
            if dom and rdom == dom:
                reasons.append(("strong", f"same email domain {dom}"))
            if g and ((pl.get("commercials") or {}).get("gstin") or "").strip().upper() == g:
                reasons.append(("block", f"same GSTIN {g}"))
            if name and rname and names_similar(name, rname) >= 0.82 and not reasons:
                reasons.append(("weak", "similar name"))
            if reasons:
                regs_out.append({"registration_id": r.id, "name": rname, "contact_email": r.contact_email, "status": r.status,
                                 "invited_by": r.invited_by, "strength": reasons[0][0], "reasons": [x[1] for x in reasons]})
    except Exception:
        pass

    uids = {h["owner_id"] for h in hits if h.get("owner_id")} | {r["invited_by"] for r in regs_out if r.get("invited_by")}
    names = dict(db.query(User.id, User.name).filter(User.id.in_(uids)).all()) if uids else {}
    for h in hits:
        h["owner_name"] = names.get(h.pop("owner_id"))
    for r in regs_out:
        r["invited_by_name"] = names.get(r.pop("invited_by"))
    order = {"block": 0, "strong": 1, "weak": 2}
    hits.sort(key=lambda h: order[h["strength"]])
    regs_out.sort(key=lambda h: order[h["strength"]])
    return {"vendors": hits, "registrations": regs_out,
            "verdict": "block" if any(h["strength"] == "block" for h in hits + regs_out)
                       else "strong" if any(h["strength"] == "strong" for h in hits + regs_out)
                       else "weak" if hits or regs_out else "none"}
