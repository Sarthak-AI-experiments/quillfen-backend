"""Re-join screening recordings whose stitch dropped most of the footage.

Two defects have produced bad `video_full` rows:

  2026-09-09 and earlier — a plain byte join left the header's Duration
    describing only the first 15s chunk, so players raced the interview through
    that window ("plays at 3x").
  2026-09-10 (92e66b2) — the new join copied only top-level Cluster elements,
    but Chrome cuts chunks mid-cluster, so every continuation chunk was dropped
    and `video_full` came back the size of chunk 0 ("stops after 15 seconds").

Both are repaired the same way: re-run the join over the source chunks, which
are retained for 90 days. Selection targets the truncation — a `video_full`
much smaller than the chunks it came from.

    python -m scripts.restitch_screening_video --dry-run
    python -m scripts.restitch_screening_video
    python -m scripts.restitch_screening_video --session <uuid>

Safe to re-run: a recording that already holds its chunks' worth of bytes is
left alone unless --force is given.
"""

from __future__ import annotations

import argparse
import logging
import sys

from sqlalchemy import func

from app.database import SessionLocal
from app.models.screening import ScreeningMedia
from app.services import s3 as s3svc
from app.services.webm_concat import concat as webm_join

log = logging.getLogger("restitch")

# A healthy join is ~100% of the chunk bytes. Anything under this lost footage.
KEPT_RATIO_OK = 0.6
# Below this many chunks there is not enough material for the ratio to mean much.
MIN_CHUNKS = 8


def _candidates(db, session_id: str | None, limit: int):
    """video_full rows whose session has enough chunks to judge, newest first.

    size_bytes is NOT reliably populated on chunk rows (it is NULL for every
    chunk in prod), so the byte totals here are only a hint — the caller
    measures the real objects in S3 before deciding anything.
    """
    chunk_bytes = (
        db.query(
            ScreeningMedia.session_id.label("sid"),
            func.count(ScreeningMedia.id).label("n"),
            func.coalesce(func.sum(ScreeningMedia.size_bytes), 0).label("total"),
        )
        .filter(ScreeningMedia.kind == "video",
                ScreeningMedia.deleted_at.is_(None))
        .group_by(ScreeningMedia.session_id)
        .subquery()
    )
    q = (db.query(ScreeningMedia, chunk_bytes.c.n, chunk_bytes.c.total)
         .join(chunk_bytes, chunk_bytes.c.sid == ScreeningMedia.session_id)
         .filter(ScreeningMedia.kind == "video_full",
                 ScreeningMedia.deleted_at.is_(None),
                 chunk_bytes.c.n >= MIN_CHUNKS))
    if session_id:
        q = q.filter(ScreeningMedia.session_id == session_id)
    return q.order_by(ScreeningMedia.created_at.desc()).limit(limit).all()


def restitch(session_id: str | None, limit: int, dry_run: bool, force: bool) -> int:
    db = SessionLocal()
    repaired = skipped = failed = 0
    try:
        rows = _candidates(db, session_id, limit)
        print(f"{len(rows)} stitched recording(s) with >= {MIN_CHUNKS} chunks")

        for full, n_chunks, chunk_total in rows:
            sid = full.session_id

            chunks = (db.query(ScreeningMedia)
                      .filter_by(session_id=sid, kind="video")
                      .filter(ScreeningMedia.deleted_at.is_(None))
                      .order_by(ScreeningMedia.chunk_seq).all())

            # Measure S3 rather than trust size_bytes, which is NULL on chunks.
            # HEAD is cheap; this is the only way to see the truncation.
            # head_object returns None for a missing key rather than raising.
            def _size(key: str) -> int:
                head = s3svc.head_object(key)
                return int(head["ContentLength"]) if head else 0

            full_size = _size(full.s3_key)
            chunk_total = sum(_size(c.s3_key) for c in chunks)
            if not full_size or not chunk_total:
                print(f"  {sid}: objects missing from S3 — skipped")
                skipped += 1
                continue

            kept = full_size / chunk_total if chunk_total else 1.0
            if not force and kept >= KEPT_RATIO_OK:
                skipped += 1
                continue

            print(f"  {sid}: {full_size:,} of {chunk_total:,} chunk bytes "
                  f"({kept:.0%}) across {n_chunks} chunks")
            parts, missing = [], []
            for c in chunks:
                try:
                    parts.append(s3svc.get_object_bytes(c.s3_key))
                except Exception:
                    missing.append(c.chunk_seq)
            if not parts or chunks[0].chunk_seq in missing:
                print("      header chunk unreadable — cannot repair")
                skipped += 1
                continue

            blob = webm_join(parts)
            raw_total = sum(len(p) for p in parts)
            if raw_total and len(blob) < raw_total * KEPT_RATIO_OK:
                # Same guard stitch_video() applies: never publish a join that
                # lost footage — a byte concatenation keeps every frame.
                print(f"      join kept only {len(blob) / raw_total:.0%} — "
                      "using byte concatenation instead")
                blob = b"".join(parts)
            note = f", {len(missing)} chunk(s) never uploaded" if missing else ""

            if dry_run:
                print(f"      would rewrite -> {len(blob):,} bytes{note}")
                repaired += 1
                continue
            try:
                s3svc.put_object_bytes(full.s3_key, blob, "video/webm")
                full.size_bytes = len(blob)
                db.add(full)
                db.commit()
                print(f"      rewritten -> {len(blob):,} bytes{note}")
                repaired += 1
            except Exception as e:
                db.rollback()
                print(f"      FAILED — {e}")
                failed += 1

        verb = "would repair" if dry_run else "repaired"
        print(f"\n{verb} {repaired}, skipped {skipped}, failed {failed}")
        return 1 if failed else 0
    finally:
        db.close()


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING)
    ap = argparse.ArgumentParser()
    ap.add_argument("--session", help="repair a single screening id")
    ap.add_argument("--limit", type=int, default=500)
    ap.add_argument("--dry-run", action="store_true", help="report without writing")
    ap.add_argument("--force", action="store_true", help="rewrite even if it looks fine")
    a = ap.parse_args()
    sys.exit(restitch(a.session, a.limit, a.dry_run, a.force))
