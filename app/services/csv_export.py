"""Tiny CSV writer used by report-export endpoints."""
import csv
import io
from typing import Iterable, Sequence


def to_csv(headers: Sequence[str], rows: Iterable[Sequence]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(headers)
    for r in rows:
        w.writerow(r)
    return buf.getvalue()
