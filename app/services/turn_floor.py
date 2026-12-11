"""Who has the floor in a live voice call — the router's own view of it.

Three actors used to decide turn-taking without talking to each other: Nova
Sonic's endpointer (answers after a ~2 s pause), the platform clock (handed
the next practice question on a timer) and the browser (mutes the mic the
moment any interviewer audio plays). The result, on a real call (ABCD,
2026-12-09): a caller paused mid-sentence, the next question arrived, their
mic was muted under them, and a second question followed on its heels.

This module is the single arbiter. It is pure — no I/O, clock passed in — so
the rules are unit-tested:

  Floor      what the router can observe: is the caller's mic carrying speech
             (energy VAD on the PCM the browser sends), and until when is
             interviewer audio still playing in the browser.
  ReplyHold  the interviewer's own reply is held back until the caller has been
             quiet for `hold_sec`; if the caller speaks again it is dropped
             (Sonic was barged-in) or goes stale and is dropped at their next
             turn end. A reply the platform asked for is never dropped.
"""
from __future__ import annotations

# Speech the browser sends is 16 kHz mono s16le; what we send back is 24 kHz.
_OUT_BYTES_PER_SEC = 48000
# The browser keeps the mic gated ~350 ms after playback drains.
PLAYBACK_TAIL_SEC = 0.5

VAD_ABS_MIN = 0.010       # RMS (0..1) below this is never speech
VAD_OVER_NOISE = 3.0      # ...and speech is at least this many times the noise floor
VAD_NOISE_CAP = 0.02      # the browser already suppresses noise; a room is never louder than this


def frame_rms(pcm: bytes) -> float:
    """RMS of an s16le frame, 0..1. Every 4th sample — plenty for a level."""
    n = len(pcm) // 2
    if n < 8:
        return 0.0
    mv = memoryview(pcm[: n * 2]).cast("h")
    total = 0
    count = 0
    for i in range(0, n, 4):
        v = mv[i]
        total += v * v
        count += 1
    return (total / count) ** 0.5 / 32768.0


# A thought that stops on one of these is not finished ("…इनिशियेटिव है ताकि").
_OPEN_ENDINGS = frozenset((
    "ताकि", "कि", "और", "या", "लेकिन", "पर", "मगर", "क्योंकि", "क्यूंकि", "तो", "में", "का", "की", "के", "को",
    "से", "जो", "जैसे", "मतलब", "यानी", "यानि", "इसलिए", "जिससे", "जब", "अगर", "फिर", "एक", "वो", "ये", "यह",
    "and", "but", "because", "so", "that", "to", "the", "of", "or", "if", "when", "which", "is", "a", "with",
    "for", "like", "i", "we", "it",
))


def ends_unfinished(text: str) -> bool:
    """The last thing heard stops mid-thought — on a connective, not a full stop."""
    words = (text or "").replace("।", " ").replace(",", " ").replace(".", " ").split()
    return bool(words) and words[-1].lower() in _OPEN_ENDINGS


def _tokens(text: str) -> list[str]:
    out = []
    for w in (text or "").lower().split():
        w = w.strip(" \t\n।.,!?;:\"'“”‘’—-()[]")
        if w:
            out.append(w)
    return out


def says_line(segment: str, line: str) -> bool:
    """Is this spoken segment (part of) the scripted line? Most of its words
    are the line's words. Used to find where the platform's line begins when
    the persona was still mid-reply as it was handed over."""
    seg, want = _tokens(segment), set(_tokens(line))
    if len(seg) < 2 or not want:
        return False
    hits = sum(1 for w in seg if w in want)
    # 'ठीक है, समझ गया।' shares 'ठीक है' with half the lines in a kit: two
    # common words are not the line. Three are, or nearly all of a short one.
    return hits / len(seg) >= (0.5 if hits >= 3 else 0.75)


_ASKS = ("?", "बताओ", "बताइए", "बताइये", "बताएं", "बताएँ", "बोलो", "बोलिए", "समझाओ", "समझाइए", "सुनाओ",
         "पहला सवाल", "पहले सवाल", "अगला सवाल:", "tell me", "explain", "describe")


def asks_something(text: str) -> bool:
    """The segment puts a question or a task to the caller. A persona's own
    'ठीक है।' or 'चलिए, अब सीधे सवाल।' does not; 'बताओ, इसका मतलब क्या है?' does."""
    low = (text or "").lower()
    if "?" in low:
        return True
    # 'हाँ, बोलिए।' is a listener's nudge, not a task: an imperative needs
    # something to be about.
    return len(_tokens(low)) > 3 and any(a in low for a in _ASKS)


# Things a practice persona says on its own that the caller must never hear:
# a goodbye the platform did not call for, and 'time is up' on a question that
# had no time limit (field report, 2026-12-10: 'this concludes our interview' at minute
# ten of thirty, and 'समय पूरा' three times after one-line answers).
_ENDINGS = ("this concludes", "concludes our", "our interview", "बातचीत समाप्त", "यहीं समाप्त", "साक्षात्कार समाप्त",
            "इंटरव्यू समाप्त", "call समाप्त", "कॉल समाप्त")
_TIME_UP = ("समय पूरा", "समय समाप्त", "समय ख़त्म", "समय खत्म", "time is up", "time's up")


def sounds_like_the_end(text: str) -> bool:
    low = " ".join((text or "").lower().split())
    return any(e in low for e in _ENDINGS)


def says_time_is_up(text: str) -> bool:
    low = " ".join((text or "").lower().split())
    return any(e in low for e in _TIME_UP)


class Floor:
    """What the router can observe about who is speaking. Times are monotonic seconds."""

    def __init__(self) -> None:
        self.voice_at = float("-inf")     # last moment the caller's mic carried speech
        self.play_until = float("-inf")   # when interviewer audio already sent finishes playing
        self._noise = 0.0                 # slow-tracking noise floor of the mic
        self._mic_at: float | None = None

    # -- observations -------------------------------------------------------
    def mic(self, now: float, pcm: bytes) -> bool:
        """Feed one mic frame; True if it carried speech. The browser sends
        zeros while the interviewer is playing or the caller is muted — those
        frames say nothing about the room, so they do not move the noise floor."""
        rms = frame_rms(pcm)
        if rms <= 0.0:
            return False
        # The floor follows the quietest recent frames: it drops at once and
        # creeps up slowly (5% a second), so the gaps between words find the
        # room's level even while someone is talking. It is capped: a loud
        # first frame, or a long unbroken speech, must not become "the room".
        dt = min(1.0, max(0.0, now - self._mic_at)) if self._mic_at is not None else 0.0
        self._mic_at = now
        if self._noise <= 0.0 or rms < self._noise:
            self._noise = min(rms, VAD_NOISE_CAP)
        else:
            self._noise = min(rms, VAD_NOISE_CAP, self._noise * (1.0 + 0.05 * dt) + 1e-5 * dt)
        voiced = rms > max(VAD_ABS_MIN, self._noise * VAD_OVER_NOISE)
        if voiced:
            self.voice_at = now
        return voiced

    def sent(self, now: float, nbytes: int) -> None:
        """Interviewer audio just went to the browser, which plays it in order."""
        self.play_until = max(self.play_until, now) + nbytes / _OUT_BYTES_PER_SEC

    def cut(self, now: float) -> None:
        """Barge-in: the browser flushed its playback buffer."""
        self.play_until = min(self.play_until, now)

    # -- questions ----------------------------------------------------------
    def ai_speaking(self, now: float) -> bool:
        return now < self.play_until + PLAYBACK_TAIL_SEC

    def caller_quiet(self, now: float) -> float:
        """Seconds since the caller's mic last carried speech."""
        return now - self.voice_at

    def quiet(self, now: float) -> float:
        """Seconds since ANYONE made a sound. The mic is muted while the
        interviewer plays, so the caller's silence only counts from the moment
        they could have spoken — the end of playback."""
        return now - max(self.voice_at, self.play_until)

    def free(self, now: float, need_quiet: float) -> bool:
        """Nobody is speaking and the line has been quiet for `need_quiet`."""
        return not self.ai_speaking(now) and self.quiet(now) >= need_quiet


class ReplyHold:
    """Holds the interviewer's reply until the caller has really stopped.

    Sonic answers ~2 s into any pause, and the browser mutes the mic while that
    answer plays — so a caller who paused to think is cut off. The router
    therefore does not forward a reply that STARTS while the caller has been
    quiet for less than `hold_sec`; it keeps it. Then one of:

      * the caller stays quiet -> released at `hold_sec` (a slightly late reply);
      * the caller speaks again and Sonic reports a barge-in -> dropped;
      * the caller speaks again and Sonic transcribes it (`heard()`) -> Sonic
        is in a new turn and will answer afresh, so the old reply is stale and
        is dropped at that turn end. Mic energy alone never drops a reply: a
        cough Sonic ignored would leave both sides waiting for the other;
      * the platform has a line of its own due -> the router drops it (`drop`).

    A reply that carries a line the PLATFORM asked for (`keep`) is never
    dropped as stale. `max_sec` is a valve: a reply is not held for ever if the
    mic never goes quiet (a noisy room).
    """

    def __init__(self, floor: Floor, hold_sec: float, max_sec: float = 12.0) -> None:
        self.floor = floor
        self.hold_sec = max(0.0, hold_sec)
        self.max_sec = max_sec
        self.items: list[tuple[str, object]] = []   # ("text", str) | ("audio", bytes), in arrival order
        self.since: float | None = None             # when the current hold began
        # Set by the router while a line the PLATFORM asked for is on its way:
        # such a reply is never dropped as stale.
        self.keep = False
        self._heard = False                         # Sonic transcribed new speech during this hold

    @property
    def holding(self) -> bool:
        return self.since is not None

    def _should_start(self, now: float) -> bool:
        # Never in the middle of an utterance already playing: only a reply
        # that begins while the caller has only just stopped.
        return (self.hold_sec > 0 and not self.floor.ai_speaking(now)
                and self.floor.caller_quiet(now) < self.hold_sec)

    def offer(self, now: float, kind: str, payload: object) -> bool:
        """An output item arrived. True -> held (do not forward it now)."""
        if self.since is None and not self._should_start(now):
            return False
        if self.since is None:
            self.since = now
        self.items.append((kind, payload))
        return True

    def due(self, now: float) -> bool:
        """The held reply may go out now."""
        if self.since is None:
            return False
        quiet = self.floor.caller_quiet(now)
        if quiet >= self.hold_sec:
            return True
        # The valve: never over live speech (a second of quiet first), and
        # never for ever.
        held = now - self.since
        return (held >= self.max_sec and quiet >= 1.0) or held >= self.max_sec * 2.5

    def take(self) -> list[tuple[str, object]]:
        """Release: hand back everything held, in order, and stop holding."""
        items, self.items, self.since, self._heard = self.items, [], None, False
        return items

    def heard(self) -> None:
        """Sonic transcribed caller speech. During a hold that means a new turn."""
        if self.since is not None:
            self._heard = True

    def drop(self) -> list[tuple[str, object]]:
        """Discard the held reply. Returns what was dropped (for the log)."""
        return self.take()

    def stale(self) -> bool:
        """The caller went on and finished another turn while a reply was held:
        Sonic is answering afresh, so the held one is out of date — unless the
        platform asked for it."""
        return self.since is not None and self._heard and not self.keep
