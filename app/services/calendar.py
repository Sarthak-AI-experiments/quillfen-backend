"""Calendar 2-way sync.

- push_meeting: create/update/delete the corresponding Google event for a meeting,
  using the organizer's calendar.
- sync_user_calendar: pulls events using the stored sync token; new external changes
  show up as Meetings or update existing ones.
- start_calendar_watch: registers a push channel that calls our webhook when the
  user's calendar changes.
"""
import secrets
from datetime import datetime, timedelta, timezone
from typing import Optional
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models.meeting import Meeting
from app.models.google_credentials import GoogleCredentials
from app.models.user import User
from app.services.google import calendar_service
from app.services.activity import log as log_activity

settings = get_settings()


def _attendee_emails(db: Session, m: Meeting) -> list[dict]:
    out = [{"email": e} for e in (m.attendee_emails or [])]
    if m.attendee_user_ids:
        users = db.query(User).filter(User.id.in_(m.attendee_user_ids)).all()
        out.extend({"email": u.email} for u in users)
    return out


def _event_body(db: Session, m: Meeting) -> dict:
    body: dict = {
        "summary": m.title,
        "description": m.description or "",
        "location": m.location or "",
        "start": {"dateTime": m.start_at.isoformat()},
        "end": {"dateTime": m.end_at.isoformat()},
        "attendees": _attendee_emails(db, m),
        "status": "confirmed" if m.status == "scheduled" else (
            "cancelled" if m.status == "cancelled" else "confirmed"
        ),
    }
    # Auto-generate a Google Meet link for new events. Re-use the existing
    # conferenceData on updates so we don't churn the meet link.
    if not m.gcal_event_id:
        body["conferenceData"] = {
            "createRequest": {
                "requestId": f"meeting-{m.id}",
                "conferenceSolutionKey": {"type": "hangoutsMeet"},
            }
        }
    return body


# --- standalone events (mock interviews, AI screening slots) ---------------
# Unlike push_meeting these aren't backed by a Meeting row: callers store the
# returned event id on their own record and pass it back to update/delete.

def create_event(
    db: Session, organizer_id: str, *,
    summary: str, description: str,
    start: datetime, end: datetime,
    attendee_emails: list[str],
    request_meet: bool = True,
    request_id: str = "",
) -> Optional[dict]:
    """Insert one calendar event on the organizer's primary calendar; Google
    sends the actual invite email to every attendee. Returns
    {event_id, meet_link, html_link} or None when the organizer has no
    connected Google account — callers treat the invite as best-effort."""
    creds = db.query(GoogleCredentials).filter(
        GoogleCredentials.user_id == organizer_id).first()
    if not creds:
        return None
    svc = calendar_service(db, organizer_id)
    body: dict = {
        "summary": summary,
        "description": description,
        "start": {"dateTime": start.isoformat()},
        "end": {"dateTime": end.isoformat()},
        "attendees": [{"email": e} for e in attendee_emails if e],
        "reminders": {"useDefault": True},
    }
    if request_meet:
        body["conferenceData"] = {
            "createRequest": {
                "requestId": request_id or f"evt-{secrets.token_hex(8)}",
                "conferenceSolutionKey": {"type": "hangoutsMeet"},
            }
        }
    event = svc.events().insert(
        calendarId="primary", body=body,
        sendUpdates="all", conferenceDataVersion=1,
    ).execute()
    return {
        "event_id": event["id"],
        "meet_link": event.get("hangoutLink"),
        "html_link": event.get("htmlLink"),
    }


def update_event(
    db: Session, organizer_id: str, event_id: str, *,
    start: Optional[datetime] = None, end: Optional[datetime] = None,
    description: Optional[str] = None,
    attendee_emails: Optional[list[str]] = None,
) -> None:
    """Patch time/description/attendees on an event we created earlier."""
    svc = calendar_service(db, organizer_id)
    patch: dict = {}
    if start is not None:
        patch["start"] = {"dateTime": start.isoformat()}
    if end is not None:
        patch["end"] = {"dateTime": end.isoformat()}
    if description is not None:
        patch["description"] = description
    if attendee_emails is not None:
        patch["attendees"] = [{"email": e} for e in attendee_emails if e]
    if not patch:
        return
    svc.events().patch(
        calendarId="primary", eventId=event_id, body=patch,
        sendUpdates="all", conferenceDataVersion=1,
    ).execute()


def delete_event(db: Session, organizer_id: str, event_id: str) -> None:
    svc = calendar_service(db, organizer_id)
    svc.events().delete(
        calendarId="primary", eventId=event_id, sendUpdates="all",
    ).execute()


def push_meeting(db: Session, meeting: Meeting) -> Meeting:
    """Create or update the Google event for this meeting."""
    if meeting.is_external:
        # Don't push back to events we synced in — would modify someone else's calendar.
        return meeting
    svc = calendar_service(db, meeting.organizer_id)
    body = _event_body(db, meeting)
    if meeting.gcal_event_id:
        if meeting.status == "cancelled":
            svc.events().delete(calendarId="primary", eventId=meeting.gcal_event_id, sendUpdates="all").execute()
            meeting.gcal_event_id = None
            meeting.gcal_etag = None
        else:
            event = svc.events().update(
                calendarId="primary",
                eventId=meeting.gcal_event_id,
                body=body,
                sendUpdates="all",
                conferenceDataVersion=1,
            ).execute()
            meeting.gcal_etag = event.get("etag")
            meeting.gcal_html_link = event.get("htmlLink")
            meeting.meet_link = event.get("hangoutLink") or meeting.meet_link
    else:
        if meeting.status == "cancelled":
            return meeting
        event = svc.events().insert(
            calendarId="primary",
            body=body,
            sendUpdates="all",
            conferenceDataVersion=1,
        ).execute()
        meeting.gcal_event_id = event["id"]
        meeting.gcal_etag = event.get("etag")
        meeting.gcal_html_link = event.get("htmlLink")
        meeting.meet_link = event.get("hangoutLink")
    db.commit()
    db.refresh(meeting)
    return meeting


def sync_user_calendar(db: Session, user_id: str) -> int:
    """Pull events using the stored sync token. Updates Meeting rows where we recognize
    the gcal_event_id, otherwise creates standalone ones (organizer = this user, no entity link).
    Returns count of changes applied.
    """
    svc = calendar_service(db, user_id)
    creds_row = db.query(GoogleCredentials).filter(GoogleCredentials.user_id == user_id).first()
    if not creds_row:
        return 0

    page_token = None
    sync_token = creds_row.calendar_sync_token
    changes = 0

    while True:
        kwargs = {"calendarId": "primary", "pageToken": page_token, "showDeleted": True}
        if sync_token and not page_token:
            kwargs["syncToken"] = sync_token
        else:
            # First sync: just establish the watermark from now.
            kwargs["timeMin"] = datetime.now(timezone.utc).isoformat()
        try:
            resp = svc.events().list(**kwargs).execute()
        except Exception:
            # Sync token invalidated → reset and bail; next call will re-baseline.
            creds_row.calendar_sync_token = None
            db.commit()
            return changes

        for event in resp.get("items", []):
            if _apply_event(db, user_id=user_id, event=event):
                changes += 1
        page_token = resp.get("nextPageToken")
        if not page_token:
            if resp.get("nextSyncToken"):
                creds_row.calendar_sync_token = resp["nextSyncToken"]
                db.commit()
            break
    return changes


def _apply_event(db: Session, *, user_id: str, event: dict) -> bool:
    eid = event.get("id")
    if not eid:
        return False
    meeting = db.query(Meeting).filter(Meeting.gcal_event_id == eid).first()

    if event.get("status") == "cancelled":
        if meeting and meeting.status != "cancelled":
            meeting.status = "cancelled"
            db.commit()
            return True
        return False

    start = _parse_dt(event.get("start", {}))
    end = _parse_dt(event.get("end", {}))
    if not start or not end:
        return False

    if meeting:
        if (meeting.gcal_etag or "") == (event.get("etag") or ""):
            return False
        meeting.title = event.get("summary") or meeting.title
        meeting.description = event.get("description")
        meeting.location = event.get("location")
        meeting.start_at = start
        meeting.end_at = end
        meeting.gcal_etag = event.get("etag")
        meeting.gcal_html_link = event.get("htmlLink")
        meeting.meet_link = event.get("hangoutLink") or meeting.meet_link
        db.commit()
        if meeting.entity_type and meeting.entity_id:
            log_activity(db, entity_type=meeting.entity_type, entity_id=meeting.entity_id,
                         action="meeting_updated_externally", actor_id=user_id,
                         payload={"meeting_id": meeting.id})
        return True

    # Unknown event — create a record. If the actual organizer is someone other
    # than this CRM user, mark it external so we don't push edits back.
    organizer_email = (event.get("organizer") or {}).get("email", "").lower()
    creds = db.query(GoogleCredentials).filter(GoogleCredentials.user_id == user_id).first()
    own_email = (creds.email if creds else "").lower()
    is_external = bool(organizer_email and own_email and organizer_email != own_email)

    meeting = Meeting(
        title=event.get("summary") or "(no title)",
        description=event.get("description"),
        location=event.get("location"),
        start_at=start,
        end_at=end,
        status="scheduled",
        organizer_id=user_id,
        attendee_emails=[a.get("email") for a in event.get("attendees", []) if a.get("email")],
        gcal_event_id=eid,
        gcal_etag=event.get("etag"),
        gcal_html_link=event.get("htmlLink"),
        meet_link=event.get("hangoutLink"),
        is_external=is_external,
        external_organizer_email=organizer_email if is_external else None,
    )
    db.add(meeting)
    db.commit()
    return True


def _parse_dt(d: dict) -> Optional[datetime]:
    iso = d.get("dateTime") or d.get("date")
    if not iso:
        return None
    if "T" not in iso:
        iso = iso + "T00:00:00+00:00"
    return datetime.fromisoformat(iso.replace("Z", "+00:00"))


def start_calendar_watch(db: Session, user_id: str, callback_base_url: str) -> dict:
    """Register a calendar push channel pointing at our webhook."""
    svc = calendar_service(db, user_id)
    channel_id = secrets.token_urlsafe(24)
    expiration_ms = int((datetime.now(timezone.utc) + timedelta(days=7)).timestamp() * 1000)
    body = {
        "id": channel_id,
        "type": "web_hook",
        "address": f"{callback_base_url}/api/google/webhooks/calendar",
        "expiration": str(expiration_ms),
    }
    resp = svc.events().watch(calendarId="primary", body=body).execute()

    row = db.query(GoogleCredentials).filter(GoogleCredentials.user_id == user_id).first()
    if row:
        row.calendar_channel_id = channel_id
        row.calendar_resource_id = resp.get("resourceId")
        row.calendar_watch_expires_at = datetime.fromtimestamp(int(resp["expiration"]) / 1000, tz=timezone.utc)
        db.commit()
    return resp
