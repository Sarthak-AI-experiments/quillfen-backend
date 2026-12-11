"""HR letters: payload shapes, context building and rendering.

payload per kind (JSON on letters.payload):
  appointment: designation, department, reporting_manager, work_location{label,address,kind}, place_of_posting,
               employment_type (permanent|fixed_term), fixed_term_end, joining_date, probation_months,
               notice_probation_days, notice_days, ctc_annual, epf, variable_components[{name,amount,cadence}],
               template_id, letter_note,
               and for the Employment Agreement (Annexure A): father_name, date_of_birth, address, phone,
               onboarding_months, lock_in_months (all optional; anything left empty prints as a rule to fill
               by hand — the agreement's wording itself is fixed)
  increment:   current_designation, new_designation, department, reason (annual_review|promotion|retention),
               effective_date, old_ctc_annual, new_ctc_annual (== ctc_annual for the engine), epf,
               variable_components, template_id, letter_note
  relieving:   designation, department, joining_date, resignation_date, last_working_day,
               notice (served|pay_in_lieu|waived), fnf (within_30_days|processed_on), fnf_date
  experience:  designation, department, joining_date, last_working_day, designations[{title,from,to}],
               role_summary, conduct (satisfactory|omit)
  relocation_consent: designation, department — the PAN India deployment and relocation consent the
               employee signs; the wording is fixed and there is no company sign-off
"""
from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any, Optional

from app.services.offer_letter import _env, _fmt, _logo_data_uri, CADENCE_WORDS, variable_sentence, variable_paragraphs, split_display
from app.services.salary_engine import inr, inr_words

KINDS = ("appointment", "increment", "relieving", "experience", "relocation_consent")
REF_PREFIX = {"appointment": "APT", "increment": "IL", "relieving": "RL", "experience": "EL", "relocation_consent": "RC"}
TEMPLATE = {k: f"{k}_letter.html" for k in KINDS}
PAY_KINDS = ("appointment", "increment")


def _d(v: Any) -> Optional[date]:
    if not v:
        return None
    if isinstance(v, date):
        return v
    return date.fromisoformat(str(v)[:10])


def tenure_text(start: Optional[date], end: Optional[date]) -> str:
    if not start or not end:
        return "—"
    months = (end.year - start.year) * 12 + (end.month - start.month) + (1 if end.day >= start.day else 0)
    y, m = divmod(max(months, 0), 12)
    parts = [f"{y} year{'s' if y != 1 else ''}"] if y else []
    if m or not parts:
        parts.append(f"{m} month{'s' if m != 1 else ''}")
    return " and ".join(parts)


def variables_of(p: dict, components: dict | None = None) -> list[dict]:
    out = []
    for v in p.get("variable_components") or []:
        amt = int(v.get("amount") or 0)
        if amt > 0:
            comp = (components or {}).get(v.get("code") or "") or (components or {}).get((v.get("name") or "").strip().lower())
            out.append({"name": v.get("name") or "Variable pay", "code": v.get("code") or getattr(comp, "code", None), "amount": amt, "amount_fmt": inr(amt),
                        "retention_months": v.get("retention_months"), "cadence": CADENCE_WORDS.get(v.get("cadence") or "", v.get("cadence")),
                        "text": variable_sentence(v, comp)})
    return out


def build_context(*, letter, entity, annexure: Optional[dict], offer_ref: Optional[str] = None, components: dict | None = None) -> dict:
    p = dict(letter.payload or {})
    first = (letter.subject_name or "").strip().split(" ")[0] or "there"
    ctx: dict[str, Any] = {
        "letter": letter, "entity": entity, "p": p,
        "subject": {"name": letter.subject_name, "first_name": first, "email": letter.subject_email},
        "letter_date": _fmt(letter.letter_date or (letter.generated_at.date() if letter.generated_at else date.today())),
        "logo_src": _logo_data_uri(entity.logo_asset), "offer_ref": offer_ref,
        "annexure": annexure, "variables": variables_of(p, components),
        "variable_paragraphs": variable_paragraphs(variables_of(p, components), None)[0],
    }
    if letter.kind in PAY_KINDS:
        fixed = int(p.get("ctc_annual") or 0)
        ctx.update(split_display(ctx["variables"], annexure, fixed))
        ctx.update({"work_location": p.get("work_location"), "joining_date": _fmt(_d(p.get("joining_date"))),
                    "fixed_term_end": _fmt(_d(p.get("fixed_term_end"))) if p.get("fixed_term_end") else None})
    if letter.kind == "appointment":
        ctx["agreement"] = {"father_name": p.get("father_name"), "dob": _fmt(_d(p.get("date_of_birth"))) if p.get("date_of_birth") else None,
                            "address": p.get("address"), "phone": p.get("phone"),
                            "onboarding_months": p.get("onboarding_months"), "lock_in_months": p.get("lock_in_months")}
    if letter.kind == "increment":
        old = int(p.get("old_ctc_annual") or 0)
        total = ctx["total_ctc_annual"]
        inc = total - old
        eff = _d(p.get("effective_date"))
        ctx.update({"old_ctc": inr(old), "increase_fmt": inr(inc), "increase_pct": f"{(inc / old * 100):.1f}" if old else "—",
                    "effective_date": _fmt(eff), "arrears": bool(eff and eff < date.today())})
    if letter.kind in ("relieving", "experience"):
        j, l = _d(p.get("joining_date")), _d(p.get("last_working_day"))
        ctx.update({"joining_date": _fmt(j), "last_working_day": _fmt(l), "resignation_date": _fmt(_d(p.get("resignation_date"))),
                    "fnf_date": _fmt(_d(p.get("fnf_date"))) if p.get("fnf_date") else None, "tenure": tenure_text(j, l)})
        for d in p.get("designations") or []:
            d["from_fmt"] = _fmt(_d(d.get("from"))) if d.get("from") else ""
            d["to_fmt"] = _fmt(_d(d.get("to"))) if d.get("to") else ""
    return ctx


def render_letter_html(kind: str, **ctx) -> str:
    return _env.get_template(TEMPLATE[kind]).render(**ctx)


def render_letter_pdf(kind: str, **ctx) -> bytes:
    from weasyprint import HTML
    return HTML(string=render_letter_html(kind, **ctx), base_url=".").write_pdf()
