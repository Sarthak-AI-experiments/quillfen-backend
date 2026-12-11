"""Blank NDA / MSA / SOW templates, admin-managed.

Mirrors ResumeTemplate (models/bench.py): a metadata row plus the .docx in S3,
rendered through the same `docxtpl` path. Admin-uploaded rather than embedded
in the repo because these are legal documents that get revised — the versions
Satish supplied on 2026-08-29 were themselves dated that day. Legal should be
able to swap a clause without a deploy.

Resolution is two-level and deliberately shallow (Satish, 2026-08-29: "a system
default and a single custom is fine"): a vendor-specific template if one
exists, otherwise the system default. No layering, nothing to reason about, and
"reset to standard" is just deleting the custom row — the default is never
touched by customising, so it is always there to fall back to.

Draft and published are separate states (Satish, 2026-08-29). There is ONE
draft per kind and saving overwrites it, so editing mid-sentence does not mint
a version every keystroke. Publishing turns the draft into a new numbered
version, and only published rows are ever `active` — a half-finished edit must
never reach a vendor.

Every published version keeps its file, so reverting is re-pointing rather than
reconstructing, and a document generated three months ago can still be traced
to the exact template that produced it.
"""
import uuid

from sqlalchemy import (
    Boolean, Column, DateTime, ForeignKey, Index, Integer, String, Text, func,
)

from app.database import Base


# nda / msa are per-vendor and signed once; sow is per deployment and is
# generated fresh every time (never edited — a signed SOW is a legal artefact).
TEMPLATE_KINDS = ("nda", "msa", "sow")


class AgreementTemplate(Base):
    __tablename__ = "agreement_templates"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    kind = Column(String, nullable=False)  # nda | msa | sow
    # NULL = the system default for this kind. Set = that vendor's own
    # template, which overrides the default for them alone.
    vendor_company_id = Column(
        String, ForeignKey("companies.id", ondelete="CASCADE"), nullable=True,
    )
    name = Column(String, nullable=False)
    description = Column(Text, nullable=True)

    s3_key = Column(String, nullable=False)
    filename = Column(String, nullable=False)
    uploaded_by_id = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)

    # draft     — the working copy; saving overwrites it, one per kind
    # published — a numbered version; what documents are generated from
    state = Column(String, nullable=False, default="published")

    # Bumped only on PUBLISH, never on a draft save, so the numbers mean
    # something: "which template produced this SOW" stays answerable without
    # counting every keystroke.
    version = Column(Integer, nullable=False, default=1)
    # Exactly one active row per kind is the one used for new documents.
    active = Column(Boolean, nullable=False, default=True)

    deleted_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        Index("agreement_templates_kind_active_idx", "kind", "active"),
        Index("agreement_templates_vendor_idx", "vendor_company_id", "kind"),
        Index("agreement_templates_state_idx", "kind", "state"),
    )
