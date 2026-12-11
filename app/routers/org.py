"""Settings → Organization: the predefined department and designation lists."""
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.auth.permissions import require
from app.database import get_db
from app.models.org import Department, Designation
from app.models.user import User

router = APIRouter(prefix="/org", tags=["Organization"])


def _dept_out(d: Department, db: Session) -> dict:
    head = db.query(User.name).filter(User.id == d.head_user_id).scalar() if d.head_user_id else None
    names = [n for (n,) in db.query(User.name).filter(
        User.department_id == d.id, User.active.is_(True)).order_by(User.name).all()]
    return {"id": d.id, "name": d.name, "head_user_id": d.head_user_id,
            "head_name": head, "active": d.active,
            "members": len(names), "member_names": names}


def _desig_out(g: Designation, db: Session) -> dict:
    from app.models.permission import Profile
    prof = db.query(Profile.name).filter(Profile.id == g.default_profile_id).scalar() if g.default_profile_id else None
    names = [n for (n,) in db.query(User.name).filter(
        User.designation_id == g.id, User.active.is_(True)).order_by(User.name).all()]
    return {"id": g.id, "name": g.name, "default_profile_id": g.default_profile_id,
            "default_profile_name": prof, "active": g.active,
            "members": len(names), "member_names": names}


@router.get("/departments")
def list_departments(db: Session = Depends(get_db), _: dict = Depends(require("users", "view"))):
    return [_dept_out(d, db) for d in db.query(Department).order_by(Department.sort, Department.name).all()]


@router.get("/designations")
def list_designations(db: Session = Depends(get_db), _: dict = Depends(require("users", "view"))):
    return [_desig_out(g, db) for g in db.query(Designation).order_by(Designation.sort, Designation.name).all()]


class OrgItemIn(BaseModel):
    name: Optional[str] = None
    active: Optional[bool] = None
    head_user_id: Optional[str] = None        # departments only
    default_profile_id: Optional[str] = None  # designations only


@router.post("/departments")
def create_department(data: OrgItemIn, db: Session = Depends(get_db),
                      _: dict = Depends(require("users", "edit", min_scope="all"))):
    name = (data.name or "").strip()
    if not name:
        raise HTTPException(400, "A name is required")
    if db.query(Department).filter(Department.name.ilike(name)).first():
        raise HTTPException(409, "That department already exists")
    d = Department(name=name, head_user_id=data.head_user_id)
    db.add(d); db.commit()
    return _dept_out(d, db)


@router.patch("/departments/{dept_id}")
def update_department(dept_id: str, data: OrgItemIn, db: Session = Depends(get_db),
                      _: dict = Depends(require("users", "edit", min_scope="all"))):
    d = db.get(Department, dept_id)
    if not d:
        raise HTTPException(404, "Department not found")
    fields = data.model_dump(exclude_unset=True)
    if "name" in fields:
        name = (fields["name"] or "").strip()
        if not name:
            raise HTTPException(400, "A name is required")
        d.name = name
        # write-through: renaming the list renames everyone's display text
        db.query(User).filter(User.department_id == d.id).update({"department": name})
    if "active" in fields:
        d.active = bool(fields["active"])
    if "head_user_id" in fields:
        d.head_user_id = fields["head_user_id"]
    db.commit()
    return _dept_out(d, db)


@router.post("/designations")
def create_designation(data: OrgItemIn, db: Session = Depends(get_db),
                       _: dict = Depends(require("users", "edit", min_scope="all"))):
    name = (data.name or "").strip()
    if not name:
        raise HTTPException(400, "A name is required")
    if db.query(Designation).filter(Designation.name.ilike(name)).first():
        raise HTTPException(409, "That designation already exists")
    g = Designation(name=name, default_profile_id=data.default_profile_id)
    db.add(g); db.commit()
    return _desig_out(g, db)


@router.patch("/designations/{desig_id}")
def update_designation(desig_id: str, data: OrgItemIn, db: Session = Depends(get_db),
                       _: dict = Depends(require("users", "edit", min_scope="all"))):
    g = db.get(Designation, desig_id)
    if not g:
        raise HTTPException(404, "Designation not found")
    fields = data.model_dump(exclude_unset=True)
    if "name" in fields:
        name = (fields["name"] or "").strip()
        if not name:
            raise HTTPException(400, "A name is required")
        g.name = name
        db.query(User).filter(User.designation_id == g.id).update({"designation": name})
    if "active" in fields:
        g.active = bool(fields["active"])
    if "default_profile_id" in fields:
        g.default_profile_id = fields["default_profile_id"]
    db.commit()
    return _desig_out(g, db)
