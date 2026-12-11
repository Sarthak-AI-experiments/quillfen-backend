"""Hindi / Hinglish interviews (2026-10-23): the language reaches the planner,
the live interviewer, the default voice and the scoring rubric."""
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services.screening import planner_language_block  # noqa: E402
from app.services.screening_live import ALLOWED_VOICES, default_voice, language_brief  # noqa: E402


def test_hindi_voices_are_allowed():
    assert {"kiara", "arjun", "tiffany", "matthew"} <= ALLOWED_VOICES


def test_default_voice_follows_language_unless_chosen():
    assert default_voice({}) == "matthew"
    assert default_voice({"language": "Hindi"}) == "kiara"
    assert default_voice({"language": "hinglish"}) == "kiara"
    assert default_voice({"language": "Hindi", "voice": "arjun"}) == "arjun"
    assert default_voice({"language": "Hindi", "voice": "nope"}) == "kiara"   # unknown id never reaches Sonic


def test_live_brief_is_empty_for_english_and_specific_for_hindi():
    assert language_brief("English") == "" and language_brief(None) == ""
    h = language_brief("Hindi")
    assert "ENTIRE interview in Hindi" in h and "Devanagari" in h
    hg = language_brief("Hinglish")
    assert "Hinglish" in hg and "Never switch to full English" in hg
    assert "ENTIRE interview in French" in language_brief("French")


def test_planner_block_keeps_keys_english_and_bank_in_language():
    assert planner_language_block("English") == ""
    b = planner_language_block("Hindi")
    assert "Devanagari" in b and "Keep `key` fields" in b
    assert "English where an Indian professional" in planner_language_block("Hinglish")
