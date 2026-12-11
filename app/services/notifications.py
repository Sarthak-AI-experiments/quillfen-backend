"""Per-user notification helper. Don't notify the actor about their own action.

`also_email=True` additionally sends a transactional email via SES to each
recipient's address. Email failures don't roll back the in-app notify rows.

Each user can opt out per-kind via `users.notification_prefs`:
    {"<kind>": {"in_app": false, "email": false}}
Defaults: in_app=True, email follows the caller's `also_email` flag.
"""
import logging
from html import escape as html_escape
from typing import Optional, Iterable
from sqlalchemy.orm import Session

from app.models.notification import Notification
from app.models.user import User


log = logging.getLogger(__name__)


def _user_pref(prefs: dict, kind: str, channel: str, fallback: bool) -> bool:
    """Resolve a per-user pref. Missing kind/channel → fallback."""
    if not isinstance(prefs, dict):
        return fallback
    k = prefs.get(kind)
    if not isinstance(k, dict):
        return fallback
    v = k.get(channel)
    return bool(v) if isinstance(v, bool) else fallback


def _user_email_mode(prefs: dict, kind: str) -> str:
    """'instant' | 'digest' | 'off'. Backward-compatible with the boolean
    email pref: email=False means off; anything unset means instant."""
    if not isinstance(prefs, dict):
        return "instant"
    k = prefs.get(kind)
    if not isinstance(k, dict):
        return "instant"
    mode = k.get("email_mode")
    if mode in ("instant", "digest", "off"):
        return mode
    return "off" if k.get("email") is False else "instant"


def notify(
    db: Session,
    *,
    user_ids: Iterable[str],
    actor_id: Optional[str],
    kind: str,
    title: str,
    body: Optional[str] = None,
    entity_type: Optional[str] = None,
    entity_id: Optional[str] = None,
    payload: Optional[dict] = None,
    also_email: bool = False,
    email_link_path: Optional[str] = None,  # e.g. "/admin/attendance/team" — appended to frontend_url
    email_body: Optional[str] = None,  # full body for the email; falls back to `body`. In-app stays concise.
    email_subject: Optional[str] = None,        # defaults to `title`
    email_details: Optional[list[tuple[str, str]]] = None,  # label/value rows in the email body
    email_note: Optional[str] = None,           # quoted note block (e.g. a manager's reason, verbatim)
    email_note_label: str = "Note",
    email_cta_label: str = "Open in Acme",
    email_dedupe_key: Optional[str] = None,     # idempotency key; recipient id is appended per row
    in_app_dedupe_window_hours: Optional[int] = None,  # skip an identical in-app row posted within this window
    email_batch_minutes: int = 0,               # hold rows briefly so the drain can batch per recipient
    bd_copy: bool = True,                       # False for reminders/digests — BD only monitors real actions
    party_targets: Optional[dict] = None,       # {"approver": [ids], ...} — filtered by the kind's party settings
    email_context: Optional[dict] = None,       # placeholder values for the kind's subject/heading/lead templates
    email_action_links: Optional[dict] = None,  # uid -> (label, url): per-recipient action link under the CTA
    include_actor: bool = False,
    # Makes the email repliable: a per-recipient token address that routes the
    # reply back into the app. notify() previously never set Reply-To at all,
    # which is why none of the registry kinds could accept a reply.
    reply_purpose: Optional[str] = None,
    reply_entity: Optional[tuple[str, str]] = None,
    reply_context: Optional[dict] = None,
    # Shown in the email body so the reader knows a reply does something.
    reply_hint: Optional[str] = None,
) -> int:
    """Returns the number of in-app notifications written. Email is best-effort.

    By default the actor is dropped from `user_ids` — you don't notify someone
    about their own action. Set `include_actor=True` for events where the actor
    should still receive a confirmation (e.g. an admin who self-approves their
    own leave should still get the 'leave approved' email)."""
    from app.services.notification_settings import get_effective, render_kind_email

    # Org-level control plane: kind on/off, channels, recipient parties.
    eff = get_effective(db, kind)
    if not eff["enabled"]:
        return 0
    if party_targets:
        allowed = set(eff["parties"])
        user_ids = [
            uid
            for party, ids in party_targets.items()
            if party in allowed
            for uid in (ids or [])
            if uid
        ]

    if include_actor:
        targets = list({uid for uid in user_ids if uid})
    else:
        targets = [uid for uid in set(filter(None, user_ids)) if uid != actor_id]
    # A BD-copy kind (e.g. a new requirement the creator assigned to themself,
    # leaving no other recipient) must still reach the BD inbox.
    from app.services.notification_registry import REGISTRY as _REG0
    _kd0 = _REG0.get(kind)
    bd_only = bool(also_email and bd_copy and _kd0 is not None and _kd0.bd_copy)
    if not targets and not bd_only:
        return 0

    rows = (
        db.query(User.id, User.email, User.name, User.notification_prefs)
        .filter(User.id.in_(targets))
        .all()
    )
    info_by_user = {r[0]: (r[1], r[2], r[3] or {}) for r in rows}

    in_app_written = 0
    if eff["in_app"]:
        # Repeat runs of a recurring job (daily nudges, reminders) shouldn't
        # stack identical rows in the bell. The email path has its own dedupe
        # key; this is the in-app equivalent.
        recent_dupes: set[str] = set()
        if in_app_dedupe_window_hours:
            from datetime import datetime as _dt, timedelta as _td, timezone as _tz
            since = _dt.now(_tz.utc) - _td(hours=in_app_dedupe_window_hours)
            recent_dupes = {
                r[0] for r in db.query(Notification.user_id).filter(
                    Notification.user_id.in_(targets),
                    Notification.kind == kind,
                    Notification.title == title,
                    Notification.created_at >= since,
                ).all()
            }
        for uid in targets:
            if uid in recent_dupes:
                continue
            info = info_by_user.get(uid)
            prefs = info[2] if info else {}
            if _user_pref(prefs, kind, "in_app", True):
                db.add(Notification(
                    user_id=uid, kind=kind, title=title, body=body,
                    entity_type=entity_type, entity_id=entity_id, payload=payload,
                ))
                in_app_written += 1
        if in_app_written:
            db.commit()

    if also_email and eff["email"]:
        from app.services.email import send_email
        from app.services.email_outbox import queue_email
        from app.services.email_templates import render_notification
        from app.config import get_settings

        settings = get_settings()
        fe = settings.frontend_url.rstrip("/")
        link_url = f"{fe}{email_link_path}" if email_link_path else None
        prefs_url = f"{fe}/admin/settings/notifications"
        # Registry/override templates (rendered with email_context) win over
        # the ad-hoc args; args remain the fallback for un-curated kinds.
        tpl = render_kind_email(db, kind, email_context) if email_context is not None else {}
        # Visual identity from the registry (tone colors, badge, hero stat).
        from app.services.notification_registry import REGISTRY as _REG
        _kd = _REG.get(kind)
        v_tone = _kd.tone if _kd else "info"
        v_badge = _kd.badge if _kd else None
        v_kind_label = _kd.label if _kd else None
        v_stat = None
        if _kd and _kd.stat_key and email_context and email_context.get(_kd.stat_key) not in (None, ""):
            v_stat = (str(email_context[_kd.stat_key]), _kd.stat_label or _kd.stat_key)
        subject = tpl.get("subject") or email_subject or title
        heading = tpl.get("heading") or title
        # A curated lead template is the opening line; a call-site email_body
        # (per-item lists, discussion text) is real content, not a fallback —
        # keep it after the lead instead of dropping it.
        lead_tpl = tpl.get("lead")
        if lead_tpl and email_body and email_body != body:
            email_text = f"{lead_tpl}\n\n{email_body}"
        else:
            email_text = lead_tpl or (email_body if email_body is not None else body)
        note_lbl = tpl.get("note_label") or email_note_label
        cta_lbl = tpl.get("cta_label") or email_cta_label
        batch_minutes = eff["batch_minutes"] if eff["registered"] else email_batch_minutes

        # Sender policy: a person's action goes out under their name; anything
        # batched into a digest, or fired by a clock, stays "Acme One".
        from app.services.notification_registry import sender_for, sender_display, EXTERNAL_AUDIENCES
        from_name: Optional[str] = None
        actor_reply_to: Optional[str] = None
        if actor_id and batch_minutes == 0 and sender_for(kind) == "actor":
            _actor = db.query(User.name, User.email).filter(User.id == actor_id).first()
            if _actor and _actor.name:
                _external = bool(_kd and _kd.audience in EXTERNAL_AUDIENCES)
                from_name = sender_display(_actor.name, _external)
                actor_reply_to = _actor.email

        # Outbox-first: rows are drained (with retry) by the Celery beat task.
        # If the outbox table isn't available yet (pre-migration database),
        # fall back to the legacy inline send so notifications never block on
        # the rails rollout.
        use_inline = False
        queued_any = False

        def _deliver(addr: str, name: Optional[str], uid: Optional[str], dkey: Optional[str], digest: bool = False) -> None:
            nonlocal use_inline, queued_any
            action = email_action_links.get(uid) if (email_action_links and uid) else None
            # Minted BEFORE the render so the body can advertise the reply, and
            # per recipient: the token names WHO may act, so two people on the
            # same notification get different addresses and a forwarded email
            # cannot act as its new reader.
            reply_to = None
            if reply_purpose and reply_entity and uid:
                try:
                    from app.services import inbound_tokens as _tok
                    reply_to = _tok.mint(
                        db, purpose=reply_purpose,
                        entity_type=reply_entity[0], entity_id=reply_entity[1],
                        actor_id=uid, context=reply_context,
                    )
                except Exception:
                    # A repliable email is a convenience; failing to mint must
                    # never cost the notification itself.
                    log.exception("could not mint reply token for %s", kind)
            html, text = render_notification(
                heading=heading, lead=email_text, details=email_details,
                note=email_note, note_label=note_lbl,
                cta_url=link_url, cta_label=cta_lbl,
                secondary_url=action[1] if action else None,
                secondary_label=action[0] if action else "Act from this email",
                recipient_name=name, prefs_url=prefs_url if uid else None,
                tone=v_tone, badge=v_badge, kind_label=v_kind_label, stat=v_stat,
                reply_hint=(reply_hint if reply_to else None),
            )
            if not use_inline:
                try:
                    if queue_email(
                        db, kind=kind, to_email=addr, subject=subject, html=html, text=text,
                        user_id=uid, entity_type=entity_type, entity_id=entity_id,
                        dedupe_key=dkey, delay_minutes=batch_minutes, digest=digest,
                        reply_to=reply_to or actor_reply_to, from_name=from_name,
                    ):
                        queued_any = True
                    return
                except Exception as e:
                    db.rollback()
                    use_inline = True
                    log.warning("email outbox unavailable (%s); falling back to inline send", e)
            try:
                send_email(to=addr, subject=subject, html=html, text=text, admin_bcc=False,
                           reply_to=reply_to or actor_reply_to, from_name=from_name)
            except Exception as e:
                log.warning("notify email failed to=%s kind=%s err=%s", addr, kind, e)

        for uid in targets:
            info = info_by_user.get(uid)
            if not info:
                continue
            addr, name, prefs = info
            if not addr:
                continue
            mode = _user_email_mode(prefs, kind)
            if mode == "off":
                continue  # User opted out of email for this kind.
            _deliver(
                addr, name, uid,
                f"{email_dedupe_key}:{uid}" if email_dedupe_key else None,
                digest=(mode == "digest"),
            )

        # One consolidated copy to the BD monitoring inbox — only for kinds the
        # registry marks bd_copy (Sales + Requirements actions). A call site can
        # still pass bd_copy=False to suppress it (reminders, digests).
        bd = (settings.bd_notify_email or "").strip()
        if bd and bd_copy and _kd is not None and _kd.bd_copy:
            _deliver(bd, None, None, f"{email_dedupe_key}:bd" if email_dedupe_key else None)

        if queued_any:
            db.commit()

    return in_app_written
