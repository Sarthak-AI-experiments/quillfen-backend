"""Department wall (RM Team Space) — a threaded, taggable feed.

Posts can be scoped to a department, tag people (who get notified), be edited by
their author, acknowledged per-user, and carry threaded comments.
"""
from datetime import datetime
from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.database import get_db
from app.services.notification_text import status_label, fmt_date, fmt_date_range, fmt_time_range, days_label, person, excerpt
from app.auth.jwt import get_current_user
from app.models.dept_wall import DeptPost, DeptPostTag, DeptPostAck, DeptPostComment
from app.models.user import User
from app.services.notifications import notify

router = APIRouter(prefix="/dept-wall", tags=["Department Wall"])


# ── Schemas ──────────────────────────────────────────────────────────────────

class TaggedUser(BaseModel):
    user_id: str
    name: Optional[str] = None


class DeptPostOut(BaseModel):
    id: str
    body: str
    department: Optional[str] = None
    author_id: Optional[str] = None
    author_name: Optional[str] = None
    author_email: Optional[str] = None
    tags: List[TaggedUser] = []
    ack_count: int = 0
    acked_by_me: bool = False
    comment_count: int = 0
    edited_at: Optional[datetime] = None
    created_at: datetime


class DeptPostCreate(BaseModel):
    body: str = Field(min_length=1, max_length=4000)
    department: Optional[str] = None
    tagged_user_ids: List[str] = []


class DeptPostUpdate(BaseModel):
    body: Optional[str] = Field(default=None, min_length=1, max_length=4000)
    department: Optional[str] = None
    tagged_user_ids: Optional[List[str]] = None  # when given, replaces the tag set


class DeptPostCommentOut(BaseModel):
    id: str
    post_id: str
    author_id: Optional[str] = None
    author_name: Optional[str] = None
    body: str
    created_at: datetime


class DeptPostCommentCreate(BaseModel):
    body: str = Field(min_length=1, max_length=4000)


# ── Helpers ──────────────────────────────────────────────────────────────────

def _users_by_id(db: Session, ids) -> dict:
    ids = {i for i in ids if i}
    if not ids:
        return {}
    return {u.id: u for u in db.query(User).filter(User.id.in_(ids)).all()}


def _post_out(post: DeptPost, *, me: str, tag_uids: list, ack_uids: set,
              comment_count: int, users: dict) -> DeptPostOut:
    a = users.get(post.author_id)
    return DeptPostOut(
        id=post.id, body=post.body, department=post.department,
        author_id=post.author_id,
        author_name=a.name if a else None,
        author_email=a.email if a else None,
        tags=[TaggedUser(user_id=u, name=users[u].name if u in users else None) for u in tag_uids],
        ack_count=len(ack_uids),
        acked_by_me=me in ack_uids,
        comment_count=comment_count,
        edited_at=post.edited_at, created_at=post.created_at,
    )


def _notify_tagged(db: Session, *, post: DeptPost, tag_ids, actor_id: str, actor_name: str) -> None:
    recipients = [t for t in dict.fromkeys(tag_ids) if t and t != actor_id]
    if not recipients:
        return
    notify(
        db, user_ids=recipients, actor_id=actor_id,
        kind="dept_wall_tag",
        title=f"{person(actor_name)} tagged you in a post",
        body=excerpt(post.body, 200),
        email_context={"actor_name": person(actor_name), "excerpt": excerpt(post.body, 200)},
        entity_type="dept_post", entity_id=post.id,
        also_email=False,
    )


# ── Posts ────────────────────────────────────────────────────────────────────

@router.get("", response_model=List[DeptPostOut])
def list_posts(
    department: Optional[str] = Query(None),
    limit: int = Query(50, ge=1, le=200),
    db: Session = Depends(get_db),
    current: dict = Depends(get_current_user),
):
    q = db.query(DeptPost)
    if department:
        q = q.filter(DeptPost.department == department)
    rows = q.order_by(DeptPost.created_at.desc()).limit(limit).all()
    ids = [r.id for r in rows]

    tags_by_post: dict = {}
    acks_by_post: dict = {}
    comments_by_post: dict = {}
    tag_user_ids: set = set()
    if ids:
        for t in db.query(DeptPostTag).filter(DeptPostTag.post_id.in_(ids)).all():
            tags_by_post.setdefault(t.post_id, []).append(t.user_id)
            tag_user_ids.add(t.user_id)
        for a in db.query(DeptPostAck).filter(DeptPostAck.post_id.in_(ids)).all():
            acks_by_post.setdefault(a.post_id, set()).add(a.user_id)
        for pid, n in (db.query(DeptPostComment.post_id, func.count(DeptPostComment.id))
                       .filter(DeptPostComment.post_id.in_(ids))
                       .group_by(DeptPostComment.post_id).all()):
            comments_by_post[pid] = int(n)

    users = _users_by_id(db, [r.author_id for r in rows] + list(tag_user_ids))
    return [
        _post_out(r, me=current["id"], tag_uids=tags_by_post.get(r.id, []),
                  ack_uids=acks_by_post.get(r.id, set()),
                  comment_count=comments_by_post.get(r.id, 0), users=users)
        for r in rows
    ]


@router.post("", response_model=DeptPostOut)
def create_post(
    data: DeptPostCreate,
    db: Session = Depends(get_db),
    current: dict = Depends(get_current_user),
):
    post = DeptPost(author_id=current["id"], body=data.body.strip(), department=data.department)
    db.add(post)
    db.flush()
    tag_ids = [u for u in dict.fromkeys(data.tagged_user_ids) if u]
    for uid in tag_ids:
        db.add(DeptPostTag(post_id=post.id, user_id=uid))
    db.commit()
    db.refresh(post)
    me = db.query(User).filter(User.id == current["id"]).first()
    _notify_tagged(db, post=post, tag_ids=tag_ids, actor_id=current["id"], actor_name=me.name if me else "")
    users = _users_by_id(db, [post.author_id] + tag_ids)
    return _post_out(post, me=current["id"], tag_uids=tag_ids, ack_uids=set(),
                     comment_count=0, users=users)


@router.patch("/{post_id}", response_model=DeptPostOut)
def edit_post(
    post_id: str,
    data: DeptPostUpdate,
    db: Session = Depends(get_db),
    current: dict = Depends(get_current_user),
):
    post = db.query(DeptPost).filter(DeptPost.id == post_id).first()
    if not post:
        raise HTTPException(status_code=404, detail="Post not found")
    if post.author_id != current["id"] and not current.get("is_admin"):
        raise HTTPException(status_code=403, detail="Only the author can edit this post")
    if data.body is not None:
        post.body = data.body.strip()
    if data.department is not None:
        post.department = data.department or None
    post.edited_at = func.now()
    new_tag_ids: List[str] = []
    if data.tagged_user_ids is not None:
        db.query(DeptPostTag).filter(DeptPostTag.post_id == post_id).delete()
        for uid in [u for u in dict.fromkeys(data.tagged_user_ids) if u]:
            db.add(DeptPostTag(post_id=post_id, user_id=uid))
            new_tag_ids.append(uid)
    db.commit()
    db.refresh(post)
    if new_tag_ids:
        me = db.query(User).filter(User.id == current["id"]).first()
        _notify_tagged(db, post=post, tag_ids=new_tag_ids, actor_id=current["id"], actor_name=me.name if me else "")
    tag_uids = [t.user_id for t in db.query(DeptPostTag).filter(DeptPostTag.post_id == post_id).all()]
    ack_uids = {a.user_id for a in db.query(DeptPostAck).filter(DeptPostAck.post_id == post_id).all()}
    ccount = db.query(func.count(DeptPostComment.id)).filter(DeptPostComment.post_id == post_id).scalar() or 0
    users = _users_by_id(db, [post.author_id] + tag_uids)
    return _post_out(post, me=current["id"], tag_uids=tag_uids, ack_uids=ack_uids,
                     comment_count=int(ccount), users=users)


@router.delete("/{post_id}")
def delete_post(
    post_id: str,
    db: Session = Depends(get_db),
    current: dict = Depends(get_current_user),
):
    post = db.query(DeptPost).filter(DeptPost.id == post_id).first()
    if not post:
        raise HTTPException(status_code=404, detail="Post not found")
    if post.author_id != current["id"] and not current.get("is_admin"):
        raise HTTPException(status_code=403, detail="Only the author can delete this post")
    db.delete(post)  # cascades to tags/acks/comments
    db.commit()
    return {"ok": True}


# ── Acknowledge ──────────────────────────────────────────────────────────────

@router.post("/{post_id}/ack")
def acknowledge(
    post_id: str,
    db: Session = Depends(get_db),
    current: dict = Depends(get_current_user),
):
    if not db.query(DeptPost.id).filter(DeptPost.id == post_id).first():
        raise HTTPException(status_code=404, detail="Post not found")
    exists = db.query(DeptPostAck).filter(
        DeptPostAck.post_id == post_id, DeptPostAck.user_id == current["id"]
    ).first()
    if not exists:
        db.add(DeptPostAck(post_id=post_id, user_id=current["id"]))
        db.commit()
    count = db.query(func.count(DeptPostAck.id)).filter(DeptPostAck.post_id == post_id).scalar() or 0
    return {"acked": True, "ack_count": int(count)}


@router.delete("/{post_id}/ack")
def unacknowledge(
    post_id: str,
    db: Session = Depends(get_db),
    current: dict = Depends(get_current_user),
):
    db.query(DeptPostAck).filter(
        DeptPostAck.post_id == post_id, DeptPostAck.user_id == current["id"]
    ).delete()
    db.commit()
    count = db.query(func.count(DeptPostAck.id)).filter(DeptPostAck.post_id == post_id).scalar() or 0
    return {"acked": False, "ack_count": int(count)}


# ── Comments ─────────────────────────────────────────────────────────────────

@router.get("/{post_id}/comments", response_model=List[DeptPostCommentOut])
def list_comments(
    post_id: str,
    db: Session = Depends(get_db),
    current: dict = Depends(get_current_user),
):
    rows = (db.query(DeptPostComment)
            .filter(DeptPostComment.post_id == post_id)
            .order_by(DeptPostComment.created_at.asc()).all())
    users = _users_by_id(db, [r.author_id for r in rows])
    return [
        DeptPostCommentOut(
            id=r.id, post_id=r.post_id, author_id=r.author_id,
            author_name=users[r.author_id].name if r.author_id in users else None,
            body=r.body, created_at=r.created_at,
        ) for r in rows
    ]


@router.post("/{post_id}/comments", response_model=DeptPostCommentOut)
def add_comment(
    post_id: str,
    data: DeptPostCommentCreate,
    db: Session = Depends(get_db),
    current: dict = Depends(get_current_user),
):
    post = db.query(DeptPost).filter(DeptPost.id == post_id).first()
    if not post:
        raise HTTPException(status_code=404, detail="Post not found")
    c = DeptPostComment(post_id=post_id, author_id=current["id"], body=data.body.strip())
    db.add(c)
    db.commit()
    db.refresh(c)
    me = db.query(User).filter(User.id == current["id"]).first()
    if post.author_id and post.author_id != current["id"]:
        notify(db, user_ids=[post.author_id], actor_id=current["id"],
               kind="dept_wall_comment",
               title=f"{person(me.name if me else None)} commented on your post",
               body=excerpt(data.body, 200), entity_type="dept_post", entity_id=post_id,
               email_context={"actor_name": person(me.name if me else None), "excerpt": excerpt(data.body, 200)},
               also_email=False)
    return DeptPostCommentOut(
        id=c.id, post_id=c.post_id, author_id=c.author_id,
        author_name=me.name if me else None, body=c.body, created_at=c.created_at,
    )
