"""Pitch Practice (app.services.practice) — pure parts. The mode must never
change a screening: the seams are one-line guards on blueprint.mode."""
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services.practice import READINESS_TO_REC, build_live_prompt, is_practice  # noqa: E402
from app.services.screening_live import build_system_prompt  # noqa: E402


def _sess(**over):
    bp = {
        "mode": "practice", "language": "Hindi", "scenario": "a volunteer calls a mandir trustee",
        "persona": {"name": "Mehta ji", "role": "trustee of a Jain mandir", "temperament": "busy, polite", "gender": "male", "opening_line": "जय जिनेन्द्र, कौन बोल रहा है?"},
        "pitch_points": [{"key": "not-govt", "text": "ABCD is independent, not government", "importance": "must"}],
        "asks": [{"key": "pravachan", "text": "a line from Maharaj Saheb after pravachan"}],
        "topics": [
            {"key": "already-jain", "label": "We already write Jain", "why": "explain the habit problem",
             "opening_question": "हम तो पहले से ही जैन लिखते हैं।", "harder_followup": "फिर भी, इसमें नया क्या है?", "question_bank": ["इसकी ज़रूरत क्यों है?"], "covers": ["not-govt"]},
            {"key": "money", "label": "Is money involved", "why": "no money, ever",
             "opening_question": "पैसे का क्या मामला है?", "harder_followup": "", "question_bank": [], "covers": []},
        ],
    }
    bp.update(over)
    return SimpleNamespace(blueprint=bp, max_duration_min=15, max_questions=5, jd_snapshot={"title": "x"}, resume_text="")


def test_is_practice_reads_the_mode_flag():
    assert is_practice({"mode": "practice"}) and is_practice(_sess())
    assert not is_practice({}) and not is_practice(None) and not is_practice(SimpleNamespace(blueprint={"topics": []}))


def test_readiness_maps_onto_the_stored_recommendation_enum():
    assert READINESS_TO_REC == {"ready": "proceed", "practise_more": "hold", "not_yet": "reject"}


def test_live_prompt_plays_the_persona_not_an_interviewer():
    p = build_live_prompt(_sess())
    assert p.startswith("You are Mehta ji, trustee of a Jain mandir")
    assert "You are not an interviewer" in p and "never ask interview questions" in p.lower() or "You never ask interview questions" in p
    assert "जय जिनेन्द्र, कौन बोल रहा है?" in p            # answers the phone with the persona's line
    assert "[already-jain]" not in p and "पैसे का क्या मामला है?" not in p   # the persona is told nothing in advance
    assert "this concludes our interview" in p             # the router's end marker still works
    assert "ENTIRE interview in Hindi" in p                # language brief reused
    assert "Never evaluate, praise, grade or coach" in p
    assert "THE CALLER LEADS" in p and "NEVER produce bracketed text" in p


def test_practice_voice_follows_the_persona():
    from app.services.screening_live import default_voice
    assert default_voice(_sess().blueprint) == "arjun"                       # male, Hindi
    f = _sess().blueprint; f["persona"]["gender"] = "female"
    assert default_voice(f) == "kiara"
    e = _sess().blueprint; e["language"] = "English"
    assert default_voice(e) == "matthew"
    assert default_voice(dict(_sess().blueprint, voice="tiffany")) == "tiffany"   # explicit pick wins


def test_seam_routes_practice_sessions_only():
    assert build_system_prompt(_sess()).startswith("You are Mehta ji")
    # a screening session (no mode) never enters the practice prompt
    s = _sess(); s.blueprint.pop("mode")
    s.blueprint["topics"] = [{"key": "k", "label": "L", "opening_question": "Q?", "question_bank": []}]
    assert not build_system_prompt(s).startswith("You are Mehta ji")


def test_objection_pacing_lets_the_pitch_happen_first():
    from app.services.practice import objection_due, objection_note
    due = lambda **k: objection_due(**{"raised": 0, "last_raised_sec": None, "last_raised_turns": 0, "remaining_sec": 600, "total_scenes": 5, **k})
    assert not due(elapsed_sec=30, caller_turns=5)          # too early
    assert not due(elapsed_sec=120, caller_turns=2)         # caller hasn't said enough
    assert due(elapsed_sec=80, caller_turns=3)              # first one
    # second: needs the gap in time AND turns
    nxt = lambda **k: objection_due(**{"raised": 1, "last_raised_sec": 80, "last_raised_turns": 3, "remaining_sec": 600, "total_scenes": 5, **k})
    assert not nxt(elapsed_sec=120, caller_turns=6)
    assert not nxt(elapsed_sec=200, caller_turns=4)
    assert nxt(elapsed_sec=200, caller_turns=5)
    # never in the closing stretch, never past the last scene
    assert not nxt(elapsed_sec=200, caller_turns=5, remaining_sec=60)
    assert not objection_due(elapsed_sec=500, caller_turns=20, raised=5, last_raised_sec=400, last_raised_turns=15, remaining_sec=400, total_scenes=5)
    note = objection_note({"opening_question": "पैसे का क्या मामला है?"})
    assert note.startswith("[SYSTEM NOTE") and "पैसे का क्या मामला है?" in note


def test_persona_waits_for_the_platform():
    p = build_live_prompt(_sess())
    assert "You know NOTHING about what the caller is going to say" in p and "never invent a note" in p
    from app.services.practice import pushback_note
    assert "फिर भी, इसमें नया क्या है?" in pushback_note(_sess().blueprint["topics"][0])


def test_caller_farewell_detection():
    from app.services.practice import caller_said_goodbye
    assert caller_said_goodbye("ठीक है, धन्यवाद, फिर बात करते हैं")
    assert caller_said_goodbye("Thank you sir, bye")
    assert not caller_said_goodbye("जय जिनेन्द्र, मैं सार्थक बोल रहा हूँ")   # a greeting is not a goodbye


def test_sequential_pool_reaches_its_last_stage_in_a_short_call():
    from app.services.practice import next_scene, objection_due
    scenes = ([{"key": f"q{i}", "stage": "L1", "pace_sec": 55} for i in range(21)]
              + [{"key": f"o{i}", "stage": "L2", "pace_sec": 100} for i in range(40)]
              + [{"key": f"s{i}", "stage": "L3", "pace_sec": 170} for i in range(9)])
    stages = [{"key": "L1", "share": 25}, {"key": "L2", "share": 40}, {"key": "L3", "share": 35}]

    def run(minutes):
        total = minutes * 60
        raised, order, last_sec, last_turns, turns, last = set(), [], None, 0, 0, None
        for t in range(0, total, 10):
            if t % 20 == 0:
                turns += 1
            if objection_due(elapsed_sec=t, caller_turns=turns, raised=len(raised), last_raised_sec=last_sec,
                             last_raised_turns=last_turns, remaining_sec=total - t, total_scenes=len(scenes),
                             gap_sec=(last or {}).get("pace_sec"), first_after_sec=30):
                sc = next_scene(scenes, raised, elapsed_sec=t, window_start_sec=30,
                                window_end_sec=total - 150, stages=stages)
                raised.add(sc["key"]); order.append(sc["key"]); last = sc
                last_sec, last_turns = t, turns
        return order

    short = run(30)
    assert any(k.startswith("s") for k in short), short                 # level 3 is reached
    assert short[0] == "q0" and short.index("o0") < short.index("s0")   # in level order
    qs = [k for k in short if k.startswith("q")]
    assert qs == [f"q{i}" for i in range(len(qs))]                      # and in the order written
    assert len(run(120)) == 70                                          # a long call still takes all


def test_thanks_is_not_goodbye_but_hanging_up_is():
    from app.services.practice import caller_said_goodbye
    assert not caller_said_goodbye("... हर नागरिक की सही गिनती हो। धन्यवाद।")
    assert not caller_said_goodbye("thank you")
    assert not caller_said_goodbye("जय जिनेन्द्र, नमस्कार")
    assert caller_said_goodbye("ठीक है, फिर बात करते हैं, bye")
    assert caller_said_goodbye("अच्छा, अब रखता हूँ")


def test_a_question_paper_round_needs_one_turn_between_scenes():
    from app.services.practice import objection_due
    common = dict(elapsed_sec=200, raised=1, last_raised_sec=100, remaining_sec=1500, total_scenes=10,
                  gap_sec=55, first_after_sec=15)
    assert not objection_due(caller_turns=4, last_raised_turns=3, **common)            # default: two turns
    assert objection_due(caller_turns=4, last_raised_turns=3, gap_turns=1, **common)   # kit round: one
    assert objection_due(elapsed_sec=20, caller_turns=1, raised=0, last_raised_sec=None, last_raised_turns=0,
                         remaining_sec=1780, total_scenes=10, first_after_sec=15, first_after_turns=1)


def test_a_fail_severity_never_say_overrides_the_score():
    from app.services.practice import practice_verdict
    v = practice_verdict([{"key": "a-01", "severity": "fail", "quote": "private संस्था"}], "ready", 7.5)
    assert v["status"] == "not_ready" and v["readiness"] == "not_yet" and v["score"] <= 3.9
    v = practice_verdict([{"severity": "major"}, {"severity": "major"}], "ready", 8.0)
    assert v["status"] == "retry" and v["readiness"] == "practise_more" and v["score"] <= 5.9
    v = practice_verdict([{"severity": "minor"}], "ready", 8.0)
    assert v["status"] == "pass_with_notes" and v["readiness"] == "ready" and v["score"] == 8.0
    assert practice_verdict([], "practise_more", 6.0)["status"] == "pass"


def test_category_scores_average_only_the_scenes_reached():
    from app.services.practice import category_scores
    scenes = [{"key": "a-01", "group": "A"}, {"key": "a-02", "group": "A"}, {"key": "b-01", "group": "B"}]
    objections = [{"key": "a-01", "raised": True, "score": 8}, {"key": "a-02", "raised": True, "score": 4},
                  {"key": "b-01", "raised": False, "score": 0}]
    out = category_scores(scenes, objections, [{"key": "a-02", "severity": "major"}])
    assert out == [{"group": "A", "raised": 2, "avg_score": 6.0, "red_flags": 1}]


def test_thanks_or_bye_mid_round_reads_as_wrapping_up():
    from app.services.practice import caller_wrapping_up, caller_said_goodbye
    assert caller_wrapping_up("ठीक है, thank you")
    assert caller_wrapping_up("बस इतना ही, धन्यवाद")
    assert caller_wrapping_up("ok bye")
    assert not caller_wrapping_up("गिनती सही होनी चाहिए")
    assert not caller_said_goodbye("thank you")      # thanks alone never ends a spent pool either


def test_a_combined_call_reports_each_round_with_its_own_score_and_cap():
    from app.services.practice import stages_reached, round_feedback
    bp = {"stages": [{"key": "R1", "share": 35, "label": "Round 1 · तथ्य"}, {"key": "R2", "share": 40, "label": "Round 2 · आपत्ति"},
                     {"key": "R3", "share": 25, "label": "Round 3"}]}
    scenes = [{"key": "a-01", "stage": "R1"}, {"key": "b-01", "stage": "R1"}, {"key": "f1-01", "stage": "R2"}]   # R3 never reached
    st = stages_reached(bp, scenes)
    assert [x["key"] for x in st] == ["R1", "R2"] and st[0]["label"] == "Round 1 · तथ्य"
    fb = [{"stage": "R1", "score": 8, "summary": "good", "top_fixes": ["x"]}, {"stage": "R2", "score": 7, "summary": "ok", "top_fixes": []}]
    objections = [{"key": "a-01", "raised": True, "score": 9}, {"key": "b-01", "raised": True, "score": 5}, {"key": "f1-01", "raised": True, "score": 7}]
    flags = [{"key": "a-01", "severity": "fail"}]
    out = round_feedback(st, fb, objections, flags)
    assert out[0]["scene_avg"] == 7.0 and out[0]["score"] == 3.9 and out[0]["verdict"] == "not_ready"   # fail in R1 caps R1 only
    assert out[1]["score"] == 7 and out[1]["verdict"] == "pass" and out[1]["summary"] == "ok"


def test_a_question_round_follows_the_answer_not_the_clock():
    from app.services.practice import objection_due
    common = dict(raised=1, last_raised_sec=100, last_raised_turns=3, remaining_sec=1500, total_scenes=10,
                  gap_sec=15, gap_turns=1, min_words=8)
    # answered (12 words) and 16s passed -> next question now
    assert objection_due(elapsed_sec=116, caller_turns=4, words_since=12, **common)
    # only "हाँ" so far -> wait, even though the gap passed
    assert not objection_due(elapsed_sec=116, caller_turns=4, words_since=1, **common)
    # ...but not forever: a silent caller is moved on 15 s after the gap
    assert objection_due(elapsed_sec=131, caller_turns=4, words_since=1, **common)
    # without min_words the old timer rule stands
    assert objection_due(elapsed_sec=116, caller_turns=4, words_since=0, **dict(common, min_words=None))


def test_a_staged_plan_reports_unreached_rounds_too():
    from app.services.practice import stages_planned, round_feedback
    bp = {"stages": [{"key": "R1", "label": "Round 1"}, {"key": "R2", "label": "Round 2"}, {"key": "R3", "label": "Round 3"}]}
    planned = stages_planned(bp)
    planned[0]["scene_keys"] = ["a-01"]
    out = round_feedback(planned, [{"stage": "R1", "score": 6, "summary": "ok", "top_fixes": []}],
                         [{"key": "a-01", "raised": True, "score": 6}], [])
    assert [r["verdict"] for r in out] == ["pass", "not_reached", "not_reached"]
    assert out[1]["scenes_raised"] == 0 and out[1]["score"] is None


def test_a_30_minute_combined_call_moves_through_all_three_rounds():
    """The ABCD combined plan's shape: answer-following pacing, three stages at
    30/40/30. Whatever the caller's speed, Round 2 starts by ~8.5 min, Round 3
    by ~19.5 min, and the stage order is never broken."""
    from app.services.practice import (FIRST_OBJECTION_AFTER_SEC, NO_OBJECTIONS_IN_LAST_SEC, fixed_practice_plan,
                                       next_scene, objection_due)
    plan = {
        "kind": "practice", "order": "sequential", "first_after_sec": 15, "first_after_turns": 1, "gap_turns": 1, "pace_sec": 30,
        "stages": [{"key": "R1", "share": 30}, {"key": "R2", "share": 40}, {"key": "R3", "share": 30}],
        "topics": ([{"key": f"q{i}", "opening_question": "q", "stage": "R1", "pace_sec": 15, "min_words": 8} for i in range(64)]
                   + [{"key": f"o{i}", "opening_question": "o", "stage": "R2", "pace_sec": 30, "min_words": 20} for i in range(43)]
                   + [{"key": f"s{i}", "opening_question": "s", "stage": "R3", "pace_sec": 180} for i in range(12)]),
    }
    total = 30 * 60
    for answer_delay in (12, 25, 45, 90):
        bp = fixed_practice_plan(plan); sc = bp["topics"]
        raised, order, last_sec, last_turns, turns, last, words, last_q = set(), [], None, 0, 1, None, 0, None
        for t in range(0, total):
            if last_q is not None and t - last_q == answer_delay:
                turns += 1; words += 10
            if objection_due(elapsed_sec=t, caller_turns=turns, raised=len(raised), last_raised_sec=last_sec, last_raised_turns=last_turns,
                             remaining_sec=total - t, total_scenes=len(sc), gap_sec=(last or {}).get("pace_sec") or bp.get("pace_sec"),
                             first_after_sec=bp.get("first_after_sec"), gap_turns=bp.get("gap_turns"), first_after_turns=bp.get("first_after_turns"),
                             words_since=words, min_words=(last or {}).get("min_words") or bp.get("min_answer_words")):
                s = next_scene(sc, raised, elapsed_sec=t, window_start_sec=bp.get("first_after_sec") or FIRST_OBJECTION_AFTER_SEC,
                               window_end_sec=total - NO_OBJECTIONS_IN_LAST_SEC, stages=bp.get("stages"))
                raised.add(s["key"]); order.append((t, s["stage"])); last = s; last_sec = t; last_turns = turns; words = 0; last_q = t
        stages = [st for _, st in order]
        assert stages == sorted(stages), f"stage order broken for {answer_delay}s answers: {stages}"
        first = {st: t for t, st in reversed(order)}
        assert {"R1", "R2", "R3"} <= set(first), f"a round never came for {answer_delay}s answers: {first}"
        # R1 ends at 15 + 0.30 * 1635 s = 8:25, R2 at 19:20; the next scene then waits out the last gap and the answer
        assert first["R2"] <= 9 * 60 + answer_delay and first["R3"] <= 20.5 * 60 + answer_delay, (answer_delay, first)
