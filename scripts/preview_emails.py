#!/usr/bin/env python
"""Render every email variant to HTML files you can open in a browser.

The email audit that produced the audience work was done by reading code and
guessing at output. This makes that unnecessary: one command writes every
registry kind (with its sample context) plus one of each hand-built family,
then an index.html linking them all.

    python scripts/preview_emails.py            -> /tmp/brand-emails/index.html
    python scripts/preview_emails.py --out DIR

No database, no network, no mail sent — pure rendering.
"""
import argparse
import html as html_mod
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.services.email_templates import render_notification          # noqa: E402
from app.services.notification_registry import REGISTRY               # noqa: E402
from app.services.invite_emails import build_invite_email             # noqa: E402
from app.services.report_emails import build_report_email, severity_tone  # noqa: E402

APP = "https://one.example.com"


def _kind_samples() -> list[tuple[str, str, str, str]]:
    """(group, name, html, text) for every registered kind, using the sample
    context the Studio already keeps for its editor previews."""
    out = []
    for kind, kd in sorted(REGISTRY.items()):
        ctx = dict(kd.sample_context or {})
        def r(t):
            if not t:
                return None
            try:
                from jinja2 import Template
                return Template(t).render(**ctx)
            except Exception:
                return t
        html, text = render_notification(
            audience="internal",
            heading=r(kd.heading_tmpl) or kd.label,
            lead=r(kd.lead_tmpl),
            recipient_name="Ankit",
            cta_url=f"{APP}/admin",
            cta_label=kd.cta_label,
            prefs_url=f"{APP}/admin/settings/notifications",
            tone=kd.tone, badge=kd.badge, kind_label=kd.label,
            stat=(str(ctx.get(kd.stat_key)), kd.stat_label) if kd.stat_key and ctx.get(kd.stat_key) else None,
            preheader=r(kd.subject_tmpl),
        )
        out.append((f"registry · {kd.module}", kind, html, text))
    return out


def _handbuilt_samples() -> list[tuple[str, str, str, str]]:
    """One of each family that does NOT come from the registry."""
    out = []

    # Candidate rejection — deliberately the plainest mail we send.
    h, t = render_notification(
        audience="candidate", heading="Thank you for your time", recipient_name="Ankit",
        lead=("Thank you for taking the time to interview with us. After careful "
              "consideration, we won't be moving forward at this time.\n\n"
              "We were genuinely impressed, and we'd like to stay in touch."),
        preheader="An update on your application",
        sender_name="Alex Morgan", sender_email="admin@example.com",
        unsubscribe_url=f"{APP}/api/unsubscribe?e=x&s=y",
    )
    out.append(("external · candidate", "candidate_rejection", h, t))

    # Screening invite — branded, because it asks the reader to act.
    h, t = render_notification(
        audience="candidate", heading="Your screening interview", recipient_name="Ankit",
        lead="You've been invited to a short AI-assisted screening interview for Senior Java Developer.",
        details=[("Role", "Senior Java Developer"), ("Takes about", "20 minutes")],
        cta_url=f"{APP}/screen?token=x", cta_label="Join your interview",
        note="The link works for 7 days and can be used once.", note_label="Before you start",
        unsubscribe_url=f"{APP}/api/unsubscribe?e=x&s=y",
    )
    out.append(("external · candidate", "ai_screen_invite", h, t))

    # Vendor share.
    h, t = render_notification(
        audience="vendor", heading="SAP CPI Consultant", recipient_name="Priya",
        lead="We have an open requirement that may suit your bench.",
        details=[("Rate", "₹1,20,000 / month")],
        note="6+ years on SAP CPI, Bangalore, hybrid.", note_label="Requirement",
        cta_url=f"{APP}/vendor-portal?t=x", cta_label="Share profiles",
        badge="📋", sender_name="Alex Morgan", sender_email="jd-abc@reply.example.com",
        unsubscribe_url=f"{APP}/api/unsubscribe?e=x&s=y",
    )
    out.append(("external · vendor", "vendor_requirement_share", h, t))

    # Invites.
    for kind, resent in (("user_invite", False), ("user_invite", True), ("onboarding_invite", False)):
        _s, h, t = build_invite_email(
            kind=kind, name="Ankit Jangra", invite_link=f"{APP}/invite/accept?token=x",
            expires_days=7, inviter_name="Alex Morgan", inviter_email="admin@example.com",
            resent=resent,
        )
        out.append(("external · invite", kind + ("_resent" if resent else ""), h, t))

    # Reports, at each severity.
    for label, n in (("calm", 0), ("warning", 3), ("danger", 25)):
        h, t = build_report_email(
            heading="Weekly data hygiene",
            lead="Accounts and contacts needing attention.",
            details=[("Initrode Corp", "untouched 60+ days"), ("Globex Corp", "missing phone")],
            stat=(str(n), "records to review"),
            tone=severity_tone(n, danger_at=25), badge="🧹",
            cta_url=f"{APP}/admin/companies", cta_label="Open Companies",
        )
        out.append(("system · report", f"hygiene_report[{label}]", h, t))
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="/tmp/brand-emails")
    args = ap.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    samples = _kind_samples() + _handbuilt_samples()
    rows = []
    seen: set[str] = set()
    for group, name, h, t in samples:
        # A few kinds appear both in the registry and as a hand-built sample
        # (candidate_rejection, the invites). Keep both — the point is to see
        # what each path actually renders.
        slug = name
        if slug in seen:
            slug = f"{name}__{group.split(' · ')[0]}"
        seen.add(slug)
        (out / f"{slug}.html").write_text(h, encoding="utf-8")
        (out / f"{slug}.txt").write_text(t, encoding="utf-8")
        rows.append(
            f'<tr><td>{html_mod.escape(group)}</td>'
            f'<td><code>{html_mod.escape(name)}</code></td>'
            f'<td><a href="{slug}.html" target="preview">html</a></td>'
            f'<td><a href="{slug}.txt" target="preview">text</a></td></tr>'
        )

    index = f"""<!doctype html><meta charset="utf-8"><title>Acme email previews</title>
<style>
 body{{font:14px/1.5 -apple-system,Segoe UI,Helvetica,Arial,sans-serif;margin:0;display:flex;height:100vh}}
 .list{{width:420px;overflow:auto;border-right:1px solid #ddd;padding:16px}}
 table{{border-collapse:collapse;width:100%}} td{{padding:4px 8px;border-bottom:1px solid #f0f0f0}}
 code{{font:12px ui-monospace,Menlo,monospace}} h1{{font-size:15px;margin:0 0 12px}}
 iframe{{flex:1;border:0}}
 p.hint{{color:#666;font-size:12px}}
</style>
<div class="list">
  <h1>Email previews — {len(samples)} variants</h1>
  <p class="hint">Switch your OS to dark mode and reload a preview to check the dark layer.</p>
  <table>{''.join(rows)}</table>
</div>
<iframe name="preview" src="{samples[0][1]}.html"></iframe>
"""
    (out / "index.html").write_text(index, encoding="utf-8")
    print(f"wrote {len(samples)} previews -> {out / 'index.html'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
