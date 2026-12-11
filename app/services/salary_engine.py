"""Turn a salary template + an annual CTC into the annexure table.

Pure functions. The router passes the template rows (already merged with
component definitions) and the offer's options; the result is frozen onto
the offer so a later template change never rewrites an issued letter.

Rules (from the two real Acme letters, 2026-09-16):
- basic = % of CTC, HRA = % of basic, transport = % of CTC, special = balance
- employer PF = 12% of min(basic, ₹15,000 × 12) — the statutory ceiling
- Professional Tax stays INSIDE CTC as a fixed annual line (the product owner's call)
- exactly one `balance` line absorbs rounding so the table always sums to CTC
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

PF_WAGE_CEILING_MONTHLY = 15_000
PF_RATE = 0.12


@dataclass
class Row:
    code: str
    name: str
    kind: str                 # earning | employer_contribution | deduction | one_time
    calc: str                 # fixed_annual | pct_ctc | pct_basic | pct_of | balance | pf_employer | pf_employee
    value: Optional[float]
    ref_code: Optional[str]
    part_of_ctc: bool
    variable: bool
    show_when_zero: bool
    sort: int = 0


def rows_from_template(tpl) -> list[Row]:
    """ORM SalaryTemplate → engine rows, applying per-template overrides."""
    out: list[Row] = []
    for r in sorted(tpl.rows, key=lambda x: x.sort):
        c = r.component
        out.append(Row(
            code=c.code, name=c.name, kind=c.kind,
            calc=r.calc_override or c.calc,
            value=r.value_override if r.value_override is not None else c.value,
            ref_code=c.ref_code, part_of_ctc=c.part_of_ctc, variable=c.variable,
            show_when_zero=c.show_when_zero, sort=r.sort,
        ))
    return out


def rows_from_snapshot(snapshot: list[dict]) -> list[Row]:
    return [Row(**{k: r.get(k) for k in Row.__dataclass_fields__}) for r in snapshot]


def snapshot_rows(rows: list[Row]) -> list[dict]:
    return [r.__dict__.copy() for r in rows]


def _r(x: float) -> int:
    return int(round(x))


def compute(rows: list[Row], ctc_annual: int, *, epf: bool = True) -> dict[str, Any]:
    """Annual + monthly amount per line. Deductions that are NOT part of CTC are
    listed separately. Skips PF lines when the offer has EPF off."""
    ctc = int(ctc_annual)
    amounts: dict[str, int] = {}
    active = [r for r in rows if not (not epf and r.calc in ("pf_employer", "pf_employee"))]

    # pass 1: anything that depends only on CTC or a constant
    for r in active:
        if r.calc == "pct_ctc":
            amounts[r.code] = _r(ctc * (r.value or 0) / 100)
        elif r.calc == "fixed_annual":
            amounts[r.code] = _r(r.value or 0)
    # pass 2: % of basic / % of another line
    basic = amounts.get("basic", 0)
    for r in active:
        if r.calc == "pct_basic":
            amounts[r.code] = _r(basic * (r.value or 0) / 100)
        elif r.calc == "pct_of":
            amounts[r.code] = _r(amounts.get(r.ref_code or "", 0) * (r.value or 0) / 100)
    # pass 3: statutory PF on the ceiling
    pf_base = min(basic, PF_WAGE_CEILING_MONTHLY * 12)
    for r in active:
        if r.calc in ("pf_employer", "pf_employee"):
            amounts[r.code] = _r(pf_base * (r.value or PF_RATE * 100) / 100)
    # pass 4: the balance line closes the CTC
    balance_rows = [r for r in active if r.calc == "balance"]
    fixed_in_ctc = sum(amounts.get(r.code, 0) for r in active if r.part_of_ctc and r.calc != "balance")
    if balance_rows:
        amounts[balance_rows[0].code] = ctc - fixed_in_ctc
        for extra in balance_rows[1:]:
            amounts[extra.code] = 0

    lines, deductions = [], []
    for r in active:
        annual = amounts.get(r.code, 0)
        if annual == 0 and not r.show_when_zero and r.calc != "balance":
            continue
        item = {"code": r.code, "name": r.name, "kind": r.kind, "annual": annual, "monthly": _r(annual / 12),
                "part_of_ctc": r.part_of_ctc, "variable": r.variable}
        (lines if r.part_of_ctc else deductions).append(item)

    total = sum(l["annual"] for l in lines)
    warnings = []
    if total != ctc:
        warnings.append(f"Components sum to {total:,}, not the CTC {ctc:,} — add a balance line to the template")
    if balance_rows and amounts.get(balance_rows[0].code, 0) < 0:
        warnings.append("Fixed components exceed the CTC — the balance line went negative")
    gross_monthly = sum(l["monthly"] for l in lines if l["kind"] == "earning")
    # what lands in the bank before income tax: earnings less PT-style deductions inside CTC and the employee's own PF
    net_monthly = gross_monthly - sum(l["monthly"] for l in lines if l["kind"] == "deduction") - sum(d["monthly"] for d in deductions)
    return {
        "ctc_annual": ctc, "ctc_monthly": _r(ctc / 12),
        "lines": lines, "deductions": deductions,
        "gross_monthly": gross_monthly,
        "employee_deductions_monthly": sum(d["monthly"] for d in deductions),
        "net_monthly_estimate": net_monthly,
        "basic_annual": basic, "pf_wage_base_annual": pf_base if epf else 0,
        "warnings": warnings,
    }


# ── words ───────────────────────────────────────────────────────────────────

_ONES = ["", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve",
         "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen"]
_TENS = ["", "", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"]


def _below_thousand(n: int) -> str:
    parts = []
    if n >= 100:
        parts.append(f"{_ONES[n // 100]} hundred"); n %= 100
    if n >= 20:
        parts.append(_TENS[n // 10] + (f"-{_ONES[n % 10]}" if n % 10 else "")); n = 0
    if 0 < n < 20:
        parts.append(_ONES[n])
    return " ".join(parts)


def inr_words(amount: int) -> str:
    """Indian numbering: 10,50,000 → 'Ten lakh fifty thousand'."""
    n = int(amount)
    if n == 0:
        return "Zero"
    parts = []
    for label, div in (("crore", 10_000_000), ("lakh", 100_000), ("thousand", 1_000)):
        q, n = divmod(n, div)
        if q:
            parts.append(f"{_below_thousand(q)} {label}")
    if n:
        parts.append(_below_thousand(n))
    words = " ".join(parts).strip()
    return words[0].upper() + words[1:]


def inr(amount: Optional[float]) -> str:
    """₹10,50,000 with Indian grouping."""
    if amount is None:
        return "—"
    n = int(round(amount)); neg = n < 0; n = abs(n)
    s = str(n)
    if len(s) > 3:
        head, tail = s[:-3], s[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:]); head = head[:-2]
        if head:
            groups.insert(0, head)
        s = ",".join(groups) + "," + tail
    return ("-" if neg else "") + "₹" + s
