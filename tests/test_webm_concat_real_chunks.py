"""Joining MediaRecorder chunks that start MID-CLUSTER keeps the whole recording.

Regression for 2026-09-10, which truncated 12 of 18 screenings to their first
15 seconds. `concat()` copied only top-level Cluster elements, but Chrome cuts
timeslice chunks on byte boundaries, NOT cluster boundaries — chunks 1..N begin
mid-cluster, the EBML walk desyncs on them, and the whole chunk was dropped.
Only the header chunk survived. Whether a session happened to survive depended
on where the recorder cut, hence "some candidates".

The fixture is ONE continuous synthetic WebM sliced at an arbitrary byte inside
a cluster — exactly the shape Chrome hands us — built by ffmpeg at test time.
It is deliberately not a real recording: the first version of this test used
trimmed bytes from an affected candidate's interview, and a candidate's face
and voice do not belong in a source repo, however short the clip. Synthetic
segments from tests/test_webm_concat.py cannot stand in either: each of those
is independently headered, which is why that file passed while prod broke.
A checked-in `tests/fixtures/webm/chunk-*.webm` set, if one is ever present,
takes precedence — but nothing here requires it.
"""
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services.webm_concat import ID_CLUSTER, ID_EBML, concat, iter_clusters  # noqa: E402

FIXTURES = Path(__file__).parent / "fixtures" / "webm"
CHECKED_IN = sorted(FIXTURES.glob("chunk-*.webm"))
HAVE_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))

pytestmark = pytest.mark.skipif(
    not CHECKED_IN and not HAVE_FFMPEG,
    reason="needs ffmpeg to build the mid-cluster fixture (or a checked-in one)",
)


def _build_mid_cluster_chunks() -> list[bytes]:
    """One ~12s recording, cut inside its third cluster.

    chunk 0 = header + two whole clusters + the FRONT of cluster 3
    chunk 1 = the BACK of cluster 3 + everything after
    That second chunk opens on frame bytes, not an element id — the property
    the regression tripped on.
    """
    out = Path(tempfile.mkdtemp(prefix="webm-midcluster-"))
    whole = out / "whole.webm"
    subprocess.run(
        ["ffmpeg", "-y", "-f", "lavfi", "-i", "testsrc=size=160x120:rate=10",
         "-f", "lavfi", "-i", "sine=frequency=440", "-t", "12",
         "-c:v", "libvpx", "-b:v", "150k", "-c:a", "libopus",
         # Small clusters so a 12s clip yields several to cut between.
         "-cluster_time_limit", "2000", "-f", "webm", str(whole)],
        check=True, capture_output=True,
    )
    data = whole.read_bytes()
    shutil.rmtree(out, ignore_errors=True)
    clusters = list(iter_clusters(data))
    assert len(clusters) >= 4, f"fixture needs >= 4 clusters, got {len(clusters)}"
    c_start, c_end = clusters[2]
    split = c_start + (c_end - c_start) // 2
    return [data[:split], data[split:]]


@pytest.fixture(scope="module")
def parts():
    if CHECKED_IN:
        return [p.read_bytes() for p in CHECKED_IN]
    return _build_mid_cluster_chunks()


def _probe(blob: bytes, *entries: str) -> str:
    with tempfile.NamedTemporaryFile(suffix=".webm") as f:
        f.write(blob)
        f.flush()
        r = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", ",".join(entries),
             "-of", "csv=p=0", f.name],
            capture_output=True, text=True,
        )
    return r.stdout.strip()


def _frames(blob: bytes) -> int:
    with tempfile.NamedTemporaryFile(suffix=".webm") as f:
        f.write(blob)
        f.flush()
        r = subprocess.run(
            ["ffprobe", "-v", "error", "-count_frames", "-select_streams", "v:0",
             "-show_entries", "stream=nb_read_frames", "-of", "csv=p=0", f.name],
            capture_output=True, text=True,
        )
    return int(r.stdout.strip() or 0)


def test_fixture_has_the_shape_that_broke(parts):
    """Guard the fixture itself: chunk 0 headered, chunk 1 opening mid-cluster."""
    assert len(parts) >= 2, "need a header chunk and a continuation chunk"
    assert parts[0].startswith(ID_EBML)
    assert list(iter_clusters(parts[0])), "chunk 0 should expose clusters"
    assert not parts[1].startswith(ID_EBML) and not parts[1].startswith(ID_CLUSTER), (
        "chunk 1 must start mid-cluster — otherwise this fixture no longer "
        "reproduces the truncation"
    )


def test_join_keeps_every_byte(parts):
    """The bug in one line: 4 MB in, 1 MB out."""
    joined = concat(parts)
    total = sum(len(p) for p in parts)
    # Metadata rewrites add a few bytes; nothing may be lost.
    assert len(joined) >= total, f"lost {total - len(joined)} bytes"
    assert len(joined) < total * 1.01


def test_join_is_bigger_than_the_header_chunk_alone(parts):
    """What shipped: video_full came back the size of chunk 0 and nothing more."""
    continuation = sum(len(p) for p in parts[1:])
    assert len(concat(parts)) >= len(parts[0]) + continuation


@pytest.mark.skipif(not HAVE_FFMPEG, reason="ffprobe measures playback")
def test_joined_file_reports_a_duration(parts):
    duration = _probe(concat(parts), "format=duration")
    assert duration not in ("", "N/A"), "joined file reports no duration"
    assert float(duration) > 0


@pytest.mark.skipif(not HAVE_FFMPEG, reason="ffprobe counts frames")
def test_joined_file_decodes_more_frames_than_chunk_zero(parts):
    """The symptom reviewers saw: playback stops when chunk 0 runs out."""
    assert _frames(concat(parts)) > _frames(parts[0])
