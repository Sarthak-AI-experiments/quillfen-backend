"""Single source of truth for the permission matrix dimensions.

- MODULES: every screen/feature that can be gated. Add here when adding a new screen.
- ACTIONS: the verbs each module supports.
- SCOPES: record-visibility levels. Ordered most-restrictive → most-permissive; comparisons rely on the index.
"""
from typing import Literal


Action = Literal["view", "create", "edit", "delete", "export"]
Scope = Literal["none", "own", "team", "department", "all"]

ACTIONS: tuple[Action, ...] = ("view", "create", "edit", "delete", "export")
SCOPES: tuple[Scope, ...] = ("none", "own", "team", "department", "all")  # ordered: index = strength

# Mirrors the top-level routes under crm-web/src/app/admin/*
MODULES: tuple[str, ...] = (
    "leads",
    "companies",
    "vendors",        # Talent → Vendors. Separate from companies: the supply
                      # side is worked by recruiters, not the sales team.
    "contacts",       # sales contacts (M2)
    "candidates",
    "jds",
    "tasks",
    "projects",
    "timesheets",
    "interviews",
    "engagements",
    "conversions",
    "messages",
    "meetings",
    "documents",
    "activities",
    "cadences",
    # Sales-cycle feature set (Phase 1+).
    "opportunities",   # the deal record (conversions table reshaped)
    "templates",       # outreach template library (M3)
    "pipeline",        # kanban / stage transitions (M4)
    "kpi_targets",     # admin-configurable dashboard targets (M7/M8)
    "dashboards",      # role KPI dashboards (M7)
    "audit",           # audit trail + export log (M8)
    "automation",      # automation rules catalogue (M8)
    "integrations",    # integration status (M8)
    "reports",
    "notifications",
    "leaves",
    "holidays",
    "attendance",
    "onboarding",
    "offers",         # Talent → Offers: offer letters + salary templates (2026-09-16)
    "lms",
    "work_reports",   # Insights → Monthly Reports: per-employee monthly report built from
                      # timesheets, requirements, deployments and the AI screener (2026-11-04)
    "bench",
    "resume_templates",
    "resume_analyzer",
    "users",
    "profiles",
    "settings",
)


def scope_rank(scope: str) -> int:
    """Return the strength rank of a scope. Higher = more permissive. 'none' = 0."""
    try:
        return SCOPES.index(scope)  # type: ignore[arg-type]
    except ValueError:
        return 0


def merge_scope(a: str, b: str) -> str:
    """Return the more permissive of two scopes — used when unioning profile + permission sets."""
    return a if scope_rank(a) >= scope_rank(b) else b
