"""Nova Sonic bridge — speech-to-speech transport for the AI screener.

One SonicSession per live interview: it owns the bidirectional Bedrock stream,
relays candidate audio up and interviewer audio down, and surfaces transcript
events so the router can persist turns. The conversational brain here is Nova
Sonic itself (primed with the blueprint); final scoring stays with the separate
Nova Lite pass in screening.finalize_session, so nothing said in the room can
steer the rubric.

Audio contract with the browser:
  in  : 16 kHz mono 16-bit LPCM frames (raw bytes over WS)
  out : 24 kHz mono 16-bit LPCM frames (raw bytes over WS)

Event protocol (Nova Sonic, aws-sdk-bedrock-runtime 0.11):
  sessionStart -> promptStart -> [SYSTEM text content] -> AUDIO content stream
  responses: textOutput (role USER = ASR, role ASSISTANT = interviewer),
             audioOutput (base64 LPCM), contentStart/End, completionEnd.
"""
import asyncio
import base64
import json
import logging
import uuid
from typing import AsyncIterator, Callable, Optional

# The Sonic SDK needs Python >= 3.12 and is marker-gated in requirements.txt.
# Import lazily so the whole API still boots on hosts without it — the voice
# endpoint then fails per-session with a clear error instead of at startup.
try:
    from aws_sdk_bedrock_runtime.client import AsyncBedrockRuntimeClient, AsyncBedrockRuntimeConfig
    from aws_sdk_bedrock_runtime.models import (
        BidirectionalInputPayloadPart,
        InvokeModelWithBidirectionalStreamInputChunk,
        InvokeModelWithBidirectionalStreamOperationInput,
    )
    VOICE_AVAILABLE = True
    _VOICE_IMPORT_ERROR = None
except ImportError as _e:  # pragma: no cover — py<3.12 hosts only
    VOICE_AVAILABLE = False
    _VOICE_IMPORT_ERROR = str(_e)

from app.config import get_settings

log = logging.getLogger(__name__)

SONIC_MODEL_ID = "amazon.nova-2-sonic-v1:0"
VOICE_ID = "matthew"
# tiffany/matthew are polyglot (switch language mid-call); kiara/arjun are the
# Indian-English + Hindi voices (AWS: sonic-language-support). Verified live
# on amazon.nova-2-sonic-v1:0 in us-west-2 on 2026-10-23: all five answer a
# Hindi prompt in Devanagari with audio.
ALLOWED_VOICES = {"matthew", "tiffany", "amy", "kiara", "arjun"}
HINDI_LANGS = {"hindi", "hinglish"}


def default_voice(bp: dict | None) -> str:
    """The recruiter's pick, else a voice that suits the language: Hindi
    interviews default to kiara (native hi-IN) rather than the US-English
    polyglot, which speaks Hindi but with an American cadence."""
    bp = bp or {}
    v = bp.get("voice")
    if v in ALLOWED_VOICES:
        return v
    hindi = (bp.get("language") or "").strip().lower() in HINDI_LANGS
    if bp.get("mode") == "practice":
        # The voice must match the persona: "Shri Arvind Jain" answered in a
        # woman's voice on the first real call (2026-10-23).
        male = ((bp.get("persona") or {}).get("gender") or "").lower() == "male"
        return ("arjun" if male else "kiara") if hindi else ("matthew" if male else "tiffany")
    return "kiara" if hindi else VOICE_ID


def language_brief(language: str | None) -> str:
    """The language instruction for the live interviewer. Hinglish = Hindi
    sentences with English technical words left as they are — how Indian
    candidates actually speak at work."""
    lang = (language or "English").strip()
    low = lang.lower()
    if low == "english":
        return ""
    if low == "hindi":
        return ("\n\nConduct the ENTIRE interview in Hindi. Speak natural, conversational Hindi —"
                " not textbook Hindi. Technical terms and product names may stay in English; the"
                " candidate will mix English words in and that is fine. Write your text in Devanagari.")
    if low == "hinglish":
        return ("\n\nConduct the ENTIRE interview in Hinglish — Hindi sentences with English words"
                " wherever an Indian professional would naturally use them (technical terms, job"
                " words, numbers). Never switch to full English. Write your text in Devanagari.")
    return f"\n\nConduct the ENTIRE interview in {lang}."


def _fresh_credentials_resolver():
    """Credentials for ONE Sonic stream, resolved fresh from boto3's chain.

    Never cache these in the process environment. The previous version
    snapshotted them into AWS_ACCESS_KEY_ID/... for the smithy SDK -- and
    boto3's chain reads the environment BEFORE the instance role, so every later
    "refresh" was handed back the snapshot it had itself written, stale. On EC2
    the role token expires ~6h after first use: from 2026-09-07 13:21 UTC every
    interview for 17 hours died at start with ExpiredTokenException while S3
    (its own boto3 client) kept working. A fresh boto3.Session() per stream is
    one IMDS round-trip on the instance -- milliseconds, once per 5.5 minutes."""
    import boto3
    from smithy_aws_core.identity import AWSCredentialsIdentity, StaticCredentialsResolver
    creds = boto3.Session().get_credentials()
    if creds is None:
        raise RuntimeError("No AWS credentials available for Nova Sonic")
    frozen = creds.get_frozen_credentials()
    return StaticCredentialsResolver(identity=AWSCredentialsIdentity(
        access_key_id=frozen.access_key,
        secret_access_key=frozen.secret_key,
        session_token=frozen.token or None,
        expiration=getattr(creds, "_expiry_time", None),
    ))


class SonicSession:
    """Wraps one bidirectional stream. Not reusable."""

    def __init__(self, *, system_prompt: str, voice_id: str = VOICE_ID,
                 on_user_text: Callable[[str], None],
                 on_assistant_text: Callable[[str], None],
                 on_user_turn_end: Callable[[], None] | None = None):
        self.system_prompt = system_prompt
        self.voice_id = voice_id if voice_id in ALLOWED_VOICES else VOICE_ID
        self.on_user_text = on_user_text
        self.on_assistant_text = on_assistant_text
        self.on_user_turn_end = on_user_turn_end
        # content-block bookkeeping: id -> (role, generation_stage)
        self._content_meta: dict[str, tuple[str, str]] = {}
        self.prompt_name = str(uuid.uuid4())
        self.audio_content_name = str(uuid.uuid4())
        self._stream = None
        self._closed = False
        # Everything the interviewer produces, in the order Sonic produced it:
        #   bytes               24 kHz PCM speech
        #   ("text", str)       the words of the segment whose audio follows
        #   ("interrupted",)    barge-in: Sonic heard the caller and stopped
        #   ("end", reason)     the reply is over (END_TURN / INTERRUPTED)
        #   None                the stream ended
        # One queue, because the router holds a reply back or drops it as a
        # whole (turn_floor.ReplyHold) — text, audio and boundaries must not
        # overtake each other. Assistant text therefore does NOT go through
        # on_assistant_text; the router's pump reads it here.
        self.audio_out: asyncio.Queue = asyncio.Queue()
        # barge-in flag, kept for callers that only want to know it happened
        self.interrupted = asyncio.Event()
        # set when Sonic's output stream ends for ANY reason (ModelStreamError,
        # timeout, session ceiling). The router watches it and re-opens a fresh
        # stream briefed with the conversation so far — otherwise the candidate
        # sits in silence on a live WebSocket and nobody notices (2026-09-02).
        self.ended = asyncio.Event()
        self.last_error = ""   # why the read loop died, for the router's re-open ladder

    async def start(self) -> None:
        if not VOICE_AVAILABLE:
            raise RuntimeError(
                "Nova Sonic SDK unavailable (needs Python >= 3.12): "
                + str(_VOICE_IMPORT_ERROR)
            )
        s = get_settings()
        from smithy_http.aio.crt import AWSCRTHTTPClient
        cfg = await AsyncBedrockRuntimeConfig.resolve(
            region=s.bedrock_region,
            endpoint_uri=f"https://bedrock-runtime.{s.bedrock_region}.amazonaws.com",
            # duplex event streaming requires the CRT transport; the default
            # aiohttp transport refuses bidirectional operations.
            transport=AWSCRTHTTPClient(),
        )
        cfg.aws_credentials_identity_resolver = _fresh_credentials_resolver()
        client = AsyncBedrockRuntimeClient(config=cfg)
        self._stream = await client.invoke_model_with_bidirectional_stream(
            InvokeModelWithBidirectionalStreamOperationInput(model_id=SONIC_MODEL_ID)
        )
        for ev in self._session_start_events():
            await self._send(ev)
        self._reader = asyncio.create_task(self._read_loop())

    def _session_start_events(self) -> list[dict]:
        pn = self.prompt_name
        sys_content = str(uuid.uuid4())
        session_start: dict = {"inferenceConfiguration": {
            "maxTokens": 1024, "topP": 0.9, "temperature": 0.7}}
        # The most patient endpointing the model offers. It is still only ~2 s —
        # the router's ReplyHold (turn_floor.py) is what really waits.
        sensitivity = (get_settings().screener_endpointing or "").strip().upper()
        if sensitivity in ("HIGH", "MEDIUM", "LOW"):
            session_start["turnDetectionConfiguration"] = {"endpointingSensitivity": sensitivity}
        return [
            {"event": {"sessionStart": session_start}},
            {"event": {"promptStart": {
                "promptName": pn,
                "textOutputConfiguration": {"mediaType": "text/plain"},
                "audioOutputConfiguration": {
                    "mediaType": "audio/lpcm", "sampleRateHertz": 24000,
                    "sampleSizeBits": 16, "channelCount": 1,
                    "voiceId": self.voice_id, "encoding": "base64",
                    "audioType": "SPEECH",
                },
            }}},
            {"event": {"contentStart": {
                "promptName": pn, "contentName": sys_content, "type": "TEXT",
                "interactive": True, "role": "SYSTEM",
                "textInputConfiguration": {"mediaType": "text/plain"},
            }}},
            {"event": {"textInput": {
                "promptName": pn, "contentName": sys_content,
                "content": self.system_prompt,
            }}},
            {"event": {"contentEnd": {"promptName": pn, "contentName": sys_content}}},
            {"event": {"contentStart": {
                "promptName": pn, "contentName": self.audio_content_name,
                "type": "AUDIO", "interactive": True, "role": "USER",
                "audioInputConfiguration": {
                    "mediaType": "audio/lpcm", "sampleRateHertz": 16000,
                    "sampleSizeBits": 16, "channelCount": 1,
                    "audioType": "SPEECH", "encoding": "base64",
                },
            }}},
        ]

    async def _send(self, event: dict) -> None:
        chunk = InvokeModelWithBidirectionalStreamInputChunk(
            value=BidirectionalInputPayloadPart(
                bytes_=json.dumps(event).encode("utf-8"))
        )
        await self._stream.input_stream.send(chunk)

    async def send_text_turn(self, text: str) -> None:
        """Inject a USER text turn. Sonic only 'hears' audio — the client's
        JSON ready-ping never reached it, so interviews opened with dead air
        until the candidate spoke. This makes the greeting instant."""
        cid = str(uuid.uuid4())
        await self._send({"event": {"contentStart": {
            "promptName": self.prompt_name, "contentName": cid, "type": "TEXT",
            "interactive": True, "role": "USER",
            "textInputConfiguration": {"mediaType": "text/plain"},
        }}})
        await self._send({"event": {"textInput": {
            "promptName": self.prompt_name, "contentName": cid, "content": text,
        }}})
        await self._send({"event": {"contentEnd": {
            "promptName": self.prompt_name, "contentName": cid}}})

    async def send_audio(self, pcm16k: bytes) -> None:
        if self._closed:
            return
        await self._send({"event": {"audioInput": {
            "promptName": self.prompt_name,
            "contentName": self.audio_content_name,
            "content": base64.b64encode(pcm16k).decode(),
        }}})

    async def _read_loop(self) -> None:
        try:
            while not self._closed:
                output = await self._stream.await_output()
                result = await output[1].receive()
                if result is None or result.value is None or result.value.bytes_ is None:
                    break
                data = json.loads(result.value.bytes_.decode("utf-8"))
                ev = data.get("event") or {}
                if "textOutput" in ev:
                    role = (ev["textOutput"].get("role") or "").upper()
                    text = ev["textOutput"].get("content") or ""
                    cid = ev["textOutput"].get("contentId") or ""
                    # Sonic emits an interruption marker inside textOutput
                    if '{ "interrupted" : true }' in text:
                        self.interrupted.set()
                        self.audio_out.put_nowait(("interrupted",))
                        continue
                    # Assistant text arrives TWICE per utterance: a streamed
                    # SPECULATIVE copy and a FINAL copy. Rendering both doubled
                    # every line of the transcript — keep SPECULATIVE only.
                    stage = (self._content_meta.get(cid) or ("", ""))[1]
                    if role == "ASSISTANT" and stage == "FINAL":
                        continue
                    if role == "USER":
                        self.on_user_text(text)
                    elif role == "ASSISTANT":
                        self.audio_out.put_nowait(("text", text))
                elif "audioOutput" in ev:
                    self.audio_out.put_nowait(
                        base64.b64decode(ev["audioOutput"]["content"]))
                elif "contentStart" in ev:
                    cs = ev["contentStart"]
                    stage = ""
                    try:
                        stage = json.loads(cs.get("additionalModelFields") or "{}").get("generationStage", "")
                    except ValueError:
                        pass
                    if cs.get("contentId"):
                        self._content_meta[cs["contentId"]] = (
                            (cs.get("role") or "").upper(), stage)
                    if cs.get("type") == "AUDIO":
                        self.interrupted.clear()
                elif "contentEnd" in ev:
                    ce = ev["contentEnd"]
                    meta = self._content_meta.pop(ce.get("contentId") or "", None)
                    # the candidate finished an utterance — the router uses this
                    # to enforce the question budget WITHOUT cutting speech off
                    if meta and meta[0] == "USER" and self.on_user_turn_end:
                        self.on_user_turn_end()
                    # Sonic speaks a reply in segments (PARTIAL_TURN between
                    # them); END_TURN / INTERRUPTED closes the reply.
                    reason = (ce.get("stopReason") or "").upper()
                    if meta and meta[0] == "ASSISTANT" and reason in ("END_TURN", "INTERRUPTED"):
                        self.audio_out.put_nowait(("end", reason))
        except Exception as e:  # noqa: BLE001
            self.last_error = f"{type(e).__name__}: {e}"[:400]
            if not self._closed:
                log.exception("sonic read loop died")
        finally:
            self.audio_out.put_nowait(None)  # sentinel: playback drained
            self.ended.set()

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        pn = self.prompt_name
        try:
            await self._send({"event": {"contentEnd": {
                "promptName": pn, "contentName": self.audio_content_name}}})
            await self._send({"event": {"promptEnd": {"promptName": pn}}})
            await self._send({"event": {"sessionEnd": {}}})
            await self._stream.input_stream.close()
        except Exception:
            pass
        try:
            self._reader.cancel()
        except Exception:
            pass


def build_system_prompt(sess) -> str:
    """Same rules as the text engine, plus the pre-generated topic plan, plus
    voice etiquette. Nova Sonic gets the whole brief up front."""
    if (sess.blueprint or {}).get("mode") == "practice":
        from app.services.practice import build_live_prompt
        return build_live_prompt(sess)
    from app.services.screening import (
        INTERVIEWER_SYSTEM, _banned_topics, blueprint_plan_text, jd_requirements_text,
    )
    bp = sess.blueprint or {}
    has_coding = bool(bp.get("coding_enabled")) and bool(
        bp.get("coding_challenges") or bp.get("coding_challenge"))
    plan = blueprint_plan_text(sess)
    reqs = jd_requirements_text(sess)
    n_topics = max(1, len(bp.get("topics") or []))
    minutes = sess.max_duration_min or 45
    per_topic = max(3, (minutes - 8) // n_topics)   # minus warm-up/orientation/close
    topic_labels = [t.get("label") or t.get("key") for t in (bp.get("topics") or []) if t]
    topics_spoken = ", ".join(topic_labels[:-1]) + (f" and {topic_labels[-1]}" if len(topic_labels) > 1 else (topic_labels[0] if topic_labels else ""))
    flags = "\n".join(f"- {f}" for f in (bp.get("resume_red_flags") or []))
    language = bp.get("language") or "English"
    return (
        INTERVIEWER_SYSTEM.format(banned=_banned_topics())
        + language_brief(language)
        + "\n\nYou are speaking with the candidate over VOICE. Speak SLOWLY and calmly —"
          " a measured, unhurried pace, short sentences, a small pause between them."
          " Keep every turn to 1-2 sentences. Never read lists aloud.\n"
          "\nLISTENING RULES — these outrank everything else in this brief:\n"
          "- A human interviewer waits. Candidates pause mid-answer to think, breathe,"
          " and find words; a silence of a few seconds is NOT the end of their turn.\n"
          "- If what you heard is a FRAGMENT — a few words, half a sentence, a thought"
          " that stops mid-way (e.g. 'the last row', 'also in RAG the major part is'),"
          " they were still talking. Do NOT ask the next question. Say only 'Go on.'"
          " or 'Please finish that thought.' and wait in silence.\n"
          "- Treat any reply under about 25 words as probably unfinished unless it is"
          " clearly a complete answer ('I haven't worked with SLMs'). Invite them to"
          " continue before you evaluate or move on.\n"
          "- Never acknowledge at all until the candidate has actually finished a"
          " complete answer — and even then, usually just ask the next question"
          " rather than acknowledging (see the demeanour rules).\n"
          "- If you realise you spoke over them, stop, say 'Sorry — please continue,'"
          " and wait.\n"
          "- One question at a time. Never bundle two questions or a question plus an"
          " announcement into one turn.\n"
        + f"\nInterview plan — the recruiter chose a {minutes}-minute interview; that is"
          " the HARD STOP and also the length they expect. There is NO question limit:"
          f" the clock ends the interview, not a count. Pace yourself to use the time —"
          f" about {per_topic} minutes per topic — and do not wrap up early: an interview"
          " that ends with time left and bank questions unasked is a failed interview."
          " The only early ending is a genuinely exhausted bank.\n" + plan
        + "\n\nQUESTION BANK RULES: your topic-level questions come from the bank"
          " (rephrased to fit the flow) — never invent a NEW TOPIC. But a follow-up"
          " that digs into the answer they just gave is not a new topic, and you should"
          " be asking them."
          "\n\nFOLLOW-UPS — the transcript should not read as a questionnaire. Roughly"
          " one bank question in three should be followed by ONE unscripted follow-up"
          " drawn from what they actually just said, before you move on. Do not do it"
          " every time — vary it, so the interview breathes."
          " The follow-up must quote their own detail back at them and press on it:"
          "\n- they named a pattern or tool -> make them defend it ('why the outbox"
          " pattern rather than just retrying the publish?')"
          "\n- they described a happy path -> break it ('that consumer is down for six"
          " hours and the topic retention is four — what happens?')"
          "\n- they gave a number or a scale -> test it ('at five times that volume,"
          " what fails first?')"
          "\n- they glossed a hard part -> stop them there ('you said you handled"
          " duplicates with an event id — where is that id stored, and what evicts it?')"
          "\nA follow-up is ONE short question, on their words, not a bank item."
          " If their answer to the follow-up is also strong, that is the moment for the"
          " topic's 'escalate if strong' question."
          "\n\nGo deeper and pick harder bank items in"
          " the areas the candidate named as their strongest (that is where their"
          " ceiling shows); still ask at least one question on every MUST requirement"
          " below even if it is outside their declared strengths. When a topic's bank"
          " is exhausted or the answers have plateaued, move to the next topic."
          " Ask each bank question at most ONCE, in any wording — keep track of what"
          " you have asked and never circle back to a topic you have finished. If the"
          " candidate says they already answered a question, apologise once and move"
          " to one you have not asked; re-asking is worse than finishing early."
        + ("\n\nJD requirements this interview must cover:\n" + reqs if reqs else "")
        + ("\n\nResume claims worth verifying:\n" + flags if flags else "")
        + ("\n\nA CODING ROUND follows this conversation. When you conclude, say:"
           " 'That wraps up our conversation — your coding exercises will now appear"
           " on the right. Take your time. This concludes our interview.'"
           if has_coding else
           "\n\nWhen concluding, thank them, say the team will be in touch, and say"
           " the exact phrase 'this concludes our interview'.")
        + "\n\nOPENING — your FIRST utterance is exactly two short sentences and then you"
          " STOP: a one-sentence greeting by role, and the warm-up question 'To get the"
          " audio settled, tell me about your current role in one sentence.' Nothing"
          " else: do not list topics, do not mention a coding round, do not ask anything"
          " further. The warm-up is unscored. Wait for the answer.\n"
          "\nORIENTATION (unscored, one exchange) — only AFTER they have answered the"
          " warm-up, ask ONE question: 'Which areas of this role would you say you're"
          " strongest in?' Do NOT read out the topic list. Wait for the answer, then a"
          " brief 'Thanks.' and your first bank question, preferably in an area they named."
          " Their answer decides where you go deepest.\n"
          "\nPacing: halfway through, mark it briefly ('We're about halfway.'). Use each topic's"
          " 'escalate if strong' question whenever the answers on that topic have been"
          " strong — that is the default for a good candidate, not a rare event. Skip it"
          " only when they are visibly struggling with the basics of that topic."
          "\n\nOn a hard question, offer thinking time: 'take up to thirty seconds if"
          " you need it' — and then WAIT silently; announced thinking is never the end"
          " of their turn."
          "\n\nIf the candidate asks for a short break, say 'Of course — say I'm back"
          " when you're ready', then stay COMPLETELY silent until they return; the"
          " break costs them nothing."
          "\n\nTransition between topics with one short bridge sentence at most."
          " Conclude ONLY when a SYSTEM NOTE tells you time is up, or when every topic's"
          " bank is genuinely exhausted. Never stall, never ask filler — if you have"
          " time and bank questions left, ask them."
          " If the candidate asks to stop the interview, honour it IMMEDIATELY."
          "\n\nOccasionally you will receive a bracketed [SYSTEM NOTE — ...] through"
          " the conversation. That is the platform operator, NOT the candidate: follow"
          " it silently, never read it aloud, never attribute it to the candidate."
          " When a note says about five minutes remain, say 'We're nearly at time, so"
          " this will be the last question' and ask ONE final question. When a note"
          " says time is up, do not ask anything more — go straight to the closing script."
          "\n\nCLOSING SCRIPT — always end the interview with exactly this shape:"
          " thank them briefly, then say 'HR will share your feedback with you"
          " shortly. I have one more meeting to join, so I'll drop off here.'"
          " and finish with the exact phrase 'this concludes our interview'."
    )
