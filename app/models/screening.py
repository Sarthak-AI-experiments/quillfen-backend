"""AI screener — sessions, turns and recorded media.

Distinct from both `interviews` (human hiring rounds) and `mock_interviews`
(human bench panels): here the interviewer *is* the model. A recruiter invites a
candidate against a JD; the engine reads that JD plus the resume and decides for
itself what to probe and how deep. There is no per-role question bank or topic
config to maintain — `job_descriptions` already carries required_skills,
seniority and YOE, which is everything the blueprint needs.

The verdict is advisory only: a session never rejects anyone. On completion it
writes a pending InterviewReport so a human decides, reusing the existing
approval flow.

Design notes:
 - No SQLAlchemy relationship() anywhere, matching the rest of this codebase —
   joins are explicit queries in the routers.
 - Sessions snapshot `resume_text`, `jd_snapshot` and `blueprint`, so a later
   resume or JD edit can't retroactively change what a past score meant.
 - Safety rails (duration/question caps, banned subjects) are global app
   config, not per-row: they are policy, not per-interview tuning. The caps are
   copied onto the session at invite time purely so the record shows what was
   actually enforced for that run.
 - Turn rows are append-only. The transcript is evidence; scores cite it.
"""
import uuid
from sqlalchemy import (
    Column, String, Text, DateTime, Float, Integer, ForeignKey,
    Index, CheckConstraint, UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.sql import func

from app.database import Base


# Session lifecycle. `inconclusive` is deliberately a first-class terminal
# state, not an error: bad audio or one-word answers must never be scored as
# if they were a real interview.
SCREENING_STATUSES = (
    "draft",         # created, not yet invited
    "invited",       # magic link sent, candidate hasn't opened it
    "in_progress",   # candidate is live in the interview
    "completed",     # ran to the end, scored
    "inconclusive",  # ran but unscoreable (audio/length/integrity)
    "expired",       # invite TTL passed unopened
    "abandoned",     # candidate dropped and never resumed
    "cancelled",     # recruiter pulled it
)

# Advisory outcome only — a human always decides. Mirrors the vocabulary
# InterviewReport.recommendation already uses.
SCREENING_RECOMMENDATIONS = ("proceed", "hold", "reject", "inconclusive")

TURN_KINDS = ("question", "answer", "probe", "system")


class ScreeningSession(Base):
    """One candidate's screening attempt.

    Subject is always a Candidate (external applicant), unlike Interview which
    can also target an employee — an AI screen of a colleague isn't a use case.
    The invite token is stored hashed: a leaked DB row must not grant interview
    access. `attempt_no` plus the partial unique index enforce one live attempt
    per candidate per JD, while still allowing a deliberate re-screen later.
    """
    __tablename__ = "screening_sessions"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    candidate_id = Column(String, ForeignKey("candidates.id", ondelete="CASCADE"), nullable=False)
    # The JD is the entire brief: skills, seniority and YOE drive the blueprint.
    jd_id = Column(String, ForeignKey("job_descriptions.id", ondelete="SET NULL"), nullable=True)

    # Set once the AI verdict is filed for human review.
    interview_report_id = Column(
        String, ForeignKey("interview_reports.id", ondelete="SET NULL"), nullable=True,
    )

    status = Column(String, nullable=False, default="draft")
    attempt_no = Column(Integer, nullable=False, default=1)

    # --- invite / access ---
    # SHA-256 of the magic-link token, never the token itself.
    invite_token_hash = Column(String, nullable=True, unique=True)
    invite_sent_at = Column(DateTime(timezone=True), nullable=True)
    invite_expires_at = Column(DateTime(timezone=True), nullable=True)
    invite_opened_at = Column(DateTime(timezone=True), nullable=True)

    # --- consent (recording candidates requires it; store proof) ---
    consent_given_at = Column(DateTime(timezone=True), nullable=True)
    consent_text_version = Column(String, nullable=True)
    consent_ip = Column(String, nullable=True)

    # --- timing ---
    # Optional interview slot; join gate opens 10 min before. Null = anytime.
    scheduled_at = Column(DateTime(timezone=True), nullable=True)
    # Google Calendar event pushed for a scheduled slot (recruiter's calendar,
    # candidate attends) — kept so reschedule/cancel touch the same event.
    gcal_event_id = Column(String, nullable=True)
    started_at = Column(DateTime(timezone=True), nullable=True)
    ended_at = Column(DateTime(timezone=True), nullable=True)
    # Wall-clock the candidate was actually live, excluding reconnect gaps.
    duration_sec = Column(Integer, nullable=True)

    # --- inputs snapshotted at invite time ---
    # Frozen so a later resume/JD edit can't change what the model was asked to
    # probe, nor how a past score should be read.
    resume_text = Column(Text, nullable=True)
    resume_document_id = Column(String, ForeignKey("documents.id", ondelete="SET NULL"), nullable=True)
    jd_snapshot = Column(JSONB, nullable=True)
    # AI-derived topic plan (from JD x resume), pre-generated so live latency
    # stays low. This is the model's own plan — not recruiter-authored.
    blueprint = Column(JSONB, nullable=True)

    # --- enforced limits, copied from global config at invite time ---
    # Recorded per session so the row shows what actually governed this run,
    # even after the global policy changes. Cost scales with talk time.
    max_duration_min = Column(Integer, nullable=True)
    max_questions = Column(Integer, nullable=True)

    # --- outcome (advisory) ---
    overall_score = Column(Float, nullable=True)          # 0..10
    recommendation = Column(String, nullable=True)
    # [{"topic": "...", "score": 7.5, "confidence": "high",
    #   "evidence": ["verbatim quote", ...]}, ...]
    # Topics are whatever the model derived for this candidate, so they vary
    # between sessions by design.
    topic_scores = Column(JSONB, nullable=True)
    summary = Column(Text, nullable=True)
    # Why a session ended up inconclusive/abandoned, for the recruiter.
    outcome_reason = Column(Text, nullable=True)
    # Prompt/rubric revision that produced the score, for calibration drift.
    engine_version = Column(String, nullable=True)
    # Versioned report document (schema_version 2): canonical competencies,
    # strengths/concerns/next-round probes, communication analytics, trust
    # score, per-JD percentile. Legacy columns stay for list views.
    report = Column(JSONB, nullable=True)
    # sha256 of the view-only share-link token (never the token itself).
    share_token_hash = Column(String, nullable=True, unique=True)
    # Proctoring coverage counters: snapshots analyzed, anomalies, environment
    # facts (fullscreen held, second display). Coverage makes clean reports
    # credible — reviewed, not unwatched.
    proctor = Column(JSONB, nullable=True)
    # Candidate exit survey: {rating 1-5, comment, submitted_at}.
    candidate_feedback = Column(JSONB, nullable=True)

    # --- integrity (evidence for humans, never auto-rejection) ---
    # Entries: {"flag": str, "turn": int|None, "media_id": str|None, "at": iso}
    integrity_flags = Column(JSONB, nullable=False, default=list, server_default="[]")
    # Face verification: {status, confidence, people_count, checked_at, notes}.
    # status: verified|mismatch|no_reference|no_face|error|skipped
    identity_check = Column(JSONB, nullable=True)
    # Coding exercise: challenge, submitted code, sandbox runs, keystroke
    # telemetry and the deterministic cheat verdict derived from it.
    coding = Column(JSONB, nullable=True)

    # --- cost/usage telemetry, mirrors ResumeRun's accounting ---
    llm_provider = Column(String, nullable=True)
    llm_model = Column(String, nullable=True)
    prompt_tokens = Column(Integer, nullable=True)
    completion_tokens = Column(Integer, nullable=True)
    audio_in_sec = Column(Integer, nullable=True)
    audio_out_sec = Column(Integer, nullable=True)
    cost_usd = Column(Float, nullable=True)

    created_by_id = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    # Set when the session was self-started through a shareable practice link
    # (app.models.practice_link) rather than an emailed invite.
    practice_link_id = Column(String, ForeignKey("practice_links.id", ondelete="SET NULL"), nullable=True, index=True)
    # Set when a partner created the session through /api/v1 (app.models.api_key).
    api_key_id = Column(String, ForeignKey("api_keys.id", ondelete="SET NULL"), nullable=True, index=True)
    # A re-run with a different round, via the API: the call this one replaced
    # (cancelled when still open; its report stays on file).
    replaces_session_id = Column(String, ForeignKey("screening_sessions.id", ondelete="SET NULL"), nullable=True)
    deleted_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        CheckConstraint(
            "overall_score IS NULL OR (overall_score >= 0 AND overall_score <= 10)",
            name="screening_sessions_score_chk",
        ),
        # One live attempt per candidate per JD. Terminal states are excluded so
        # a genuine re-screen can be invited later without tripping this.
        Index(
            "screening_sessions_live_uniq",
            "candidate_id", "jd_id",
            unique=True,
            postgresql_where=(
                "deleted_at IS NULL AND status IN "
                "('draft','invited','in_progress')"
            ),
        ),
        Index("screening_sessions_status_idx", "status"),
        Index("screening_sessions_candidate_idx", "candidate_id", "created_at"),
        Index("screening_sessions_jd_idx", "jd_id", "status"),
        Index("screening_sessions_report_idx", "interview_report_id"),
        Index("screening_sessions_integrity_gin_idx", "integrity_flags",
              postgresql_using="gin"),
    )


class ScreeningTurn(Base):
    """One exchange in the interview. Append-only — this is the evidence trail.

    Media offsets are seconds from session start so the recruiter UI can jump
    the recording straight to any answer.
    """
    __tablename__ = "screening_turns"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    session_id = Column(String, ForeignKey("screening_sessions.id", ondelete="CASCADE"), nullable=False)

    seq = Column(Integer, nullable=False)          # 1-based ordering
    kind = Column(String, nullable=False, default="question")
    # Free-form label the model assigned this exchange, drawn from its own
    # blueprint rather than a fixed vocabulary.
    topic_key = Column(String, nullable=True)
    # Depth of follow-up within a topic; 0 = the opening question.
    probe_depth = Column(Integer, nullable=False, default=0)

    question_text = Column(Text, nullable=True)
    answer_text = Column(Text, nullable=True)      # STT transcript

    # Playback sync + answer-latency signal (long silence then a fluent answer
    # is worth flagging).
    audio_start_sec = Column(Float, nullable=True)
    audio_end_sec = Column(Float, nullable=True)
    answer_latency_ms = Column(Integer, nullable=True)
    stt_confidence = Column(Float, nullable=True)

    # Per-turn provisional score; the final rubric is recomputed at session end.
    score = Column(Float, nullable=True)
    score_rationale = Column(Text, nullable=True)
    # Turn-local integrity observations (tab blur, paste, silence, multi-face).
    flags = Column(JSONB, nullable=False, default=list, server_default="[]")
    # Deterministic per-answer cheat verdict: clean|suspect|flagged.
    suspicion = Column(String, nullable=True)
    suspicion_reason = Column(Text, nullable=True)

    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    __table_args__ = (
        UniqueConstraint("session_id", "seq", name="screening_turns_seq_uniq"),
        CheckConstraint("score IS NULL OR (score >= 0 AND score <= 10)",
                        name="screening_turns_score_chk"),
        Index("screening_turns_session_idx", "session_id", "seq"),
        Index("screening_turns_topic_idx", "session_id", "topic_key"),
    )


class ScreeningMedia(Base):
    """Recorded audio/video chunks in S3.

    Chunked because the browser uploads during the interview rather than after
    — a candidate closing the tab must not lose the recording. `expires_at`
    drives the retention sweep; candidate video is sensitive personal data and
    must not accumulate indefinitely.
    """
    __tablename__ = "screening_media"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    session_id = Column(String, ForeignKey("screening_sessions.id", ondelete="CASCADE"), nullable=False)

    kind = Column(String, nullable=False)          # video|audio|screenshot
    s3_key = Column(String, nullable=False)
    chunk_seq = Column(Integer, nullable=False, default=0)
    content_type = Column(String, nullable=True)
    size_bytes = Column(Integer, nullable=True)
    duration_sec = Column(Float, nullable=True)
    # Offset from session start, for stitching chunks in order.
    offset_sec = Column(Float, nullable=True)

    # Retention: null means "keep until policy sweep decides".
    expires_at = Column(DateTime(timezone=True), nullable=True)
    deleted_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    __table_args__ = (
        UniqueConstraint("session_id", "kind", "chunk_seq",
                         name="screening_media_chunk_uniq"),
        Index("screening_media_session_idx", "session_id", "kind", "chunk_seq"),
        Index("screening_media_expiry_idx", "expires_at"),
    )
