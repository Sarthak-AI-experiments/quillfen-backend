"""AI screener — live voice WebSocket.

    ws://.../api/screen/live?token=<invite token>

Wire protocol (browser side):
  -> binary frames        : 16 kHz mono s16le PCM microphone audio
  -> {"type":"ready"}     : candidate pressed start (Sonic then greets)
  -> {"type":"end"}       : candidate ended the interview
  -> {"type":"flag",...}  : integrity events (tab_blur, ...)
  <- binary frames        : 24 kHz mono s16le PCM interviewer speech
  <- {"type":"transcript","role":"user"|"assistant","text":...}
  <- {"type":"interrupted"}          : flush your playback buffer (barge-in)
  <- {"type":"done","message":...}   : interview finished; socket closes

Turns are persisted as the transcripts stream. On close (any reason), the
session is finalized in a worker thread with the same Nova Lite scoring pass
the text mode uses — a dropped connection still yields a scored report if
enough was said, else the session parks as in_progress for resume until the
24h abandon sweep.
"""
import asyncio
import re
import json
import logging

# Set by the app's shutdown hook (app/main.py). A deploy restarts uvicorn: the
# socket must close as "service restart" (1012) so the browser reconnects and
# the interview RESUMES — never send "done" or score half a transcript.
SHUTTING_DOWN = False
from datetime import datetime, timezone

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from starlette.websockets import WebSocketState

from app.database import SessionLocal
from app.models.screening import ScreeningSession, ScreeningTurn
from app.models.candidate import Candidate
from app.services.screening_live import SonicSession, build_system_prompt, default_voice
from app.services.practice import caller_said_goodbye, caller_wrapping_up
from app.services.turn_floor import (Floor, ReplyHold, asks_something, ends_unfinished, says_line,
                                     says_time_is_up, sounds_like_the_end)
from app.config import get_settings
from app.routers.screening_public import _join_open
from app.services.screening_tokens import verify_invite_token, hash_token

log = logging.getLogger(__name__)

# An UNEXPECTED socket drop (network blip, proxy, tab crash) is not the end of
# the interview. The session is parked in_progress and the browser's reconnect
# resumes it; only if nobody comes back within the grace window do we score
# what we have. Keyed by session id -> monotonic stamp of the latest connect,
# so a parked-finalizer can tell "they reconnected" from "they never returned".
_LAST_CONNECT: dict[str, float] = {}
_PARK_GRACE_SEC = 600
_KEEPALIVE_SEC = 15


async def _finalize_if_abandoned(session_id: str, my_connect: float) -> None:
    await asyncio.sleep(_PARK_GRACE_SEC)
    if _LAST_CONNECT.get(session_id) != my_connect:
        return  # a newer socket took over — the interview continued
    log.info("screening %s: parked %ss with no reconnect — scoring what we have", session_id, _PARK_GRACE_SEC)
    _LAST_CONNECT.pop(session_id, None)
    await asyncio.to_thread(_finalize_bg, session_id)

router = APIRouter(prefix="/screen", tags=["AI Screener (public)"])

_END_PHRASE = "this concludes our interview"
# Sonic translates the marker in Hindi calls ("यह बातचीत समाप्त होती है",
# 2026-10-23) — accept those too, or a Hindi interview that runs to the clock
# never ends cleanly.
_END_PHRASES = (_END_PHRASE, "यह बातचीत समाप्त", "बातचीत समाप्त होती", "बातचीत यहीं समाप्त",
                "साक्षात्कार समाप्त", "इंटरव्यू समाप्त", "यहीं समाप्त करते हैं")
_ALLOWED_FLAGS = {
    "tab_blur", "paste", "fullscreen_exit", "multi_face", "no_face",
    "typing", "keyboard_sounds", "background_voice",
}


class _TurnWriter:
    """Accumulates streamed transcript fragments into screening_turns rows.

    Sonic emits assistant text in fragments and user ASR in utterances; we
    treat each assistant burst as (part of) the current question and each user
    utterance as (part of) the answer to the latest question. Sequencing is
    ours, not the model's.
    """

    def __init__(self, session_id: str, compliance: bool = True):
        self.session_id = session_id
        # Off for practice calls: the persona asking "is this political?" is a
        # legitimate objection, not an interviewer touching protected ground.
        self.compliance = compliance
        # Practice: a persona line is a QUESTION turn only when the router has
        # just handed it a scene (or a push-back). Everything else it says after
        # an answer — 'हम्म', 'ठीक है, अगला सवाल' — is an aside, not question N
        # (field report, 2026-11-16: 'अगला सवाल' showed as QUESTION 1 on the caller's screen).
        self.practice = not compliance
        self._expect_question = True
        self.on_question_spoken = None   # set by the router
        self._db = SessionLocal()
        row = (
            self._db.query(ScreeningTurn)
            .filter_by(session_id=session_id)
            .order_by(ScreeningTurn.seq.desc()).first()
        )
        self._seq = row.seq if row else 0
        self._open: ScreeningTurn | None = (
            row if row is not None and row.answer_text is None else None
        )

    _COMPLIANCE_TERMS = (
        "how old are you", "your age", "marital", "married", "pregnan",
        "religio", "caste", "your health", "disabilit", "sexual orientation",
        "political", "union member", "salary history", "children", "family plan",
        # Hindi interviews (2026-10-23): the same protected ground in Devanagari.
        "आपकी उम्र", "उम्र क्या", "शादीशुदा", "शादी हो", "गर्भवती", "धर्म", "जाति", "आपकी सेहत",
        "विकलांग", "राजनीति", "पिछली सैलरी", "बच्चे हैं", "परिवार की योजना",
    )

    def assistant(self, text: str) -> None:
        text = (text or "").strip()
        if not text:
            return
        # Guardrail on OUR side of the conversation: if the model ever wanders
        # into legally protected ground, mark the session for compliance
        # review — visible to the recruiter, never hidden.
        low = text.lower()
        if self.compliance and any(term in low for term in self._COMPLIANCE_TERMS):
            sess = self._db.get(ScreeningSession, self.session_id)
            if sess is not None:
                sess.integrity_flags = list(sess.integrity_flags or []) + [{
                    "flag": "compliance_review", "turn": self._seq + 1,
                    "media_id": None,
                    "at": datetime.now(timezone.utc).isoformat(),
                }]
                self._db.commit()
        # Sonic re-emits the same fragment after an interruption — drop exact
        # repeats already present in the open question.
        if self._open is not None and text in (self._open.question_text or ""):
            return
        if self._open is not None and self._open.answer_text is None and not (self._open.question_text or "").strip():
            self._open.question_text = text
        elif self._open is not None and self._open.answer_text is None:
            self._open.question_text = (self._open.question_text or "") + " " + text
        else:
            self._seq += 1
            kind = "question" if (not self.practice or self._expect_question) else "aside"
            if kind == "question" and self.practice and self.on_question_spoken is not None:
                # the caller's words count toward the NEXT question only from here —
                # counting from the note let the tail of the previous answer bring the
                # next question before this one was answered (field report, 2026-11-16)
                self.on_question_spoken()
            self._expect_question = False
            self._open = ScreeningTurn(
                session_id=self.session_id, seq=self._seq,
                kind=kind, question_text=text,
            )
            self._db.add(self._open)
        self._db.commit()

    def expect_question(self) -> None:
        """The router just handed the persona a scene: its next line is a question."""
        self._expect_question = True

    def user(self, text: str) -> None:
        text = (text or "").strip()
        if not text or self._open is None:
            return
        self._open.answer_text = ((self._open.answer_text or "") + " " + text).strip()[:8000]
        self._db.commit()

    # A turn burns the question budget only when it was a real question that
    # got a real answer. Nudges ("Take up to thirty seconds if you need it"),
    # acknowledgments and re-asks after a false start must not count — they
    # were eating the budget and ending interviews minutes in.
    _NUDGE_MAX_Q_CHARS = 60   # short + no "?" = acknowledgment, not a question
    _MIN_ANSWER_WORDS = 12    # "okay i'll take it" / "it's a" are not answers

    def answered_questions(self) -> int:
        rows = (
            self._db.query(ScreeningTurn.question_text, ScreeningTurn.answer_text)
            .filter(ScreeningTurn.session_id == self.session_id,
                    ScreeningTurn.seq > 2,   # warm-up + strengths orientation are free
                    ScreeningTurn.kind == "question",   # practice asides never count
                    ScreeningTurn.answer_text.isnot(None)).all()
        )
        n = 0
        for q, a in rows:
            if self.practice:
                # a kit question answered in three words is still answered —
                # the counter said 'question 6' after ten had been asked
                n += 1 if (a or "").strip() else 0
                continue
            q = (q or "").strip()
            if "?" not in q and len(q) < self._NUDGE_MAX_Q_CHARS:
                continue
            if len((a or "").split()) < self._MIN_ANSWER_WORDS:
                continue
            n += 1
        return n

    def flag(self, name: str) -> int:
        """Records the flag; returns the running tab-switch total."""
        sess = self._db.get(ScreeningSession, self.session_id)
        if sess is None:
            return 0
        sess.integrity_flags = list(sess.integrity_flags or []) + [
            {"turn": self._seq, "flag": name,
             "at": datetime.now(timezone.utc).isoformat()}
        ]
        self._db.commit()
        return sum(
            1 for f in sess.integrity_flags
            if (f.get("flag") if isinstance(f, dict) else f) == "tab_blur"
        )

    def close(self) -> None:
        self._db.close()


_ASKED_BUDGET = 7000   # chars of "already asked" carried into a fresh stream
# The prompt's own listening-rule scripts — they are turns, not questions.
_NUDGE_RE = re.compile(
    r"finish that thought|please continue|go on\b|take up to thirty seconds|"
    r"say i'm back|seems incomplete", re.I)


def _asked_list(prior) -> str:
    """Every question put to the candidate so far, oldest first, each clipped.
    This is the ONE thing a fresh stream must never lose. 2026-09-04, session
    cde16db6: a 45-minute interview rotated streams seven times; each fresh
    stream saw only the last 8 exchanges, concluded topic 1 was untouched, and
    re-asked its entire bank 35 minutes later ("I have already answered this")
    while 24 bank items had never been asked at all. Questions are OUR text,
    not the candidate's, so listing them is safe under the content filter."""
    qs = []
    for t in prior:
        q = (t.question_text or "").strip()
        if len(q) < 25 and "?" not in q:      # "Noted." / "Go on." are not questions
            continue
        if _NUDGE_RE.search(q) and "?" not in q:   # scripted listening nudges
            continue
        qs.append(q)
    out, used = [], 0
    for i, q in enumerate(reversed(qs)):      # newest verbatim, older as stubs
        clip = 140 if i < 12 else 80
        piece = q[:clip]
        if used + len(piece) + 3 > _ASKED_BUDGET:
            out.append(f"... and {len(qs) - i} earlier questions")
            break
        out.append(piece)
        used += len(piece) + 3
    out.reverse()
    return "\n".join(f"- {x}" for x in out)


def _elapsed_line(db, session_id: str) -> str:
    sess = db.get(ScreeningSession, session_id)
    if sess is None or not sess.started_at:
        return ""
    mins = int((datetime.now(timezone.utc) - sess.started_at).total_seconds() // 60)
    return f"\nElapsed: {mins} of {sess.max_duration_min or 45} minutes."


def _resume_context(db, session_id: str, why: str, level: int = 0) -> str:
    """Briefing for a fresh Sonic stream mid-interview. Three levels, because
    Bedrock's content filter sometimes refuses a prompt that quotes the raw
    transcript (2026-09-03: eight identical re-opens rejected in one second):
      0 = every question asked so far + the last 8 exchanges verbatim
      1 = every question asked so far + only the last unanswered question
      2 = no transcript at all — just 'continue, don't greet'
    Levels 0 and 1 both carry the FULL asked-list: a stream that only knows the
    last few minutes re-asks the bank (see _asked_list)."""
    prior = (
        db.query(ScreeningTurn).filter_by(session_id=session_id)
        .order_by(ScreeningTurn.seq).all()
    )
    if not prior:
        return ""
    elapsed = _elapsed_line(db, session_id)
    tail = ("\nCONTINUE from the next unanswered point. Do NOT greet again, do NOT repeat"
            " the warm-up or the orientation."
            "\nEvery question under ALREADY ASKED is done — never ask it again in any"
            " wording. Choose only bank questions NOT on that list, and do not return to"
            " a topic whose bank is entirely on it. If the whole bank is on the list, ask"
            " deeper follow-ups on answers already given or conclude — repeating a"
            " question is worse than finishing early. If the candidate says they already"
            " answered something, apologise once and move to an unasked question.")
    if level >= 2:
        return (f"\n\n{why} {len(prior)} exchanges have already happened; the candidate"
                " has answered the warm-up and named their strengths." + elapsed
                + "\nCONTINUE from the next unanswered point. Do NOT greet again, do NOT"
                " repeat the warm-up or the orientation, do NOT re-ask answered questions;"
                " if the candidate says they already answered something, apologise once"
                " and move on.")
    asked = _asked_list(prior)
    n_asked = asked.count("\n- ") + (1 if asked else 0)
    head = f"\n\n{why}{elapsed}\n\nALREADY ASKED ({n_asked}) — do not ask again:\n{asked}"
    if level == 1:
        last = prior[-1]
        return (
            head
            + (f"\nThe last question has no answer yet — ask it again briefly: {last.question_text[:300]}"
               if last.question_text and not last.answer_text else "")
            + tail
        )
    lines = []
    for t in prior[-8:]:
        if t.question_text:
            lines.append(f"YOU asked: {t.question_text}")
        if t.answer_text:
            lines.append(f"CANDIDATE answered: {t.answer_text}")
    return (
        head + "\n\nLast exchanges verbatim:\n" + "\n".join(lines)
        + tail + " If the last question above has no answer, ask it again briefly."
    )


async def _start_guarded(make, base_prompt: str, db_factory, session_id: str, why: str, label: str):
    """Open a Sonic stream and make sure it SURVIVES its first moments. A
    prompt the content filter rejects dies ~instantly with a ValidationException
    on the read loop, not in start() — so wait briefly, and step down the
    resume-context ladder when that happens. Returns the live session or None."""
    for level in (0, 1, 2):
        dbr = db_factory()
        try:
            prompt = base_prompt + _resume_context(dbr, session_id, why, level)
        finally:
            dbr.close()
        sess = make(prompt)
        try:
            await sess.start()
        except Exception:
            log.exception("screening %s: sonic %s start failed (level %d)", session_id, label, level)
            continue
        try:
            await asyncio.wait_for(sess.ended.wait(), timeout=1.5)
        except asyncio.TimeoutError:
            if level:
                log.warning("screening %s: sonic %s recovered with reduced context (level %d)", session_id, label, level)
            return sess  # alive after 1.5s — good
        err = sess.last_error
        log.warning("screening %s: sonic %s died immediately (level %d): %s", session_id, label, level, err[:200])
        try:
            await sess.close()
        except Exception:
            pass
        if "content filter" not in err.lower() and "ValidationException" not in err:
            # not a prompt problem — stepping down the ladder won't help; caller backs off
            return None
    return None


def _mark_raised(session_id: str, key: str) -> None:
    """Off the event loop: note a scene the persona was handed (see practice.mark_scene_raised)."""
    from app.services.practice import mark_scene_raised
    db = SessionLocal()
    try:
        mark_scene_raised(db, session_id, key)
    except Exception:
        log.exception("practice %s: could not record raised scene %s", session_id, key)
    finally:
        db.close()


def _finalize_bg(session_id: str) -> None:
    """Run the scoring pass off the event loop; safe to call twice."""
    from app.services.screening import finalize_session
    db = SessionLocal()
    try:
        sess = db.get(ScreeningSession, session_id)
        if sess is None or sess.status != "in_progress":
            return
        finalize_session(db, sess)
        db.commit()
    except Exception:
        log.exception("voice finalize failed for %s", session_id)
        db.rollback()
    finally:
        db.close()


@router.websocket("/live")
async def live_interview(ws: WebSocket):
    token = ws.query_params.get("token") or ""
    sid = verify_invite_token(token)
    if not sid:
        await ws.close(code=4404)
        return

    db = SessionLocal()
    try:
        sess = db.get(ScreeningSession, sid)
        if (
            not sess or sess.deleted_at
            or not sess.invite_token_hash
            or sess.invite_token_hash != hash_token(token)
            or sess.status not in ("invited", "in_progress")
            or not sess.consent_given_at
        ):
            await ws.close(code=4403)
            return
        if not _join_open(sess):
            await ws.close(code=4425)
            return
        if sess.status == "invited":
            sess.status = "in_progress"
            sess.started_at = datetime.now(timezone.utc)
            db.commit()
            try:
                from app.services.screening import notify_screening, screen_context
                ctx = screen_context(db, sess)
                notify_screening(
                    db, sess, "ai_screen_started",
                    title=f"Live now: {ctx['candidate']}'s screening",
                    link_path="/admin/screener",
                    details=[("Scheduled", ctx["slot"] or "unscheduled"), ("Joined", ctx["_ist"](sess.started_at))],
                    dedupe=f"ai-screen-started:{sess.id}",
                )
                db.commit()
            except Exception:
                db.rollback()
        # Reconnect replay: if turns already exist, this is a resumed call —
        # hand the new Sonic session the conversation so far so it continues
        # where it left off instead of re-greeting a stranger.
        base_prompt = build_system_prompt(sess)
        blueprint_for_pacing = dict(sess.blueprint or {})
        if blueprint_for_pacing.get("mode") == "practice":
            # Speech-to-text heard a caller's name as "आर्था" and the persona used it
            # for the whole call. We know the caller's name — say so.
            _cand = db.get(Candidate, sess.candidate_id) if sess.candidate_id else None
            if _cand and _cand.full_name:
                base_prompt += (f"\n\nThe caller's name is {_cand.full_name}. If you hear a name that sounds"
                                f" close to it, it is them — use \"{_cand.full_name.split(' ')[0]} ji\"; never"
                                " repeat a mis-heard version of their name.")
        system_prompt = base_prompt + _resume_context(db, sess.id, "THE CALL DROPPED AND RECONNECTED MID-INTERVIEW.")
        voice_id = default_voice(sess.blueprint)
        session_id = sess.id
        max_sec = (sess.max_duration_min or 45) * 60
    finally:
        db.close()

    await ws.accept()
    import time as _time
    my_connect = _time.monotonic()
    _LAST_CONNECT[session_id] = my_connect
    writer = _TurnWriter(session_id, compliance=(blueprint_for_pacing.get("mode") != "practice"))
    ended_by_model = asyncio.Event()
    max_questions = None
    db2 = SessionLocal()
    try:
        s2 = db2.get(ScreeningSession, session_id)
        max_questions = (s2.max_questions if s2 else None) or 10
    finally:
        db2.close()

    loop = asyncio.get_running_loop()
    # Sonic streams speech in fragments — "this concludes" and "our interview"
    # often arrive separately, so match against a rolling tail, not per-fragment.
    assistant_tail = {"buf": ""}

    # Practice mode: the platform paces the persona's objections (see
    # app.services.practice). Nothing here runs for a screening.
    practice_scenes = list((blueprint_for_pacing or {}).get("topics") or []) \
        if (blueprint_for_pacing or {}).get("mode") == "practice" else []
    pacing = {"caller_turns": 0, "raised": 0, "last_sec": None, "last_turns": 0,
              "answer_words": 0, "pushback_for": None, "raised_keys": set(), "last_scene": None,
              "words_since_scene": 0,
              # a platform line on its way: handed over, not yet heard to the end
              "awaiting": False, "q_seen": False, "q_audio": False, "note_at": 0.0, "note": None,
              "resent": False, "resend": False, "pushback_ready": None, "line": "",
              # the caller's silence counts from the last thing they had to answer —
              # a platform line, or a question of the persona's own that was played.
              # NOT from its fillers: 'ठीक है' / 'ओके' traded back and forth kept
              # resetting the clock and no objection came for a minute (2026-12-10).
              "heard_until": float("-inf"), "mark": False, "mark_at": 0.0}
    say_as = (blueprint_for_pacing or {}).get("say_as") or {}

    # Turn-taking (app/services/turn_floor.py): the router's own view of who
    # has the floor, and the hold that keeps the interviewer's reply back until
    # the caller has really stopped. Both modes — interview and practice.
    floor = Floor()
    hold = ReplyHold(floor, get_settings().screener_reply_hold_sec)
    # The interviewer's output stream as the pump sees it. `open`: a reply has
    # begun and not ended. `discard`: a reply was dropped while Sonic was still
    # producing it (speech arrives in real time), so the rest of it must not
    # leak out. `discard` = "turn": everything until the reply ends.
    # `discard` = a string: the platform handed over that line while the
    # persona was mid-reply. Sonic does not stop for a note — it finishes its
    # own reply in real time and appends the line to the same turn — so until
    # the line begins, each segment is screened: a harmless lead-in ('चलिए,
    # अब सीधे सवाल।') plays, a question of the persona's own does not (`skip`).
    # `mute`: the segment now arriving is not to be spoken (its text said why).
    out = {"open": False, "discard": None, "mute": False}

    def _line_quiet(now: float) -> float:
        """Seconds the caller has been silent since they last had something to
        answer. The interviewer's fillers do not restart it."""
        if pacing["mark"]:
            if floor.ai_speaking(now) or now - pacing["mark_at"] < 1.0:
                return 0.0
            pacing["heard_until"] = max(pacing["heard_until"], floor.play_until)
            pacing["mark"] = False
        return now - max(floor.voice_at, pacing["heard_until"])

    def _veto(text: str) -> str:
        """Why this segment of the persona's must not be spoken ('' = it may).
        Told not to, Sonic still does all three — so the platform does not
        play them."""
        if not practice_scenes:
            return ""
        scenes_left = pacing["raised"] < len(practice_scenes)
        if sounds_like_the_end(text) and not (final_warned or closing_sent or (
                caller_said_goodbye(pacing.get("last_caller_text", "")) and not scenes_left)):
            return "a goodbye the platform did not call for"
        if says_time_is_up(text) and not closing_sent:
            return "'time is up' is the platform's to say"
        last = pacing["last_scene"]
        # In a question round the kit holds the questions. (A situation's
        # audience may break in with one of its own; so may a role-play persona.)
        if last and last.get("min_words") and not final_warned and asks_something(text) \
                and not (pacing["line"] and says_line(text, pacing["line"])):
            return "a question of its own in a question round"
        return ""

    def _drop_reply(why: str, until=None) -> None:
        """Drop the reply being held, and whatever is still to come of it."""
        gone = " ".join(str(v) for k, v in hold.drop() if k == "text")
        if out["open"]:
            out.update(discard=until or "turn", mute=True)
        if gone:
            log.info("screening %s: dropped the interviewer's own reply (%s): %r", session_id, why, gone[:120])

    def _question_spoken():
        pacing["words_since_scene"] = 0
    writer.on_question_spoken = _question_spoken

    def _assistant_now(text: str):
        if pacing["awaiting"] and (text or "").strip() \
                and (not pacing.get("line") or says_line(text, pacing["line"])):
            pacing["q_seen"] = True      # the platform's line itself, not a lead-in before it
        if practice_scenes and (pacing["awaiting"] or asks_something(text)):
            pacing.update(mark=True, mark_at=_time.monotonic())   # something the caller has to answer
        if practice_scenes and ("[SYSTEM NOTE" in text or "system note" in text.lower()):
            # an echoed note is not something the persona said — but it WAS heard;
            # log it so a 'spoke English from the instructions' report is traceable
            log.warning("practice %s: persona echoed a note aloud: %r", session_id, text[:160])
            text = text.split("[SYSTEM NOTE")[0].strip()
            if not text:
                return
        writer.assistant(text)
        assistant_tail["buf"] = (assistant_tail["buf"] + " " + text.lower())[-400:]
        if any(ph in " ".join(assistant_tail["buf"].split()) for ph in _END_PHRASES):
            # A goodbye only ends a practice round once its pool is spent (or the
            # clock says so) — with scenes left, the trainer has more questions.
            scenes_left = bool(practice_scenes) and pacing["raised"] < len(practice_scenes)
            if practice_scenes and not (final_warned or closing_sent
                                        or (caller_said_goodbye(pacing.get("last_caller_text", "")) and not scenes_left)):
                # The persona forged an ending. A practice call ends on the
                # clock or when the caller says goodbye — never on its own say-so.
                # Ignoring the phrase is not enough: the persona has already said
                # goodbye aloud and the caller hangs up (field report, 2026-11-05: a scene's
                # "you have one minute" became the end of a 30-minute call at 4m).
                # Tell it the call is still on so it reopens in character.
                log.info("practice %s: ignoring a premature end phrase", session_id)
                assistant_tail["buf"] = ""
                loop.create_task(sonic.send_text_turn(
                    "[SYSTEM NOTE — not the caller speaking, never repeat this note aloud: the call"
                    " is NOT over — only the platform ends it, and it has not. If a scene had its own"
                    " time limit, only that scene is over. In your NEXT turn say, as yourself, one"
                    " short sentence that you are still on the line and there is more to come, then"
                    " wait. Do not say the closing phrase again until a time-is-up note arrives.]"))
            else:
                ended_by_model.set()
        loop.create_task(
            _safe_send_json(ws, {"type": "transcript", "role": "assistant", "text": text}))

    last_turn_end = _time.monotonic()

    def on_user(text: str):
        if (text or "").strip():
            hold.heard()
        if practice_scenes:
            pacing["answer_words"] += len((text or "").split())
            pacing["words_since_scene"] += len((text or "").split())
            pacing["last_caller_text"] = ((pacing.get("last_caller_text", "") + " " + (text or ""))[-300:])
            # "Thank you" / "bye" with scenes still to come: the trainer keeps the
            # caller on the line — a few more questions — instead of letting the
            # persona take the cue and close (user, 2026-11-12).
            elapsed = (datetime.now(timezone.utc) - started).total_seconds()
            if caller_wrapping_up(text) and pacing["raised"] < len(practice_scenes) \
                    and not (final_warned or closing_sent) \
                    and elapsed - pacing.get("last_hold_sec", -999) > 45:
                pacing["last_hold_sec"] = elapsed
                log.info("practice %s: caller wrapping up early — holding the line", session_id)
                loop.create_task(sonic.send_text_turn(
                    "[SYSTEM NOTE — not the caller speaking, never repeat this note aloud: the caller"
                    " is saying thanks or goodbye, but this round is NOT over — there are more"
                    " questions to come. In your NEXT turn say, as yourself, warmly and in one short"
                    " sentence, that you still have a few more questions and they should stay on the"
                    " line (e.g. 'अरे रुकिए, अभी मेरे कुछ सवाल और हैं।'), then wait. Do not say"
                    " goodbye and do not say the closing phrase.]"))
        writer.user(text)
        loop.create_task(
            _safe_send_json(ws, {"type": "transcript", "role": "user", "text": text}))

    def _platform_line(note: str, why: str, line: str = "") -> None:
        """Send the persona a line of the platform's. Only ever called on a
        free floor. The persona's own held reply gives way to it — that reply
        was a reaction to the answer ('ठीक है', or a question it made up), and
        two lines back to back is the 'two questions at once' complaint."""
        if hold.holding or out["open"]:
            held = " ".join(str(v) for k, v in hold.items if k == "text")
            if asks_something(held) or not line:
                _drop_reply(f"for {why}", until=line or "turn")
            else:
                # a lead-in with no question in it: let it play, the line follows
                out.update(discard=line, mute=False)
        pacing.update(awaiting=True, q_seen=False, q_audio=False, note_at=_time.monotonic(), note=note, line=line)
        hold.keep = True
        writer.expect_question()
        loop.create_task(sonic.send_text_turn(note))

    def _hand_over_if_due(elapsed: float, now: float) -> bool:
        """Hand the persona the next scene if the pacing rule says so — and the
        floor is free. Runs on the loop's tick, never straight from a turn end:
        Sonic calls a turn ended ~2 s into any pause, and a question handed
        over there landed on a caller who was still thinking (field report, 2026-12-09)."""
        from app.services.practice import objection_due, objection_note, spoken
        if floor.ai_speaking(now):
            return False
        if objection_due(elapsed_sec=elapsed, caller_turns=pacing["caller_turns"], raised=pacing["raised"],
                               last_raised_sec=pacing["last_sec"], last_raised_turns=pacing["last_turns"],
                               remaining_sec=max_sec - elapsed, total_scenes=len(practice_scenes),
                               # a scene may say how long it needs (a two-minute address vs a
                               # quick direct question); otherwise the plan's pace
                               gap_sec=((pacing["last_scene"] or {}).get("pace_sec")
                                        or (blueprint_for_pacing or {}).get("pace_sec")),
                               first_after_sec=(blueprint_for_pacing or {}).get("first_after_sec"),
                               gap_turns=(blueprint_for_pacing or {}).get("gap_turns"),
                               first_after_turns=(blueprint_for_pacing or {}).get("first_after_turns"),
                               words_since=pacing["words_since_scene"],
                               min_words=((pacing["last_scene"] or {}).get("min_words")
                                          or (blueprint_for_pacing or {}).get("min_answer_words")),
                               quiet_sec=_line_quiet(now),
                               unfinished=ends_unfinished(pacing.get("last_caller_text", "")),
                               # a scene may ask for a longer silence than the default
                               # (an objection's answer has pauses a one-line fact has not)
                               settle_sec=((pacing["last_scene"] or {}).get("quiet_sec")
                                           or (blueprint_for_pacing or {}).get("quiet_sec"))):
            from app.services.practice import (
                FIRST_OBJECTION_AFTER_SEC, NO_OBJECTIONS_IN_LAST_SEC, next_scene,
            )
            scene = next_scene(
                practice_scenes, pacing["raised_keys"], elapsed_sec=elapsed,
                window_start_sec=(blueprint_for_pacing or {}).get("first_after_sec") or FIRST_OBJECTION_AFTER_SEC,
                window_end_sec=max_sec - NO_OBJECTIONS_IN_LAST_SEC,
                stages=(blueprint_for_pacing or {}).get("stages"),
            ) or practice_scenes[pacing["raised"]]
            pacing["raised_keys"].add(scene.get("key"))
            pacing["last_scene"] = scene
            pacing["words_since_scene"] = 0
            pacing.update(raised=pacing["raised"] + 1, last_sec=elapsed, last_turns=pacing["caller_turns"],
                          pushback_for=scene, pushback_ready=None, resent=False, resend=False)
            log.info("practice %s: handing over scene %s (line quiet %.1fs)", session_id, scene.get("key"),
                     _line_quiet(now))
            said = spoken((scene.get("opening_question") or scene.get("label") or "").strip(), say_as)
            _platform_line(objection_note({"opening_question": said}), f"scene {scene.get('key')}", said)
            loop.create_task(asyncio.to_thread(_mark_raised, session_id, scene.get("key")))
            return True
        return False

    def _practice_tick() -> None:
        """The platform's side of a practice call, once per loop pass."""
        from app.services.practice import ANSWER_QUIET_SEC, UNFINISHED_QUIET_SEC, pushback_note, spoken
        now = _time.monotonic()
        elapsed = (datetime.now(timezone.utc) - started).total_seconds()
        if closing_sent:
            return
        if pacing["awaiting"]:
            # A line is on its way. The answer clock starts when it has been
            # HEARD to the end — not when it was handed over.
            if pacing["resend"] and floor.free(now, ANSWER_QUIET_SEC):
                # the caller spoke over it and Sonic dropped it: say it again
                pacing.update(resend=False, resent=True)
                log.info("practice %s: re-sending a line the caller spoke over", session_id)
                _platform_line(pacing["note"], "a re-sent line", pacing.get("line") or "")
            elif pacing["q_seen"] and pacing["q_audio"] and not hold.holding and not floor.ai_speaking(now):
                pacing.update(awaiting=False, last_sec=elapsed)
                hold.keep = False
            elif not pacing["q_seen"] and not hold.holding and now - pacing["note_at"] > 12:
                if not pacing["resent"] and floor.free(now, 1.0):
                    log.warning("practice %s: the persona did not speak the line it was handed — once more", session_id)
                    pacing["resent"] = True
                    _platform_line(pacing["note"], "an unspoken line", pacing.get("line") or "")
                elif pacing["resent"]:
                    log.warning("practice %s: the persona never spoke the line it was handed", session_id)
                    pacing.update(awaiting=False, last_sec=elapsed)
                    hold.keep = False
            return
        pb = pacing["pushback_ready"]
        if pb is not None:
            need = max(float(pb.get("quiet_sec") or (blueprint_for_pacing or {}).get("quiet_sec") or ANSWER_QUIET_SEC),
                       UNFINISHED_QUIET_SEC if ends_unfinished(pacing.get("last_caller_text", "")) else 0.0)
            if not floor.ai_speaking(now) and _line_quiet(now) >= need:
                pacing["pushback_ready"] = None
                if (max_sec - elapsed) > 150:
                    log.info("practice %s: push-back on %s", session_id, pb.get("key"))
                    said = spoken((pb.get("harder_followup") or "").strip(), say_as)
                    pacing["resent"] = False
                    _platform_line(pushback_note({"harder_followup": said}), f"push-back {pb.get('key')}", said)
            return
        _hand_over_if_due(elapsed, now)

    def on_user_turn_end():
        # informational only — the CLOCK ends the interview, never a count
        # (a 10-question budget once ended a 40-minute slot in 10 minutes)
        nonlocal last_turn_end
        last_turn_end = _time.monotonic()
        if hold.stale():
            # The caller went on after a pause and has now finished again; the
            # reply held from the pause answers half a sentence. Sonic is
            # replying afresh — let that one through instead.
            _drop_reply("the caller talked past it")
        if practice_scenes:
            pacing["caller_turns"] += 1
            from app.services.practice import PUSHBACK_MIN_ANSWER_WORDS
            pacing["answer_words"] = 0
            pb = pacing["pushback_for"]
            # They gave a real answer to the last doubt — one push-back, then
            # done with it. It is only QUEUED here: Sonic calls the turn ended
            # at a 2-second pause, and the tick delivers it on a free floor.
            if pb is not None and pb.get("harder_followup") and not pacing["awaiting"] \
                    and pacing["words_since_scene"] >= PUSHBACK_MIN_ANSWER_WORDS:
                pacing["pushback_for"] = None
                pacing["pushback_ready"] = pb
        answered = writer.answered_questions()
        loop.create_task(_safe_send_json(ws, {
            "type": "progress", "answered": answered, "total": None,
            "target": max_questions,
        }))

    def _new_sonic(prompt: str) -> SonicSession:
        return SonicSession(
            system_prompt=prompt, voice_id=voice_id,
            on_user_text=on_user, on_assistant_text=lambda _t: None,   # read from the queue, in order
            on_user_turn_end=on_user_turn_end,
        )

    sonic = await _start_guarded(_new_sonic, base_prompt, SessionLocal, session_id,
                                 "THE CALL DROPPED AND RECONNECTED MID-INTERVIEW.", "start")
    if sonic is None:
        log.error("sonic start failed for %s", session_id)
        await _safe_send_json(ws, {"type": "error", "code": "interviewer_unavailable",
                                   "message": "Our interviewer couldn't connect — this is on our"
                                              " side. Wait a minute and press Join again."})
        await ws.close(code=4500)
        writer.close()
        return
    reopens = 0          # unplanned failures only — planned rotations don't count
    MAX_REOPENS = 8
    # Nova Sonic caps a bidirectional stream at 8 minutes. Every interview
    # longer than that used to run into the ceiling, die, and only THEN get
    # re-opened — the candidate heard dead air plus a backoff sleep every 8
    # minutes ("the agent got stuck"). Rotate ahead of the ceiling instead,
    # between turns, so the swap lands in a natural gap.
    SONIC_CEILING_SEC = 8 * 60
    # 394c781f's stream died at 423s, short of the nominal 480s ceiling, so the
    # margin has to cover an early cut too: rotate from 5m30s and force it by
    # 6m30s rather than trusting the full 8 minutes.
    ROTATE_AT_SEC = 330
    stream_started = _time.monotonic()

    started = datetime.now(timezone.utc)
    audio_in_bytes = 0    # mic:    16 kHz * 2 B = 32000 B/s
    audio_out_bytes = 0   # speech: 24 kHz * 2 B = 48000 B/s

    async def _forward(chunk: bytes) -> bool:
        nonlocal audio_out_bytes
        audio_out_bytes += len(chunk)
        floor.sent(_time.monotonic(), len(chunk))
        if pacing["awaiting"] and pacing["q_seen"]:
            pacing["q_audio"] = True
        if ws.client_state == WebSocketState.CONNECTED:
            try:
                await ws.send_bytes(chunk)
            except Exception:
                return False
        return True

    async def _release() -> bool:
        """The caller has stayed quiet: speak the held reply. Audio first — a
        closing phrase in the text ends the loop, and the words must be out."""
        items = hold.take()
        for kind, payload in items:
            if kind == "audio" and not await _forward(payload):
                return False
        for kind, payload in items:
            if kind == "text":
                _assistant_now(payload)
        return True

    async def pump_down(src: SonicSession):
        """Sonic's output -> browser, through the reply hold. One pump per
        Sonic stream. Text, audio, barge-in and end-of-reply arrive on one
        queue in the order Sonic produced them."""
        out.update(open=False, discard=None, mute=False)
        while True:
            try:
                # while a reply is held, wake up to see whether it may go
                item = await asyncio.wait_for(src.audio_out.get(), timeout=0.1 if hold.holding else None)
            except asyncio.TimeoutError:
                item = ()
            now = _time.monotonic()
            if item is None:
                if hold.holding:
                    await _release()
                return
            if isinstance(item, (bytes, bytearray)):
                if not out["mute"]:
                    out["open"] = True
                    if not hold.offer(now, "audio", item) and not await _forward(item):
                        return
            elif item and item[0] == "text":
                # Text comes first, then that segment's audio: decide here
                # whether the segment is spoken at all.
                text = item[1]
                why = ""
                if out["discard"] not in (None, "turn") and says_line(text, out["discard"]):
                    out["discard"] = None                      # the platform's line starts here
                if out["discard"] == "turn":
                    why = "rest of a dropped reply"
                elif out["discard"] is not None and asks_something(text):
                    why = "the persona's own question ahead of the platform's line"
                else:
                    why = _veto(text)
                out["mute"] = bool(why)
                if why:
                    log.info("screening %s: not spoken (%s): %r", session_id, why, text[:120])
                else:
                    out["open"] = True
                    if not hold.offer(now, "text", text):
                        _assistant_now(text)
            elif item and item[0] == "end":
                # the reply is over; whatever comes next is a new one
                out.update(open=False, discard=None, mute=False)
            elif item and item[0] == "interrupted":
                src.interrupted.clear()
                if hold.holding:
                    # the caller spoke again before a word of it was played
                    was_platform_line = hold.keep
                    _drop_reply("the caller went on")
                    if was_platform_line and pacing["awaiting"] and not pacing["resent"]:
                        pacing["resend"] = True
                elif floor.caller_quiet(now) < 2.0:
                    floor.cut(now)
                    await _safe_send_json(ws, {"type": "interrupted"})
                # else: nobody is speaking on the caller's side (the mic is
                # muted while the interviewer plays) — Sonic cut ITSELF short,
                # e.g. for a platform note. Flushing the browser's buffer here
                # would chop the line that is playing.
            if hold.holding and hold.due(now):
                # the platform's own line outranks the persona's reply:
                # let the practice tick claim the quiet floor first
                if practice_scenes:
                    _practice_tick()
                if hold.holding and not await _release():
                    return

    down = asyncio.create_task(pump_down(sonic))
    terminated = False
    clean_end = False    # the interview actually finished (end / time / model close)
    going_away = False   # server shutting down mid-call (deploy) — pause, don't finish
    last_ping = _time.monotonic()
    final_warned = False
    closing_sent = False

    async def reopen_sonic(reason: str, planned: bool = False) -> bool:
        """Sonic's stream ended under us (session ceiling / idle / error) while
        the interview is still on — open a fresh stream briefed with the
        conversation so far and carry on. The candidate hears a short pause,
        not silence until they give up."""
        nonlocal sonic, down, reopens, stream_started
        if planned:
            log.info("screening %s: rotating sonic stream at %ds ahead of the 8-min ceiling",
                     session_id, int(_time.monotonic() - stream_started))
        else:
            reopens += 1
            if reopens > MAX_REOPENS:
                log.error("screening %s: sonic re-open limit hit (%s)", session_id, reason)
                return False
            log.warning("screening %s: sonic stream ended (%s: %s) — re-opening #%d", session_id, reason, sonic.last_error[:120], reopens)
        try:
            await sonic.close()
        except Exception:
            pass
        down.cancel()
        # whatever the old stream was about to say dies with it
        hold.drop()
        out.update(open=False, discard=None, mute=False)
        hold.keep = False
        if pacing["awaiting"]:
            pacing.update(awaiting=False, last_sec=(datetime.now(timezone.utc) - started).total_seconds())
        # back off between attempts — Bedrock-side timeouts clear in seconds,
        # and hammering the same prompt eight times in one second helps nobody.
        # A planned rotation is not a failure: no backoff, or we manufacture the
        # very gap we are rotating to avoid.
        if not planned:
            await asyncio.sleep(min(8, 1.5 * reopens))
        fresh = await _start_guarded(_new_sonic, base_prompt, SessionLocal, session_id,
                                     "THE VOICE LINK WAS RE-ESTABLISHED MID-INTERVIEW.", "re-open")
        if fresh is None:
            return False
        sonic = fresh
        stream_started = _time.monotonic()
        down = asyncio.create_task(pump_down(sonic))
        try:
            await sonic.send_text_turn(
                "[SYSTEM NOTE — not the candidate speaking: the voice link was just"
                " re-established. Without greeting or apologising, continue from the"
                " next unanswered point in one short sentence.]")
        except Exception:
            log.warning("screening %s: post-reopen nudge failed", session_id)
        return True
    try:
        while True:
            if ended_by_model.is_set():
                clean_end = True
                break
            elapsed = (datetime.now(timezone.utc) - started).total_seconds()
            # Hard stop = cap + 90s grace so the closing script can finish;
            # the model is told to close at the cap itself.
            if elapsed > max_sec + 90:
                clean_end = True
                break
            # Rotate BEFORE Sonic's 8-minute ceiling kills the stream. Prefer a
            # moment just after a candidate turn ended (a natural gap); if no
            # turn boundary shows up, rotate anyway rather than hit the ceiling.
            age = _time.monotonic() - stream_started
            if age > ROTATE_AT_SEC and not sonic.ended.is_set() and not closing_sent:
                quiet = (_time.monotonic() - last_turn_end) < 2.5
                # not while a platform line is on its way to the caller — the
                # fresh stream would never say it — unless the ceiling is near
                if (quiet and not pacing["awaiting"]) or age > 390:
                    if not await reopen_sonic("ceiling rotation", planned=True):
                        # We closed a stream that was still healthy, so a failed
                        # rotation must NOT end the interview — fall through to
                        # the unplanned path, which backs off and retries within
                        # the re-open budget before giving up.
                        log.warning("screening %s: planned rotation failed — falling back to recovery", session_id)
                        sonic.ended.set()
                    else:
                        continue
            # Sonic's stream ended but the interview hasn't — re-open it.
            if sonic.ended.is_set():
                if not await reopen_sonic("stream ended"):
                    clean_end = True
                    break
                continue
            # keepalive: candidates think in silence, and a socket with nothing
            # flowing server->client for a minute is what idle-timeout proxies
            # cut. The browser ignores unknown message types.
            if _time.monotonic() - last_ping > _KEEPALIVE_SEC:
                last_ping = _time.monotonic()
                await _safe_send_json(ws, {"type": "ping"})
            # Practice: scenes, push-backs and re-sent lines are all handed over
            # here, on the clock and a free floor — never from a turn end.
            if practice_scenes:
                _practice_tick()
            # Five minutes before the cap: make the next question the last one.
            # Delivered as an operator note through the text channel — the
            # prompt teaches it that bracketed SYSTEM notes are not candidate speech.
            if not final_warned and elapsed > max_sec - 300:
                final_warned = True
                try:
                    await sonic.send_text_turn(
                        "[SYSTEM NOTE — not the candidate speaking: about five minutes"
                        " remain. Ask ONE final question now and tell the candidate"
                        " it's the last one. After their answer, close the interview.]"
                    )
                except Exception:
                    log.warning("final-question nudge failed for %s", session_id)
            # At the cap: close now, no more questions.
            if not closing_sent and elapsed > max_sec:
                closing_sent = True
                try:
                    await sonic.send_text_turn(
                        "[SYSTEM NOTE — not the candidate speaking: time is up. Do not"
                        " ask anything further. Deliver the closing script now.]"
                    )
                except Exception:
                    log.warning("closing nudge failed for %s", session_id)
            try:
                msg = await asyncio.wait_for(ws.receive(), timeout=2.0)
            except asyncio.TimeoutError:
                continue
            if msg.get("type") == "websocket.disconnect":
                log.info("screening %s: browser disconnected at %ds", session_id,
                         int((datetime.now(timezone.utc) - started).total_seconds()))
                break
            if msg.get("bytes") is not None:
                audio_in_bytes += len(msg["bytes"])
                floor.mic(_time.monotonic(), msg["bytes"])
                try:
                    await sonic.send_audio(msg["bytes"])
                except Exception:
                    # a dead input stream is the same failure as a dead output
                    # stream — the next loop iteration re-opens it
                    sonic.ended.set()
            elif msg.get("text"):
                try:
                    data = json.loads(msg["text"])
                except ValueError:
                    continue
                kind = data.get("type")
                if kind == "ready":
                    # kick the greeting NOW — no more dead air waiting for the
                    # candidate to speak first
                    try:
                        await sonic.send_text_turn(
                            "I've joined the call and I'm ready to begin.")
                    except Exception:
                        log.exception("ready turn failed for %s", session_id)
                    continue
                if kind == "end":
                    log.info("screening %s: ended by the candidate at %ds", session_id,
                             int((datetime.now(timezone.utc) - started).total_seconds()))
                    clean_end = True
                    break
                if kind == "flag" and data.get("name") in _ALLOWED_FLAGS:
                    switches = writer.flag(data["name"])
                    if data["name"] == "tab_blur":
                        from app.routers.screening_public import TAB_SWITCH_LIMIT
                        if switches > TAB_SWITCH_LIMIT:
                            terminated = True
                            await _safe_send_json(ws, {
                                "type": "terminated",
                                "message": "The interview has ended: you switched away too many times.",
                            })
                            break
                        await _safe_send_json(ws, {
                            "type": "tab_warning",
                            "count": switches,
                            "left": TAB_SWITCH_LIMIT - switches,
                        })
    except WebSocketDisconnect:
        pass
    except asyncio.CancelledError:
        # uvicorn cancels handlers on SIGTERM — this is a restart, not an end.
        going_away = True
    finally:
        down.cancel()
        await sonic.close()
        writer.close()
        if going_away or SHUTTING_DOWN:
            log.info("screening %s: server restarting — pausing interview (1012)", session_id)
            if ws.client_state == WebSocketState.CONNECTED:
                try:
                    await ws.close(code=1012, reason="Service restart — reconnecting")
                except Exception:
                    pass
            # No "done", no scoring: the candidate's browser reconnects and the
            # resume briefing carries the conversation forward.
            return
        if not clean_end and not terminated:
            # The socket dropped under us (network/proxy/tab) — that is NOT the
            # end of the interview. Park it: status stays in_progress so the
            # reconnect is accepted, and score only if nobody returns.
            # (2026-09-03: a 100-second interview was finalized on a drop and
            # every reconnect then got 403.)
            log.warning("screening %s: socket dropped mid-interview — parked, %ss grace", session_id, _PARK_GRACE_SEC)
            def _stamp_partial():
                db2 = SessionLocal()
                try:
                    s2 = db2.get(ScreeningSession, session_id)
                    if s2 is not None:
                        s2.audio_in_sec = (s2.audio_in_sec or 0) + audio_in_bytes // 32000
                        s2.audio_out_sec = (s2.audio_out_sec or 0) + audio_out_bytes // 48000
                        db2.commit()
                finally:
                    db2.close()
            await asyncio.to_thread(_stamp_partial)
            asyncio.get_running_loop().create_task(_finalize_if_abandoned(session_id, my_connect))
            return
        _LAST_CONNECT.pop(session_id, None)
        # does a coding stage follow? (challenge designed and not yet submitted)
        coding_pending = False
        if not terminated:
            db3 = SessionLocal()
            try:
                s3 = db3.get(ScreeningSession, session_id)
                bp3 = (s3.blueprint or {}) if s3 else {}
                has_challenges = bool(bp3.get("coding_enabled")) and bool(
                    bp3.get("coding_challenges") or bp3.get("coding_challenge"))
                c3 = (s3.coding or {}) if s3 else {}
                all_done = bool(c3.get("submitted_at")) or (
                    bool(c3.get("challenges"))
                    and all(ch.get("submitted_at") for ch in c3["challenges"])
                )
                coding_pending = bool(s3 and has_challenges and not all_done)
            finally:
                db3.close()
        if ws.client_state == WebSocketState.CONNECTED:
            await _safe_send_json(ws, {
                "type": "done",
                "coding_pending": coding_pending,
                "message": (
                    "One last step — a short coding exercise." if coding_pending
                    else "Thanks for your time! The team will review and be in touch."
                ),
            })
            try:
                await ws.close()
            except Exception:
                pass
        # stamp audio usage, then score whatever we captured (thread: LLM calls)
        log.info("screening %s audio bytes: in=%d out=%d", session_id, audio_in_bytes, audio_out_bytes)
        def _stamp_usage():
            db2 = SessionLocal()
            try:
                s2 = db2.get(ScreeningSession, session_id)
                if s2 is not None:
                    s2.audio_in_sec = (s2.audio_in_sec or 0) + audio_in_bytes // 32000
                    s2.audio_out_sec = (s2.audio_out_sec or 0) + audio_out_bytes // 48000
                    db2.commit()
            finally:
                db2.close()
        await asyncio.to_thread(_stamp_usage)
        if terminated:
            def _terminate():
                from app.routers.screening_public import _terminate_for_cheating, TAB_SWITCH_LIMIT
                db4 = SessionLocal()
                try:
                    s4 = db4.get(ScreeningSession, session_id)
                    if s4 and s4.status == "in_progress":
                        _terminate_for_cheating(
                            db4, s4,
                            f"Ended automatically: more than {TAB_SWITCH_LIMIT} tab switches"
                            " during the voice interview. The candidate was warned each time.",
                        )
                        db4.commit()
                finally:
                    db4.close()
            await asyncio.to_thread(_terminate)
        elif not coding_pending:
            await asyncio.to_thread(_finalize_bg, session_id)
        # else: finalize happens in /screen/coding/submit


async def _safe_send_json(ws: WebSocket, payload: dict) -> None:
    if ws.client_state == WebSocketState.CONNECTED:
        try:
            await ws.send_json(payload)
        except Exception:
            pass
