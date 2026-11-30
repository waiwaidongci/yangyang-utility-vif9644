"""Helpers that turn raw fixture rows into station sufficient statistics."""
import numpy as np

from src.domain.contract import CHANNELS


def station_stats(rows):
    """Return ``count``, ``sums`` and ``cross`` for a set of observation rows."""
    data = np.asarray([[row[channel] for channel in CHANNELS] for row in rows], dtype=float)
    return {
        "count": len(rows),
        "sums": data.sum(axis=0).tolist(),
        "cross": (data.T @ data).tolist(),
    }


def merged(*parts):
    """Element-wise merge of station statistics, as the loss group pools them."""
    count = sum(part["count"] for part in parts)
    sums = np.sum([np.asarray(part["sums"], dtype=float) for part in parts], axis=0)
    cross = np.sum([np.asarray(part["cross"], dtype=float) for part in parts], axis=0)
    return {"count": count, "sums": sums.tolist(), "cross": cross.tolist()}
