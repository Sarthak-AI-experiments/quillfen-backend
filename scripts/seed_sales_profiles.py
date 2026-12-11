"""Seed the four sales-cycle profiles + their permission matrix (M8).

Per discovery decision (Q5), roles are modelled as Profiles in the existing
DB permission matrix rather than a parallel hardcoded role enum. This script is
idempotent — re-running updates the permission rows to match the matrix below.

Roles:
  - LEAD_GEN  : top-of-funnel (Stages 1–4)
  - BDM       : business development manager (deals)
  - BD_HEAD   : BD head (approvals, pipeline oversight, exports)
  - ADMIN     : maps to the existing "Administrator" profile (full bypass)

Permission matrix (module -> {action: scope}) from the spec:

  Leads:         LEAD_GEN=CRU(own), BDM=RU(team), BD_HEAD=RU(all)
  Opportunities: LEAD_GEN=R(team),  BDM=CRU(own/team), BD_HEAD=CRU+approve(all)
  Templates:     LEAD_GEN/BDM create draft (own); BD_HEAD approve (edit, all)
  Documents:     BDM=RU(own), BD_HEAD=CRU+delete(all); others none
  Pipeline:      transitions follow the owning entity's permission
  Reports:       all three view; export only BD_HEAD (+ ADMIN)
  Bulk export:   BD_HEAD + ADMIN only (export action)

DEVIATION FLAGGED: the registry actions are view|create|edit|delete|export —
there is no dedicated "approve" action. "approve" rights are encoded as `edit`
at `all` scope on opportunities/templates for BD_HEAD (and ADMIN via bypass).

Usage: python -m scripts.seed_sales_profiles
"""
from typing import Dict

from app.database import SessionLocal
from app.models.permission import Profile, ProfilePermission


# module -> action -> scope, per role. Omitted (module, action) pairs = no access.
MATRIX: Dict[str, Dict[str, Dict[str, str]]] = {
    "LEAD_GEN": {
        "leads": {"view": "own", "create": "own", "edit": "own"},
        "companies": {"view": "team"},
        "contacts": {"view": "team", "create": "own", "edit": "own"},
        "opportunities": {"view": "team"},
        "templates": {"view": "all", "create": "own"},   # draft only; approval is edit@all (BD_HEAD)
        "pipeline": {"view": "own", "edit": "own"},
        "activities": {"view": "own", "create": "own", "edit": "own"},
        "cadences": {"view": "all", "create": "own", "edit": "own"},
        "reports": {"view": "own"},
        "documents": {"view": "own"},
        "dashboards": {"view": "own"},
    },
    "BDM": {
        "leads": {"view": "team", "edit": "team"},
        "companies": {"view": "team", "create": "team", "edit": "team"},
        "contacts": {"view": "team", "create": "team", "edit": "team", "delete": "team"},
        "opportunities": {"view": "team", "create": "own", "edit": "own"},
        "templates": {"view": "all", "create": "own"},
        "pipeline": {"view": "team", "edit": "team"},
        "activities": {"view": "team", "create": "own", "edit": "own"},
        "cadences": {"view": "all", "create": "own", "edit": "own"},
        "documents": {"view": "own", "edit": "own"},
        "reports": {"view": "team"},
        "dashboards": {"view": "team"},
    },
    "BD_HEAD": {
        "leads": {"view": "all", "edit": "all"},
        "companies": {"view": "all", "edit": "all"},
        "contacts": {"view": "all", "create": "all", "edit": "all", "delete": "all"},
        "opportunities": {"view": "all", "create": "all", "edit": "all"},  # edit@all = approve
        "templates": {"view": "all", "create": "all", "edit": "all"},      # edit@all = approve
        "pipeline": {"view": "all", "edit": "all"},
        "activities": {"view": "all"},
        "cadences": {"view": "all", "create": "all", "edit": "all"},
        "documents": {"view": "all", "create": "all", "edit": "all", "delete": "all"},
        "kpi_targets": {"view": "all", "edit": "all"},
        "dashboards": {"view": "all"},
        "audit": {"view": "all"},
        "automation": {"view": "all"},
        "integrations": {"view": "all"},
        "reports": {"view": "all", "export": "all"},   # bulk export: BD_HEAD only (+ ADMIN bypass)
    },
}

# Add export rights to the entities BD_HEAD may bulk-export.
for _m in ("leads", "companies", "opportunities", "activities"):
    MATRIX["BD_HEAD"].setdefault(_m, {})["export"] = "all"

ROLE_DESCRIPTIONS = {
    "LEAD_GEN": "Lead generation — top-of-funnel (Stages 1–4).",
    "BDM": "Business Development Manager — owns deals/opportunities.",
    "BD_HEAD": "BD Head — approvals, pipeline oversight, exports.",
}


def _upsert_profile(db, name: str, description: str) -> Profile:
    p = db.query(Profile).filter(Profile.name == name).first()
    if p is None:
        p = Profile(name=name, description=description, is_system=True)
        db.add(p)
        db.commit()
        db.refresh(p)
    return p


def _set_permissions(db, profile: Profile, perms: Dict[str, Dict[str, str]]) -> None:
    # Replace this profile's rows for the modules we manage (idempotent).
    db.query(ProfilePermission).filter(ProfilePermission.profile_id == profile.id).delete()
    for module, actions in perms.items():
        if not actions:
            continue
        for action, scope in actions.items():
            db.add(ProfilePermission(
                profile_id=profile.id, module=module, action=action, scope=scope,
            ))
    db.commit()


def main() -> None:
    db = SessionLocal()
    try:
        # ADMIN: reuse the existing Administrator profile (full bypass). Create a
        # named alias only if Administrator is absent.
        admin = db.query(Profile).filter(Profile.name == "Administrator").first()
        if admin is None:
            admin = _upsert_profile(db, "ADMIN", "Full administrative access (sales).")
            print("Created ADMIN profile (no existing Administrator found).")
        else:
            print(f"ADMIN -> existing 'Administrator' profile ({admin.id}).")

        for role in ("LEAD_GEN", "BDM", "BD_HEAD"):
            p = _upsert_profile(db, role, ROLE_DESCRIPTIONS[role])
            _set_permissions(db, p, MATRIX[role])
            n = db.query(ProfilePermission).filter(ProfilePermission.profile_id == p.id).count()
            print(f"Seeded {role}: {n} permission rows.")

        print("Sales profiles seeded.")
    finally:
        db.close()


if __name__ == "__main__":
    main()
