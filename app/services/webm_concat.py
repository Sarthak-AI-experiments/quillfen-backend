"""Join the browser's MediaRecorder chunks into ONE correctly-timed WebM.

Why this exists
---------------
`MediaRecorder.start(15000)` hands us a chunk every 15s. Only chunk 0 carries
the EBML/Segment header; the rest are continuation bytes. Raw byte concatenation
therefore *opens* fine — but it lies about time in two ways:

  1. The Segment header's Duration describes only the first chunk (~15s).
  2. Every later chunk restarts its Cluster Timecodes near zero instead of
     continuing forward.

A player sizes its timeline from (1) and then receives the whole interview's
frames to fit inside it, so a 45-minute screening races past in 15 seconds —
the "recording plays at 2-3x" report. Seeking is wrong for the same reason.

The fix is to rewrite each Cluster's Timecode so it continues from where the
previous chunk ended, and to write a truthful Duration. That is what this module
does, in pure Python: the prod host has no ffmpeg, and adding one mid-incident
means a new system dependency and an install hook that can fail a deploy.

Everything here is metadata surgery — frame payloads are copied untouched, so
there is no re-encode and no quality loss.
"""

from __future__ import annotations

import logging
import struct
from typing import Iterator, Optional

log = logging.getLogger(__name__)

# EBML element ids we care about (as raw big-endian bytes, ids include their
# own length marker bits).
ID_EBML = b"\x1a\x45\xdf\xa3"
ID_SEGMENT = b"\x18\x53\x80\x67"
ID_INFO = b"\x15\x49\xa9\x66"
ID_DURATION = b"\x44\x89"
ID_CLUSTER = b"\x1f\x43\xb6\x75"
ID_TIMECODE = b"\xe7"
ID_SEEKHEAD = b"\x11\x4d\x9b\x74"

UNKNOWN_SIZE = object()  # sentinel: live-streamed elements use an unknown size


def _read_vint(buf: bytes, pos: int, *, keep_marker: bool) -> tuple[int | object, int]:
    """Read one EBML variable-length integer.

    Element *ids* keep their length-marker bit (they are identified by the whole
    pattern); element *sizes* strip it to yield the true value. Returns the value
    (or UNKNOWN_SIZE) and the position just past it.
    """
    if pos >= len(buf):
        raise ValueError("truncated vint")
    first = buf[pos]
    if first == 0:
        raise ValueError("invalid vint length")
    length = 8 - first.bit_length() + 1
    if pos + length > len(buf):
        raise ValueError("truncated vint")
    raw = buf[pos:pos + length]
    if keep_marker:
        return int.from_bytes(raw, "big"), pos + length
    value = first & ((1 << (8 - length)) - 1)
    for b in raw[1:]:
        value = (value << 8) | b
    # All-ones size means "unknown / streaming" — walk children instead.
    if value == (1 << (7 * length)) - 1:
        return UNKNOWN_SIZE, pos + length
    return value, pos + length


def _read_id(buf: bytes, pos: int) -> tuple[bytes, int]:
    if pos >= len(buf):
        raise ValueError("truncated id")
    length = 8 - buf[pos].bit_length() + 1
    if pos + length > len(buf):
        raise ValueError("truncated id")
    return buf[pos:pos + length], pos + length


def _encode_vint(value: int, width: int) -> bytes:
    """Encode `value` as an EBML size vint of exactly `width` bytes."""
    marker = 1 << (7 * width)
    if value >= marker - 1:
        raise ValueError(f"{value} does not fit in {width}-byte vint")
    return (marker | value).to_bytes(width, "big")


def _uint_bytes(value: int) -> bytes:
    return value.to_bytes(max(1, (value.bit_length() + 7) // 8), "big")


def iter_clusters(buf: bytes) -> Iterator[tuple[int, int]]:
    """Yield (start, end) byte offsets of every top-level Cluster.

    Walks the tree properly rather than scanning for the id pattern — those four
    bytes occur inside frame payloads too, and a naive search corrupts the file.
    """
    pos = 0
    end_of_segment = len(buf)
    while pos < len(buf):
        try:
            eid, after_id = _read_id(buf, pos)
            size, after_size = _read_vint(buf, after_id, keep_marker=False)
        except ValueError:
            return
        if eid == ID_SEGMENT:
            # Descend: Segment is a container, and with MediaRecorder its size
            # is usually unknown (live).
            pos = after_size
            if size is not UNKNOWN_SIZE:
                end_of_segment = min(len(buf), after_size + size)
            continue
        if size is UNKNOWN_SIZE:
            if eid == ID_CLUSTER:
                # Unknown-size cluster runs until the next cluster starts.
                nxt = _next_cluster_start(buf, after_size)
                yield pos, nxt
                pos = nxt
                continue
            pos = after_size
            continue
        stop = after_size + size
        if eid == ID_CLUSTER:
            yield pos, min(stop, len(buf))
        pos = stop
        if pos >= end_of_segment:
            return


def _next_cluster_start(buf: bytes, pos: int) -> int:
    """Scan children of an unknown-size cluster until the next top-level one."""
    while pos < len(buf):
        try:
            eid, after_id = _read_id(buf, pos)
            size, after_size = _read_vint(buf, after_id, keep_marker=False)
        except ValueError:
            return len(buf)
        if eid == ID_CLUSTER:
            return pos
        if size is UNKNOWN_SIZE:
            return len(buf)
        pos = after_size + size
    return len(buf)


def cluster_timecode(buf: bytes, start: int, end: int) -> Optional[tuple[int, int, int]]:
    """Return (timecode, value_offset, value_len) for a cluster's Timecode child."""
    try:
        _, after_id = _read_id(buf, start)
        _, pos = _read_vint(buf, after_id, keep_marker=False)
    except ValueError:
        return None
    while pos < end:
        try:
            eid, after_id = _read_id(buf, pos)
            size, after_size = _read_vint(buf, after_id, keep_marker=False)
        except ValueError:
            return None
        if size is UNKNOWN_SIZE:
            return None
        if eid == ID_TIMECODE:
            raw = buf[after_size:after_size + size]
            return int.from_bytes(raw, "big"), after_size, size
        # Timecode is required to be the cluster's first child; anything past
        # the first SimpleBlock means there is none to find.
        pos = after_size + size
    return None


def _find_duration(buf: bytes) -> Optional[tuple[int, int]]:
    """Locate the Segment>Info>Duration payload as (offset, length)."""
    pos = 0
    while pos < len(buf):
        try:
            eid, after_id = _read_id(buf, pos)
            size, after_size = _read_vint(buf, after_id, keep_marker=False)
        except ValueError:
            return None
        if eid in (ID_SEGMENT, ID_INFO):
            pos = after_size          # descend into containers
            continue
        if size is UNKNOWN_SIZE:
            return None
        if eid == ID_DURATION:
            return after_size, size
        if eid == ID_CLUSTER:
            return None               # Info always precedes the clusters
        pos = after_size + size
    return None


ID_SIMPLE_BLOCK = b"\xa3"
ID_BLOCK_GROUP = b"\xa0"
ID_BLOCK = b"\xa1"


def _cluster_span(buf: bytes, start: int, end: int) -> int:
    """Ticks from a cluster's start to its last block.

    Each (Simple)Block carries a signed 16-bit timecode relative to its cluster.
    The largest of those is how far the cluster reaches past its own Timecode.
    """
    span = 0
    try:
        _, after_id = _read_id(buf, start)
        _, pos = _read_vint(buf, after_id, keep_marker=False)
    except ValueError:
        return 0
    while pos < end:
        try:
            eid, after_id = _read_id(buf, pos)
            size, after_size = _read_vint(buf, after_id, keep_marker=False)
        except ValueError:
            break
        if size is UNKNOWN_SIZE:
            break
        if eid == ID_BLOCK_GROUP:
            pos = after_size            # descend; Block sits inside
            continue
        if eid in (ID_SIMPLE_BLOCK, ID_BLOCK):
            try:
                # payload: track number (vint), then int16 relative timecode
                _, after_track = _read_vint(buf, after_size, keep_marker=False)
                rel = struct.unpack(">h", buf[after_track:after_track + 2])[0]
                span = max(span, rel)
            except Exception:
                pass
        pos = after_size + size
    return span


ID_VOID = b"\xec"


def _void_element(head: bytearray, target: bytes) -> None:
    """Turn `target` into a Void element of identical total size, in place.

    Void is EBML's official "ignore these bytes" filler, so a stale index can be
    retired without moving anything after it. Only the id byte changes; the size
    vint and payload stay exactly as long as they were.
    """
    pos = 0
    while pos < len(head):
        try:
            eid, after_id = _read_id(bytes(head), pos)
            size, after_size = _read_vint(bytes(head), after_id, keep_marker=False)
        except ValueError:
            return
        if eid in (ID_SEGMENT,):
            pos = after_size            # descend into the Segment
            continue
        if size is UNKNOWN_SIZE:
            return
        if eid == target:
            # Void's id is one byte; absorb the id's extra bytes into the
            # payload by widening the run of bytes we blank out.
            extra = len(eid) - 1
            head[pos:pos + 1] = ID_VOID
            if extra:
                # Re-declare the size to swallow the bytes the shorter id freed.
                width = after_size - after_id
                try:
                    head[pos + 1:pos + 1 + width] = _encode_vint(size + extra, width)
                except ValueError:
                    head[pos:pos + 1] = eid[:1]   # cannot fit — leave as-is
            return
        pos = after_size + size
    """Rewrite the Segment's size vint as "unknown", in place and same width.

    An unknown size is all value-bits set to 1, which tells a demuxer the element
    runs until end of file. Keeping the original width means every offset after
    it — Info, Tracks, the SeekHead's positions — stays valid.
    """
    pos = 0
    while pos < len(head):
        try:
            eid, after_id = _read_id(bytes(head), pos)
            size, after_size = _read_vint(bytes(head), after_id, keep_marker=False)
        except ValueError:
            return
        if eid == ID_SEGMENT:
            if size is UNKNOWN_SIZE:
                return
            width = after_size - after_id
            head[after_id:after_size] = ((1 << (7 * width)) - 1 | (1 << (7 * width))).to_bytes(width, "big")
            return
        if size is UNKNOWN_SIZE:
            return
        pos = after_size + size


def _mark_segment_unknown_size(head: bytearray) -> None:
    """Rewrite the Segment's size vint as "unknown", in place and same width.

    An unknown size is all value-bits set to 1, which tells a demuxer the element
    runs until end of file. Keeping the original width means every offset after
    it stays exactly where it was.
    """
    pos = 0
    while pos < len(head):
        try:
            eid, after_id = _read_id(bytes(head), pos)
            size, after_size = _read_vint(bytes(head), after_id, keep_marker=False)
        except ValueError:
            return
        if eid == ID_SEGMENT:
            if size is UNKNOWN_SIZE:
                return
            width = after_size - after_id
            marker = 1 << (7 * width)
            head[after_id:after_size] = (marker | (marker - 1)).to_bytes(width, "big")
            return
        if size is UNKNOWN_SIZE:
            return
        pos = after_size + size


def _grow_cluster_size(block: bytearray, grew: int) -> bytearray:
    """Add `grew` bytes to a cluster's declared size, keeping the vint's width.

    An unknown-size cluster (MediaRecorder's live output) declares no length, so
    there is nothing to correct — it ends where the next cluster begins.
    """
    _, after_id = _read_id(bytes(block), 0)
    size, after_size = _read_vint(bytes(block), after_id, keep_marker=False)
    if size is UNKNOWN_SIZE:
        return block
    width = after_size - after_id
    block[after_id:after_size] = _encode_vint(size + grew, width)
    return block


def _media_end(blob: bytes) -> int:
    """Ticks to the last block in the joined file — its true playing length.

    Walks the final cluster only: its Timecode plus the largest block offset
    inside it. Earlier clusters cannot end later than the last one does.
    """
    clusters = list(iter_clusters(blob))
    if not clusters:
        return 0
    start, stop = clusters[-1]
    found = cluster_timecode(blob, start, stop)
    if not found:
        return 0
    return found[0] + _cluster_span(blob, start, stop)


def _insert_duration(blob: bytes, ticks: float) -> bytes:
    """Add a Duration to Segment>Info, growing Info to match.

    Chrome writes no Duration while recording live (the length is not known
    yet). Inserting one is only safe because the Segment itself is unknown-size,
    so nothing downstream declares a byte count that our extra bytes would break.
    Returns the blob unchanged if the header is not shaped as expected.
    """
    pos = 0
    while pos < len(blob):
        try:
            eid, after_id = _read_id(blob, pos)
            size, after_size = _read_vint(blob, after_id, keep_marker=False)
        except ValueError:
            return blob
        if eid == ID_SEGMENT:
            if size is not UNKNOWN_SIZE:
                return blob        # a declared size would no longer be true
            pos = after_size
            continue
        if size is UNKNOWN_SIZE:
            return blob
        if eid == ID_INFO:
            # Duration is a float; 8 bytes keeps full precision.
            element = ID_DURATION + b"\x88" + struct.pack(">d", ticks)
            width = after_size - after_id
            try:
                new_size = _encode_vint(size + len(element), width)
            except ValueError:
                return blob        # would need a wider vint; leave it alone
            body_end = after_size + size
            return (blob[:after_id] + new_size + blob[after_size:body_end]
                    + element + blob[body_end:])
        if eid == ID_CLUSTER:
            return blob            # past Info; nothing to do
        pos = after_size + size
    return blob


def concat(parts: list[bytes]) -> bytes:
    """Join MediaRecorder chunks, rebasing each chunk's cluster timecodes.

    `parts[0]` must be the header chunk. Later chunks contribute their clusters
    only; their headers (when present) are dropped. Returns the joined bytes —
    on any structural surprise it falls back to plain concatenation, which is no
    worse than today's behaviour.
    """
    if not parts:
        return b""
    if len(parts) == 1:
        return parts[0]

    try:
        head = parts[0]
        out = bytearray()
        # Cluster Timecodes and Segment Duration are both expressed in ticks of
        # TimecodeScale, so these counters need no unit conversion between them.
        #
        # Two shapes of input reach this function:
        #
        #  * One continuous recording sliced on timeslice (Chrome's
        #    MediaRecorder). Cluster timecodes are ALREADY absolute and run
        #    unbroken across chunk boundaries, so they must be left alone — the
        #    chunks are arbitrary byte cuts through a single stream.
        #  * Independently-headered segments, each restarting near zero. Those
        #    need rebasing onto a running offset or they overlap.
        #
        # A chunk that opens with its own EBML header is the second kind.
        offset = 0             # how far to shift the current chunk, in ticks
        end = 0                # running end of media, in ticks

        for index, part in enumerate(parts):
            clusters = list(iter_clusters(part))

            if index == 0:
                if not clusters:
                    raise ValueError("header chunk has no clusters")
                # Keep everything before the first cluster: that is the EBML
                # header, Segment start, Info and Tracks.
                head_bytes = bytearray(part[:clusters[0][0]])
                # The Segment's declared size covers chunk 0 only. Our output is
                # far bigger, and a short size makes demuxers stop early
                # ("exceeds containing master element"). Mark it unknown-size —
                # what live WebM does — so the Segment runs to end of file.
                _mark_segment_unknown_size(head_bytes)
                # The SeekHead indexes Cues/Tracks by absolute byte offset, all
                # measured against chunk 0's layout. After joining, those point
                # at the wrong bytes and demuxers chase them into frame data.
                # Blank it to Void: same size, so nothing downstream shifts.
                _void_element(head_bytes, ID_SEEKHEAD)
                out += head_bytes
            else:
                # MediaRecorder cuts on timeslice, NOT on cluster boundaries, so
                # a chunk usually OPENS mid-cluster: the bytes before its first
                # cluster header are the tail of the previous chunk's last
                # cluster. They are frame data and must be carried across
                # verbatim — dropping them truncated the recording to chunk 0
                # (12 of 18 sessions on 2026-09-10). A chunk with no cluster
                # header at all is pure continuation: pass it through whole.
                carry_to = clusters[0][0] if clusters else len(part)
                out += part[:carry_to]

            if not clusters:
                # No cluster of its own to rebase; its blocks inherit the
                # timecode of the cluster it continues, which we already shifted.
                continue

            # Only a chunk carrying its own header restarts the clock; a
            # continuation chunk's clusters keep counting from the recording's
            # start and rebasing them would shift them into the future.
            rebase = index == 0 or part.startswith(ID_EBML)

            base = None
            last_shifted = offset
            for start, stop in clusters:
                found = cluster_timecode(part, start, stop)
                block = bytearray(part[start:stop])
                if found is None:
                    out += block
                    continue
                timecode, value_offset, value_len = found
                if not rebase:
                    out += block
                    last_shifted = timecode
                    end = max(end, timecode)
                    continue
                if base is None:
                    base = timecode
                shifted = offset + (timecode - base)
                # A shifted timecode is bigger than the original and often needs
                # a wider field (chunk 2 of a long interview goes from 1 byte to
                # 3). Widening moves every following byte, so pad to a fixed 8
                # bytes instead: same width for every cluster, offsets stay put,
                # and no value we can produce will overflow it.
                rel = value_offset - start
                widened = _uint_bytes(shifted).rjust(8, b"\x00")
                grew = 8 - value_len
                block[rel:rel + value_len] = widened
                if grew:
                    # The Timecode element's own size vint must say 8 now...
                    size_pos = rel - 1
                    if block[size_pos] != 0x80 | value_len:
                        raise ValueError("unexpected timecode size vint")
                    block[size_pos] = 0x80 | 8
                    # ...and the enclosing Cluster's size grows by the same amount.
                    block = _grow_cluster_size(block, grew)
                out += block
                last_shifted = shifted
                end = max(end, shifted)

            # A cluster's Timecode marks where it STARTS; its blocks run on past
            # that. Ending the chunk at the last cluster's timecode would drop
            # that tail and overlap the next chunk on top of it, so add the span
            # the final cluster actually covers.
            tail = _cluster_span(part, clusters[-1][0], clusters[-1][1])
            end = max(end, last_shifted + tail)
            # Only an independently-headered chunk restarts the clock, so only
            # then does the next chunk need shifting past what we just wrote.
            if rebase:
                offset = end

        blob = bytes(out)
        # Measure the finished file rather than trusting the per-chunk running
        # total: a cluster's blocks routinely spill across chunk boundaries, so
        # its true span is only visible once everything is joined.
        end = max(end, _media_end(blob))
        duration = _find_duration(blob)
        if duration is not None:
            off, length = duration
            if length in (4, 8):
                fmt = ">f" if length == 4 else ">d"
                blob = blob[:off] + struct.pack(fmt, float(end)) + blob[off + length:]
        else:
            # Chrome's live MediaRecorder header carries no Duration at all, so
            # there is nothing to overwrite — insert one. Players fall back to
            # the last timestamp without it (right length, but only once the
            # whole file is scanned), so this is about an accurate timeline up
            # front, not about the truncation itself.
            blob = _insert_duration(blob, float(end))
        return blob
    except Exception:
        log.exception("webm concat failed — falling back to byte join")
        return b"".join(parts)
