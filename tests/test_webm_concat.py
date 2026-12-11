"""Joining MediaRecorder chunks keeps real time (app.services.webm_concat).

Pure byte surgery, no S3. Regression for 2026-09-10: recordings were joined with
`b"".join(...)`, which left the header's Duration describing only the first 15s
chunk and every later chunk restarting its cluster timecodes near zero. Players
sized the timeline from that and raced a 45-minute interview through 15 seconds
— reported as "the recording plays at 2-3x speed".

The fixtures are synthetic WebM segments built at import time, so the test needs
ffmpeg to BUILD them but never to fix them; the code under test is pure Python.
"""
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services.webm_concat import concat, iter_clusters  # noqa: E402

SEG_SECONDS = 5
SEG_COUNT = 3

pytestmark = pytest.mark.skipif(
    not (shutil.which("ffmpeg") and shutil.which("ffprobe")),
    reason="ffmpeg/ffprobe build and measure the fixtures",
)


@pytest.fixture(scope="module")
def segments():
    """SEG_COUNT independent WebM segments — what MediaRecorder hands the client."""
    out = Path(tempfile.mkdtemp(prefix="webm-fixture-"))
    made = []
    for i in range(SEG_COUNT):
        p = out / f"seg{i}.webm"
        subprocess.run(
            ["ffmpeg", "-y", "-f", "lavfi", "-i", f"testsrc=size=160x120:rate=10",
             "-f", "lavfi", "-i", "sine=frequency=440", "-t", str(SEG_SECONDS),
             "-c:v", "libvpx", "-b:v", "150k", "-c:a", "libopus", "-f", "webm", str(p)],
            check=True, capture_output=True,
        )
        made.append(p.read_bytes())
    yield made
    shutil.rmtree(out, ignore_errors=True)


def _duration(blob: bytes) -> float:
    with tempfile.NamedTemporaryFile(suffix=".webm") as f:
        f.write(blob)
        f.flush()
        r = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "csv=p=0", f.name],
            capture_output=True, text=True,
        )
    return float(r.stdout.strip())


def _video_frames(blob: bytes) -> int:
    with tempfile.NamedTemporaryFile(suffix=".webm") as f:
        f.write(blob)
        f.flush()
        r = subprocess.run(
            ["ffprobe", "-v", "error", "-count_frames", "-select_streams", "v:0",
             "-show_entries", "stream=nb_read_frames", "-of", "csv=p=0", f.name],
            capture_output=True, text=True,
        )
    return int(r.stdout.strip())


def test_byte_join_is_what_broke_playback(segments):
    """The old behaviour, pinned so the fix cannot quietly regress to it.

    A naive join claims roughly ONE chunk's duration however many chunks went in,
    and a demuxer walking those rewinding timecodes also gives up before the end
    — so it loses frames on top of racing through the ones it keeps.
    """
    naive = b"".join(segments)
    joined = concat(segments)

    assert _duration(naive) == pytest.approx(SEG_SECONDS, abs=0.5)
    assert _duration(joined) > _duration(naive) * 2
    assert _video_frames(joined) > _video_frames(naive)


def test_join_reports_the_full_duration(segments):
    joined = concat(segments)
    assert _duration(joined) == pytest.approx(SEG_SECONDS * SEG_COUNT, abs=0.5)


def test_join_keeps_every_frame(segments):
    joined = concat(segments)
    assert _video_frames(joined) == pytest.approx(SEG_SECONDS * 10 * SEG_COUNT, rel=0.1)


def test_cluster_timecodes_never_go_backwards(segments):
    """The actual defect: chunk N+1 restarting at ~0 on top of chunk N."""
    from app.services.webm_concat import cluster_timecode

    joined = concat(segments)
    seen = [cluster_timecode(joined, s, e) for s, e in iter_clusters(joined)]
    times = [t[0] for t in seen if t]
    assert times, "no cluster timecodes found"
    assert times == sorted(times), f"timecodes rewind: {times}"


def test_single_chunk_is_left_alone(segments):
    assert concat([segments[0]]) == segments[0]


def test_no_chunks_is_empty():
    assert concat([]) == b""


def test_a_missing_middle_chunk_still_plays(segments):
    """Uploads do fail (candidate closes the tab); the gap must close up."""
    joined = concat([segments[0], segments[2]])
    assert _duration(joined) == pytest.approx(SEG_SECONDS * 2, abs=0.5)


def test_garbage_never_raises(segments):
    """A corrupt chunk degrades to the old byte-join instead of losing the file."""
    assert concat([segments[0], b"\x00" * 400])
    assert concat([segments[0], segments[1][:2000]])
