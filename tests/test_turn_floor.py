"""Turn-taking in live calls: nothing is said into a caller's pause.

Field report, 2026-12-09: a caller stopped on 'ताकि…', the next question arrived 18 s
after the previous one was handed over, their mic was muted under them, and a
second question followed on its heels. These are the rules that stop it."""
import struct

from app.services.practice import ANSWER_QUIET_SEC, UNFINISHED_QUIET_SEC, objection_due
from app.services.turn_floor import Floor, ReplyHold, ends_unfinished, frame_rms


def _pcm(level: float, n: int = 512) -> bytes:
    v = int(level * 32767)
    return struct.pack(f"<{n}h", *([v, -v] * (n // 2)))


SPEECH, HUSH, MUTED = _pcm(0.2), _pcm(0.002), bytes(1024)


def test_the_mic_level_tells_speech_from_a_quiet_room_and_from_a_muted_mic():
    assert frame_rms(MUTED) == 0.0 and frame_rms(b"") == 0.0
    assert 0.19 < frame_rms(SPEECH) < 0.21
    f = Floor()
    assert not f.mic(1.0, HUSH) and not f.mic(1.1, MUTED)
    assert f.mic(2.0, SPEECH) and f.caller_quiet(2.5) == 0.5
    assert not f.mic(3.0, HUSH) and f.caller_quiet(6.0) == 4.0


def test_a_steady_noisy_room_is_not_speech():
    f = Floor()
    fan = _pcm(0.03)
    t = 0.0
    for _ in range(200):
        t += 0.03
        f.mic(t, fan)
    last_voice = f.voice_at
    for _ in range(100):
        t += 0.03
        f.mic(t, fan)
    assert f.voice_at == last_voice          # the fan has become the floor
    assert f.mic(t + 0.03, _pcm(0.25))       # a voice over it still counts


def test_silence_counts_only_from_when_the_caller_could_speak():
    f = Floor()
    f.mic(10.0, SPEECH)
    f.sent(12.0, 48000 * 4)                  # four seconds of interviewer audio, mic muted meanwhile
    assert f.ai_speaking(15.9) and not f.free(15.9, 0)
    assert not f.ai_speaking(16.6)
    assert f.caller_quiet(16.6) > 6 and f.quiet(16.6) < 1    # they have had half a second, not six
    assert not f.free(16.6, ANSWER_QUIET_SEC) and f.free(19.6, ANSWER_QUIET_SEC)
    f.cut(13.0)                              # barge-in flushes the browser's buffer
    assert f.play_until <= 13.0


def test_a_reply_into_a_fresh_pause_is_held_then_spoken_if_the_caller_stays_quiet():
    f = Floor(); h = ReplyHold(f, 3.5)
    f.mic(100.0, SPEECH)                     # the caller stops at t=100
    assert h.offer(102.1, "text", "ठीक है।") and h.offer(102.2, "audio", b"a" * 4800)
    assert h.holding and not h.due(103.0)
    assert h.due(103.5)
    assert [k for k, _ in h.take()] == ["text", "audio"] and not h.holding


def test_a_reply_after_a_real_silence_is_not_held_and_nor_is_one_already_playing():
    f = Floor(); h = ReplyHold(f, 3.5)
    f.mic(100.0, SPEECH)
    assert not h.offer(104.0, "text", "अगला सवाल")           # 4 s of quiet already
    f.sent(104.0, 48000)
    f.mic(104.2, SPEECH)                                     # (cannot happen: the mic is muted — but even so)
    assert not h.offer(104.5, "audio", b"b" * 4800)          # mid-utterance: never chopped
    assert not ReplyHold(f, 0).offer(104.5, "text", "x")     # hold switched off


def test_the_caller_going_on_keeps_the_reply_back_and_sonic_decides_its_fate():
    f = Floor(); h = ReplyHold(f, 3.5)
    f.mic(100.0, SPEECH)
    h.offer(102.1, "text", "ठीक है, अगला सवाल")
    f.mic(102.8, SPEECH); f.mic(105.0, SPEECH)               # they were only thinking
    assert not h.due(105.6)                                  # 3.5 s after 102.1, but they are talking
    assert not h.stale()                                     # mic energy alone drops nothing
    h.heard()                                                # Sonic transcribed the rest: a new turn
    assert h.stale()
    assert h.drop() and not h.holding and not h.stale()


def test_a_line_the_platform_asked_for_is_never_dropped_as_stale():
    f = Floor(); h = ReplyHold(f, 3.5)
    f.mic(100.0, SPEECH)
    h.keep = True
    h.offer(101.0, "text", "ABCD का full form क्या है?")
    h.heard()
    assert not h.stale()
    assert h.due(103.5)


def test_a_held_reply_is_not_held_for_ever():
    f = Floor(); h = ReplyHold(f, 3.5, max_sec=12)
    f.mic(100.0, SPEECH)
    h.offer(101.0, "text", "x")
    t = 101.0
    while t < 112.9:                         # something keeps tripping the mic
        t += 0.5
        f.mic(t, SPEECH)
    assert not h.due(t)
    assert not h.due(113.2)                  # past the limit, but not over live sound
    assert h.due(114.2)                      # ...a second of quiet is enough then
    g = ReplyHold(f, 3.5, max_sec=12); g.offer(t, "text", "y")
    f.mic(t + 29.9, SPEECH)
    assert g.due(t + 30.0)                   # and the last resort


def test_a_thought_that_stops_on_a_connective_is_unfinished():
    assert ends_unfinished("यह सिर्फ लोगों की मदद करने के लिए एक इनिशियेटिव है ताकि")
    assert ends_unfinished("धर्म के कॉलम में जैन और") and ends_unfinished("we do this because")
    assert not ends_unfinished("हम लोगों को जागरूक कर सके।") and not ends_unfinished("") and not ends_unfinished("नहीं पता")


# -- the pacing rule on a line the router can hear -----------------------------

Q = dict(raised=1, last_raised_sec=100, last_raised_turns=3, remaining_sec=1500, total_scenes=10,
         gap_sec=15, gap_turns=1, min_words=8, caller_turns=4)


def test_the_next_question_waits_for_a_real_silence_after_a_complete_answer():
    # answered, but they stopped 2 s ago — Sonic thinks the turn is over; we do not
    assert not objection_due(elapsed_sec=130, words_since=12, quiet_sec=2.0, **Q)
    assert objection_due(elapsed_sec=130, words_since=12, quiet_sec=ANSWER_QUIET_SEC, **Q)
    # a quick complete answer does not wait out the scene's pace: no dead air
    assert objection_due(elapsed_sec=106, words_since=12, quiet_sec=3.6, **Q)


def test_an_answer_that_trails_off_gets_longer():
    kw = dict(elapsed_sec=130, words_since=12, unfinished=True, **Q)
    assert not objection_due(quiet_sec=4.0, **kw)
    assert objection_due(quiet_sec=UNFINISHED_QUIET_SEC, **kw)


def test_a_short_correct_answer_is_an_answer():
    """'सम्यक् जैन गणना' is three words and right; 'नहीं पता' is two and final.
    With an 8-word bar both sat through ten seconds of silence."""
    q = dict(Q, min_words=2, gap_sec=12)
    assert objection_due(elapsed_sec=104, words_since=3, quiet_sec=3.5, **q)        # 4 s after the question
    assert not objection_due(elapsed_sec=104, words_since=3, quiet_sec=2.0, **q)    # ...but never into a pause
    assert objection_due(elapsed_sec=104, words_since=2, quiet_sec=3.6, **q)


def test_a_filler_or_nothing_waits_out_the_scenes_patience():
    q = dict(Q, min_words=2, gap_sec=12)
    assert not objection_due(elapsed_sec=108, words_since=1, quiet_sec=7, **q)      # 'हम्म…' 8 s in: still thinking
    assert objection_due(elapsed_sec=112, words_since=1, quiet_sec=6, **q)
    assert not objection_due(elapsed_sec=112, words_since=1, quiet_sec=4, **q)
    assert not objection_due(elapsed_sec=111, words_since=0, quiet_sec=11, **q)     # silent caller: 12 s, no more
    assert objection_due(elapsed_sec=112, words_since=0, quiet_sec=12, **dict(q, caller_turns=3))


def test_a_scene_can_ask_for_a_longer_silence():
    r2 = dict(Q, min_words=3, gap_sec=20)
    assert not objection_due(elapsed_sec=130, words_since=12, quiet_sec=4.0, settle_sec=6, **r2)
    assert objection_due(elapsed_sec=130, words_since=12, quiet_sec=6.0, settle_sec=6, **r2)
    assert objection_due(elapsed_sec=130, words_since=12, quiet_sec=4.0, **r2)      # default 3.5


def test_a_role_play_scene_keeps_its_pace_but_never_lands_on_speech():
    rp = dict(Q, min_words=None, gap_sec=100, gap_turns=2, caller_turns=5)
    assert not objection_due(elapsed_sec=150, words_since=20, quiet_sec=10, **rp)   # pace not up
    assert not objection_due(elapsed_sec=205, words_since=40, quiet_sec=1.0, **rp)  # pace up, caller mid-speech
    assert objection_due(elapsed_sec=205, words_since=40, quiet_sec=3.5, **rp)
    assert not objection_due(elapsed_sec=205, words_since=40, quiet_sec=9, **dict(rp, caller_turns=4))
    first = dict(raised=0, last_raised_sec=None, last_raised_turns=0, remaining_sec=900, total_scenes=5, caller_turns=3)
    assert not objection_due(elapsed_sec=80, quiet_sec=1, **first) and objection_due(elapsed_sec=80, quiet_sec=4, **first)


def test_a_speech_that_ends_early_does_not_leave_minutes_of_dead_air():
    """A four-minute address finished in ninety seconds: ten seconds of nothing
    after a real speech and the next situation comes."""
    sp = dict(Q, min_words=None, gap_sec=240, gap_turns=1, caller_turns=5)
    assert not objection_due(elapsed_sec=190, words_since=150, quiet_sec=6, **sp)   # a pause inside the speech
    assert objection_due(elapsed_sec=190, words_since=150, quiet_sec=10, **sp)
    assert not objection_due(elapsed_sec=190, words_since=8, quiet_sec=30, **sp)    # barely started: their time stands


def test_the_call_that_was_complained_about_would_have_waited():
    """a-01 handed at 0 s, spoken until 8 s. At 18 s the caller had said 16
    words and paused on 'ताकि' for under two seconds. The old rule handed
    a-02 over right there."""
    old = objection_due(elapsed_sec=18, caller_turns=2, raised=1, last_raised_sec=0, last_raised_turns=1,
                        remaining_sec=1700, total_scenes=119, gap_sec=15, gap_turns=1, words_since=16, min_words=8)
    assert old
    new = dict(elapsed_sec=18, caller_turns=2, raised=1, last_raised_sec=8, last_raised_turns=1, remaining_sec=1700,
               total_scenes=119, gap_sec=15, gap_turns=1, words_since=16, min_words=8, unfinished=True)
    assert not objection_due(quiet_sec=1.8, **new)
    assert not objection_due(quiet_sec=4.0, **new)
    assert objection_due(quiet_sec=6.0, **new)


def test_finding_the_platforms_line_among_the_personas_own_words():
    from app.services.turn_floor import asks_something, says_line
    line = "अच्छा ये बताओ - ये ABCD है क्या चीज़? सरकारी है, NGO है, या कोई private संस्था? एक line में बोलो।"
    assert says_line("अच्छा ये बताओ -  ये ABCD है क्या चीज़? सरकारी है, NGO है, या कोई private संस्था?", line)
    assert says_line(" एक line में बोलो।", line)
    made_up = " पहले सवाल: ABCD यानी Every Citizen Counts और हर नागरिक की सही गिनती —  इन दोनों में से कौन-सा नाम सही है और क्यों?"
    assert not says_line(made_up, line) and asks_something(made_up)
    assert not says_line("ठीक है, समझ गया।", "ठीक है, पर पैसा तो कहीं से आता होगा ना?")
    # a lead-in plays; a question of the persona's own does not
    assert not asks_something("अच्छा सार्थक जी, दिल्ली से। चलिए, पहले सीधे सवाल करते हैं।")
    assert not asks_something("हम्म, ठीक है।")
    assert asks_something("हम्म, ठीक है। बताओ, इसका मतलब क्या है?")
    assert not asks_something("हाँ, बोलिए।") and asks_something("एक line में बोलो इसका मतलब")


def test_names_are_rewritten_only_for_the_voice():
    from app.services.practice import fixed_practice_plan, objection_note, spoken
    say = {"ABCD": "ए बी सी डी", "SAKHI": "सखी"}
    assert spoken("क्या ABCD लोगों से पैसे लेता है?", say) == "क्या ए बी सी डी लोगों से पैसे लेता है?"
    assert spoken("Sakhi और abcd.in", say) == "सखी और ए बी सी डी.in"
    assert spoken("ABCDX stays", say) == "ABCDX stays" and spoken("x", None) == "x"
    plan = {"say_as": say, "topics": [{"key": "a", "opening_question": "ABCD क्या है?"}, {"key": "b", "opening_question": "q"}]}
    bp = fixed_practice_plan(plan)
    assert bp["say_as"] == say and bp["topics"][0]["opening_question"].startswith("ABCD")   # the plan keeps the readable form
    assert "ए बी सी डी क्या है?" in objection_note({"opening_question": spoken("ABCD क्या है?", say)})


def test_lines_the_caller_must_never_hear_from_the_persona():
    from app.services.turn_floor import says_time_is_up, sounds_like_the_end
    assert sounds_like_the_end("this concludes our interview मैं अभी भी लाइन पर हूँ")
    assert sounds_like_the_end("This  concludes") and sounds_like_the_end("यह बातचीत समाप्त होती है")
    assert not sounds_like_the_end("ठीक है, समझ गया।")
    assert says_time_is_up("ठीक है, समय पूरा —  अगली थोड़ी देर में।") and not says_time_is_up("आपके पास एक मिनट का समय है")
