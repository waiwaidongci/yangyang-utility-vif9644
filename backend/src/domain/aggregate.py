"""Station aggregate statistics: sample count, column sums and cross-products.

Each station submits one batch of sufficient statistics per shift. The loss
group pools them (element-wise sums) and runs the project's original VIF rule
on the pooled correlation matrix, so no raw readings leave the stations.
"""
import math

import numpy as np

from src.domain import algorithm
from src.domain.contract import CHANNELS, MAX_STAT_VALUE


def validate_block(stats, label="station batch"):
    """Check one station's count, sums and cross-product matrix.

    Returns the validated ``(count, sums, cross)`` as Python scalars/arrays.
    Rejects missing keys, wrong widths, non-finite or out-of-range numbers, and
    an asymmetric cross-product matrix.
    """
    if not isinstance(stats, dict):
        raise ValueError(f"{label} must be an object with count, sums and cross.")
    missing = [key for key in ("count", "sums", "cross") if key not in stats]
    if missing:
        raise ValueError(f"{label} is missing {', '.join(missing)}.")
    count = stats["count"]
    if not isinstance(count, int) or isinstance(count, bool) or count < 1:
        raise ValueError(f"{label} count must be a positive integer.")
    sums = _vector(stats["sums"], f"{label} sums")
    cross = _matrix(stats["cross"], f"{label} cross")
    width = len(CHANNELS)
    for row in range(width):
        for column in range(row + 1, width):
            left, right = float(cross[row][column]), float(cross[column][row])
            if not math.isclose(left, right, rel_tol=1e-9, abs_tol=1e-6):
                raise ValueError(f"{label} cross-product matrix must be symmetric.")
    return count, sums, cross


def _finite(value, label):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} must be a finite number.")
    value = float(value)
    if not math.isfinite(value) or abs(value) > MAX_STAT_VALUE:
        raise ValueError(f"{label} must be a finite number within ±{MAX_STAT_VALUE:g}.")
    return value


def _vector(values, label):
    if not isinstance(values, (list, tuple)) or len(values) != len(CHANNELS):
        raise ValueError(f"{label} must list {len(CHANNELS)} numbers in channel order.")
    return np.asarray([_finite(value, f"{label}[{CHANNELS[i]}]") for i, value in enumerate(values)], dtype=float)


def _matrix(values, label):
    if not isinstance(values, (list, tuple)) or len(values) != len(CHANNELS):
        raise ValueError(f"{label} must be a {len(CHANNELS)}×{len(CHANNELS)} matrix in channel order.")
    rows = []
    for i, row in enumerate(values):
        if not isinstance(row, (list, tuple)) or len(row) != len(CHANNELS):
            raise ValueError(f"{label} row {i} must list {len(CHANNELS)} numbers.")
        rows.append([_finite(value, f"{label}[{i}][{j}]") for j, value in enumerate(row)])
    return np.asarray(rows, dtype=float)


def pool(batches):
    """Element-wise sum of validated station blocks.

    ``batches`` is an iterable of ``(count, sums, cross)`` triples.
    Returns the pooled count, sums and cross-product matrix.
    """
    batches = list(batches)
    if not batches:
        raise ValueError("At least one station batch is required.")
    count = sum(int(batch[0]) for batch in batches)
    sums = np.sum([np.asarray(batch[1], dtype=float) for batch in batches], axis=0)
    cross = np.sum([np.asarray(batch[2], dtype=float) for batch in batches], axis=0)
    return count, sums, cross


def evaluate_pooled(batches, vif_limit):
    """Run the original VIF pruning rule on pooled sufficient statistics."""
    count, sums, cross = pool(batches)
    spread, correlation = algorithm.column_stats(count, sums, cross)
    return algorithm.evaluate_correlation(correlation, spread, vif_limit)


def pooled_summary(rows):
    """Pool effective submission rows into a JSON-ready summary.

    ``rows`` are mappings with ``count``, ``sums``, ``cross_products`` and
    ``station`` (the database column is ``cross_products`` because ``cross`` is
    reserved in SQL).
    """
    count, sums, cross = pool(
        [(row["count"], row["sums"], row["cross_products"]) for row in rows],
    )
    return {
        "count": int(count),
        "sums": [float(value) for value in sums],
        "cross": [[float(value) for value in row] for row in cross],
        "stations": [row["station"] for row in rows],
    }
