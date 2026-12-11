"""Public one-click unsubscribe (RFC 8058).

No authentication by design — it is clicked from an inbox, and the signed
token is the credential. GET renders a confirmation for a human; POST is what
Gmail and Yahoo call for one-click.
"""
from fastapi import APIRouter, Depends, Query
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from app.database import get_db
from app.services.unsubscribe import decode_token, verify, suppress

router = APIRouter(prefix="/unsubscribe", tags=["Unsubscribe"])

_PAGE = """<!doctype html><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title}</title>
<div style="font-family:-apple-system,Segoe UI,Helvetica,Arial,sans-serif;max-width:520px;
            margin:80px auto;padding:0 24px;color:#16232a;line-height:1.6;">
  <h1 style="font-size:20px;margin:0 0 8px;">{title}</h1>
  <p style="color:#55636a;margin:0;">{body}</p>
</div>"""


def _page(title: str, body: str, status: int = 200) -> HTMLResponse:
    return HTMLResponse(_PAGE.format(title=title, body=body), status_code=status)


def _apply(db: Session, e: str, s: str) -> HTMLResponse:
    addr = decode_token(e or "")
    if not addr or not verify(addr, s or ""):
        return _page("Link not valid",
                     "This unsubscribe link is invalid or has been altered. "
                     "Reply to the email and we'll remove you.", 400)
    suppress(db, addr)
    # Idempotent: a second click is still a success from the reader's side.
    return _page("You're unsubscribed",
                 f"We won't email {addr} again. If this was a mistake, just reply to any earlier email.")


@router.get("", response_class=HTMLResponse)
def unsubscribe_page(e: str = Query(""), s: str = Query(""), db: Session = Depends(get_db)):
    return _apply(db, e, s)


@router.post("", response_class=HTMLResponse)
def unsubscribe_one_click(e: str = Query(""), s: str = Query(""), db: Session = Depends(get_db)):
    """What mail providers POST for List-Unsubscribe-Post: One-Click."""
    return _apply(db, e, s)
