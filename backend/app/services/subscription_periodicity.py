"""Is this set of dates a series, and how often does it repeat?

Pure on purpose, the same way `reconciliation_engine` is: no session, no
models, no imports from anything that has them. The thresholds here are what
someone will actually tune after looking at their own data, and they are only
tunable if they can be exercised without a database.
"""
from __future__ import annotations

import statistics
from datetime import date
from decimal import Decimal
from typing import Optional, Sequence

#: (name, target days, tolerance). The names are exactly the six values
#: `RecurringTransaction.frequency` accepts, so a confirmed candidate needs
#: no translation on its way into a bill.
CADENCES: tuple[tuple[str, int, int], ...] = (
    ("weekly", 7, 2),
    ("biweekly", 14, 3),
    ("monthly", 30, 4),
    ("quarterly", 91, 10),
    ("semiannual", 182, 14),
    ("yearly", 365, 20),
)

MIN_OCCURRENCES = 3
MAX_AMOUNT_VARIATION = 0.15
MIN_CADENCE_CONSISTENCY = 0.60


def gaps(dates: Sequence[date]) -> list[int]:
    """Days between consecutive dates, ascending."""
    ordered = sorted(dates)
    return [(later - earlier).days for earlier, later in zip(ordered, ordered[1:])]


def classify_cadence(day_gaps: Sequence[int]) -> tuple[Optional[str], float, int]:
    """Which cadence these gaps are, how consistently, and their median gap.

    The median picks the bucket and the consistency decides whether to
    believe it. The median alone is not enough: irregular shopping has a
    median that lands inside some bucket by accident, and only the share of
    gaps that actually fall in the bucket separates that from real billing.

    A rejected classification still returns its consistency and median, so a
    caller can say *why* rather than only *no*.
    """
    if len(day_gaps) < MIN_OCCURRENCES - 1:
        return None, 0.0, 0
    median_gap = round(statistics.median(day_gaps))
    for name, target, tolerance in CADENCES:
        if abs(median_gap - target) <= tolerance:
            inside = sum(1 for gap in day_gaps if abs(gap - target) <= tolerance)
            consistency = inside / len(day_gaps)
            if consistency >= MIN_CADENCE_CONSISTENCY:
                return name, consistency, median_gap
            return None, consistency, median_gap
    return None, 0.0, median_gap


def amount_variation(amounts: Sequence[Decimal]) -> float:
    """Coefficient of variation: spread as a share of the mean.

    Scale-free, which is the point — 50 cents of drift on a 9.99 subscription
    is suspicious and on a 900.00 one is rounding. Returns 1.0 (reject) rather
    than raising when there is nothing to measure.
    """
    values = [float(amount) for amount in amounts]
    if not values:
        return 1.0
    mean = statistics.fmean(values)
    if mean == 0:
        return 1.0
    return statistics.pstdev(values) / abs(mean)
