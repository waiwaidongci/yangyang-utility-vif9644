"""Domain checks for sufficient-statistic pooling (no database)."""
import numpy as np
import pytest

from src.domain import aggregate, algorithm
from src.domain.contract import CHANNELS, Parameters
from src.domain.fixture import sample_rows
from tests.aggregate_support import merged, station_stats


def rows_matrix(rows):
    return np.asarray([[row[channel] for channel in CHANNELS] for row in rows], dtype=float)


def test_pooled_statistics_reproduce_row_based_result():
    rows = sample_rows()
    expected = algorithm.evaluate(rows, Parameters())
    stats = station_stats(rows)
    pooled = aggregate.evaluate_pooled([(stats["count"], stats["sums"], stats["cross"])], 5)
    assert pooled["records"] == expected["records"]
    assert pooled["metrics"] == expected["metrics"]
    assert pooled["diagnostics"] == expected["diagnostics"]


def test_pooled_statistics_are_split_invariant():
    rows = sample_rows()
    expected = algorithm.evaluate(rows, Parameters())
    matrix = rows_matrix(rows)
    for cuts in ((60, 60, 60), (35, 100, 45), (90, 90)):
        parts, start = [], 0
        for size in cuts:
            parts.append(station_stats_rows(matrix[start:start + size]))
            start += size
        pooled = aggregate.evaluate_pooled(
            [(part["count"], part["sums"], part["cross"]) for part in parts], 5,
        )
        assert pooled["records"] == expected["records"]
        assert pooled["diagnostics"] == expected["diagnostics"]


def station_stats_rows(data):
    return {"count": len(data), "sums": data.sum(axis=0).tolist(), "cross": (data.T @ data).tolist()}


def test_merge_matches_single_block():
    rows = sample_rows()
    left, right = rows[:100], rows[100:]
    whole = station_stats(rows)
    combined = merged(station_stats(left), station_stats(right))
    assert combined["count"] == whole["count"]
    assert combined["sums"] == pytest.approx(whole["sums"])
    assert np.asarray(combined["cross"]) == pytest.approx(np.asarray(whole["cross"]))


def test_validation_rejects_asymmetric_cross():
    stats = station_stats(sample_rows())
    stats["cross"][0][1] += 5
    with pytest.raises(ValueError, match="symmetric"):
        aggregate.validate_block(stats)


def test_validation_rejects_wrong_width_and_non_positive_count():
    stats = station_stats(sample_rows())
    with pytest.raises(ValueError, match="6 numbers"):
        aggregate.validate_block({**stats, "sums": stats["sums"][:5]})
    with pytest.raises(ValueError, match="positive integer"):
        aggregate.validate_block({**stats, "count": 0})


def test_validation_rejects_missing_key():
    stats = station_stats(sample_rows())
    stats.pop("cross")
    with pytest.raises(ValueError, match="cross"):
        aggregate.validate_block(stats)


def test_single_constant_channel_is_reported_not_pooled_in():
    rows = sample_rows()
    pooled = aggregate.evaluate_pooled(
        [tuple(station_stats(rows).values())], 5,
    )
    assert "makeup_pct" in pooled["diagnostics"]["constant_channels"]


def test_rows_without_readings_still_raise_for_all_constant():
    rows = sample_rows()
    for row in rows:
        for channel in CHANNELS:
            row[channel] = 10.0
    stats = station_stats(rows)
    with pytest.raises(ValueError, match="nonconstant"):
        aggregate.evaluate_pooled([(stats["count"], stats["sums"], stats["cross"])], 5)
