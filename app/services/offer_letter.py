"""Render an Offer row to the PDF the candidate receives.

Context is built from the entity row (letterhead, footer, signatory,
documents checklist), the candidate, the offer's frozen annexure and the
optional extras (variable lines, joining bonus). Logos are embedded as data
URIs so the PDF never depends on a network fetch.
"""
from __future__ import annotations

import base64
import calendar
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

from jinja2 import Environment, FileSystemLoader, select_autoescape

from app.services.salary_engine import inr, inr_words

_TPL_DIR = Path(__file__).resolve().parent.parent / "templates" / "legal" / "jinja"
_ASSET_DIR = Path(__file__).resolve().parent.parent / "templates" / "legal" / "assets"

_env = Environment(loader=FileSystemLoader(str(_TPL_DIR)), autoescape=select_autoescape(["html"]),
                   trim_blocks=True, lstrip_blocks=True)
_env.filters["inr"] = inr
_env.filters["inr_plain"] = lambda v: inr(v).replace("₹", "")

CADENCE_WORDS = {"monthly": "monthly", "quarterly": "quarterly", "half_yearly": "half-yearly", "annually": "annually",
                 "on_completion": "on successful completion of your contract term"}
DEFAULT_VARIABLE_TEXT = ("The variable pay includes {name} of up to {amount} per year{cadence_clause}, linked to your performance "
                         "and the company's results. It is part of your CTC but not of your fixed monthly pay.")


def variable_sentence(v: dict, comp=None) -> str:
    """The letter's paragraph for one variable component — the component's own sentence
    (Settings → Components) with {name} {amount} {cadence} {months} filled in, else the generic one."""
    amount = inr(int(v.get("amount") or 0))
    cadence = CADENCE_WORDS.get(v.get("cadence") or "", v.get("cadence") or "")
    text = (getattr(comp, "letter_text", None) or "").strip() or DEFAULT_VARIABLE_TEXT
    monthly = inr(round(int(v.get("amount") or 0) / 12))
    return (text.replace("{name}", v.get("name") or "variable pay").replace("{amount}", amount).replace("{amount_monthly}", monthly)
                .replace("{cadence}", cadence or "as applicable").replace("{cadence_clause}", f", paid {cadence}" if cadence else "")
                .replace("{months}", str(v.get("retention_months") or 18)))


def _fmt(d: Optional[date]) -> str:
    return d.strftime("%d %B %Y") if d else "—"


def _month_end(d: date) -> date:
    return d.replace(day=calendar.monthrange(d.year, d.month)[1])


def _add_months(d: date, n: int) -> date:
    m = d.month - 1 + n
    y = d.year + m // 12
    m = m % 12 + 1
    return date(y, m, min(d.day, calendar.monthrange(y, m)[1]))


def bonus_payouts(joining: date, bonus: dict[str, Any]) -> list[dict[str, Any]]:
    """Dated instalments for the joining bonus.
    schedule: first_payroll | split | on_joining | custom (payouts given)."""
    amount = int(bonus.get("amount") or 0)
    if amount <= 0:
        return []
    schedule = bonus.get("schedule") or "first_payroll"
    if schedule == "custom" and bonus.get("payouts"):
        out = []
        for p in bonus["payouts"]:
            d = p.get("date")
            d = date.fromisoformat(d) if isinstance(d, str) else d
            out.append({"date": d.isoformat() if d else None, "amount": int(p.get("amount") or 0),
                        "label": f"On {_fmt(d)}" if d else "As agreed"})
        return out
    if schedule == "on_joining":
        return [{"date": joining.isoformat(), "amount": amount, "label": f"On your date of joining, {_fmt(joining)}"}]
    n = max(1, int(bonus.get("installments") or 1)) if schedule == "split" else 1
    first_payroll = _month_end(joining)
    per = amount // n
    out = []
    for i in range(n):
        d = _month_end(_add_months(first_payroll, i))
        amt = per if i < n - 1 else amount - per * (n - 1)
        out.append({"date": d.isoformat(), "amount": amt,
                    "label": f"With the {['first','second','third','fourth','fifth','sixth'][i] if i < 6 else str(i+1)+'th'} monthly payroll ({_fmt(d)})"})
    return out


def _short(d: Optional[str]) -> str:
    return date.fromisoformat(d).strftime("%d %b %Y") if d else "a date to be agreed"


def schedule_text(payouts: list[dict[str, Any]]) -> str:
    """One clause for the letter: 'with your first monthly payroll (31 Oct 2026)' or
    '₹20,000 with each of your first three monthly payrolls (31 Oct, 30 Nov and 31 Dec 2026)'."""
    if not payouts:
        return ""
    if len(payouts) == 1:
        p = payouts[0]
        return p["label"][0].lower() + p["label"][1:]
    amounts = {p["amount"] for p in payouts}
    dates = [date.fromisoformat(p["date"]) for p in payouts if p.get("date")]
    if len(amounts) == 1 and len(dates) == len(payouts):
        words = ["two", "three", "four", "five", "six"]
        n = words[len(payouts) - 2] if len(payouts) - 2 < len(words) else str(len(payouts))
        same_year = len({d.year for d in dates}) == 1
        ds = [d.strftime("%d %b") if same_year and i < len(dates) - 1 else d.strftime("%d %b %Y") for i, d in enumerate(dates)]
        return f"as {inr(payouts[0]['amount'])} with each of your first {n} monthly payrolls ({', '.join(ds[:-1])} and {ds[-1]})"
    words = ["two", "three", "four", "five", "six"]
    n = words[len(payouts) - 2] if len(payouts) - 2 < len(words) else str(len(payouts))
    if len(dates) == len(payouts):
        return f"in {n} instalments with your first {n} monthly payrolls (the schedule is in Annexure A)"
    return "in instalments: " + "; ".join(f"{inr(p['amount'])} on {_short(p.get('date'))}" for p in payouts)


def _logo_data_uri(asset: Optional[str]) -> Optional[str]:
    if not asset:
        return None
    path = _ASSET_DIR / asset
    if not path.exists():
        return None
    mime = "image/svg+xml" if path.suffix.lower() == ".svg" else "image/png"
    return f"data:{mime};base64,{base64.b64encode(path.read_bytes()).decode()}"


def split_display(variables: list[dict], annexure: dict | None, fixed_annual: int) -> dict:
    """How the annexure reads (Satish 2026-09-17): the Retention Bonus is fixed monthly pay, so it sits inside
    the fixed block and the Fixed CTC total; only the incentives are 'variable, up to'."""
    retention = [v for v in variables if v.get("code") == "retention_bonus"]
    incentives = [v for v in variables if v.get("code") != "retention_bonus"]
    ret_total = sum(v["amount"] for v in retention)
    inc_total = sum(v["amount"] for v in incentives)
    fixed_total = int(fixed_annual) + ret_total
    monthly_base = int((annexure or {}).get("ctc_monthly") or round(fixed_annual / 12))
    return {
        "retention_items": [{**v, "monthly": round(v["amount"] / 12)} for v in retention],
        "incentives": incentives,
        "fixed_total_annual": fixed_total, "fixed_total_monthly": monthly_base + round(ret_total / 12),
        "fixed_ctc": inr(fixed_total), "variable_total": inc_total, "variable_total_fmt": inr(inc_total),
        "total_ctc_annual": fixed_total + inc_total, "total_ctc": inr(fixed_total + inc_total), "total_ctc_words": inr_words(fixed_total + inc_total),
    }


def variable_paragraphs(variables: list[dict], bonus: dict | None) -> tuple[list[str], bool]:
    """Letter paragraphs for variable pay. Components that follow the same rule share one
    sentence (Satish 2026-09-17): the two incentives, and the Retention Bonus with the Joining
    Bonus (one retention period, both repayable in full). Returns (paragraphs, bonus_merged)."""
    by = {v.get("code"): v for v in variables if v.get("code")}
    used: set[str] = set()
    out: list[str] = []
    proj, onsite = by.get("project_incentive"), by.get("onsite_incentive")
    if proj and onsite:
        # "Performance Variable" (Satish 2026-09-28): one component for Developers and Business Developers, so the
        # condition is the role's targets, not a deployment
        out.append(f"The variable pay includes a Performance Variable of up to {proj['amount_fmt']} a year, paid {proj['cadence'] or 'monthly'} "
                   f"against the performance targets agreed for your role, and an On-Site Incentive of up to {onsite['amount_fmt']} "
                   f"a year, paid {onsite['cadence'] or 'monthly'} while you work from the client's location.")
        used |= {"project_incentive", "onsite_incentive"}
    ret = by.get("retention_bonus")
    bonus_merged = False
    if ret and bonus:
        months = int(ret.get("retention_months") or bonus.get("clawback_months") or 18)
        bonus["clawback_months"] = months
        monthly = inr(round(ret["amount"] / 12))
        out.append(f"You will also receive a Joining Bonus of {bonus['amount_fmt']}, paid {bonus['schedule_text']}, and a Retention Bonus of "
                   f"{monthly} a month ({ret['amount_fmt']} a year), paid with your salary from your date of joining. Both are tied to a retention "
                   f"period of {months} months: if you resign or are dismissed for cause before completing it, the full amounts paid under them are "
                   f"repayable and may be recovered from your final settlement.")
        used.add("retention_bonus"); bonus_merged = True
    for v in variables:
        if v.get("code") in used:
            continue
        out.append(v["text"])
    return out, bonus_merged


def build_context(*, offer, entity, candidate_name: str, annexure: dict[str, Any], components: dict | None = None, candidate_email: str | None = None,
                  candidate_phone: str | None = None) -> dict[str, Any]:
    first = (candidate_name or "").strip().split(" ")[0] or "Candidate"
    variables = []
    for v in (offer.variable_components or []):
        amt = int(v.get("amount") or 0)
        if amt <= 0:
            continue
        comp = (components or {}).get(v.get("code") or "") or (components or {}).get((v.get("name") or "").strip().lower())
        variables.append({"name": v.get("name") or v.get("code", "Variable pay"), "code": v.get("code") or getattr(comp, "code", None),
                          "amount": amt, "amount_fmt": inr(amt), "retention_months": v.get("retention_months"),
                          "cadence": CADENCE_WORDS.get(v.get("cadence") or "", v.get("cadence")), "basis": v.get("basis"),
                          "text": variable_sentence(v, comp)})
    variable_total = sum(v["amount"] for v in variables)
    total_ctc = int(offer.ctc_annual) + variable_total
    bonus = None
    if offer.joining_bonus and int(offer.joining_bonus.get("amount") or 0) > 0:
        payouts = bonus_payouts(offer.joining_date, offer.joining_bonus)
        bonus = {"amount": int(offer.joining_bonus["amount"]), "amount_fmt": inr(offer.joining_bonus["amount"]),
                 "payouts": payouts, "schedule_text": schedule_text(payouts),
                 "clawback_months": int(offer.joining_bonus.get("clawback_months") or entity.default_clawback_months or 12)}
    paragraphs, bonus_merged = variable_paragraphs(variables, bonus)
    return {
        "offer": offer, "entity": entity,
        "candidate": {"name": candidate_name, "first_name": first, "email": candidate_email},
        "letter_date": _fmt(offer.generated_at.date() if offer.generated_at else datetime.now(timezone.utc).date()),
        "joining_date": _fmt(offer.joining_date), "validity_date": _fmt(offer.validity_date),
        "fixed_term_end": _fmt(offer.fixed_term_end) if offer.fixed_term_end else None,
        "ctc": inr(offer.ctc_annual), "ctc_words": inr_words(offer.ctc_annual),
        **split_display(variables, annexure, int(offer.ctc_annual)),
        "work_location": offer.work_location or None,
        "annexure": annexure, "variables": variables, "bonus": bonus,
        "variable_paragraphs": paragraphs, "bonus_merged": bonus_merged,
        "logo_src": _logo_data_uri(entity.logo_asset),
        "agreement": _agreement_particulars(getattr(offer, "agreement", None), candidate_phone),
    }


def _agreement_particulars(a: dict | None, candidate_phone: str | None) -> dict[str, Any]:
    """What the Employment Agreement (Annexure A) prints for the person; empty values print as rules."""
    a = a or {}
    dob = a.get("date_of_birth")
    return {"father_name": a.get("father_name"), "dob": _fmt(date.fromisoformat(str(dob)[:10])) if dob else None,
            "address": a.get("address"), "phone": a.get("phone") or candidate_phone,
            "onboarding_months": a.get("onboarding_months"), "lock_in_months": a.get("lock_in_months")}


def render_offer_html(**ctx) -> str:
    return _env.get_template("offer_letter_v2.html").render(**ctx)


def render_offer_pdf(**ctx) -> bytes:
    from weasyprint import HTML
    return HTML(string=render_offer_html(**ctx), base_url=str(_TPL_DIR)).write_pdf()
