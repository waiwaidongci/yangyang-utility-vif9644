"""Eliminate redundant steam meter channels using regression-based VIF diagnostics."""
import numpy as np

from src.domain.numeric import matrix, number


CHANNELS = ("direct_tph", "corrected_tph", "header_bar", "feed_c", "return_c", "makeup_pct")
VIF_CEILING = 1e8


def variance_inflation(data, columns):
    if len(columns) == 1:
        return {columns[0]: 1.0}
    factors = {}
    for column in columns:
        predictors = [other for other in columns if other != column]
        response = data[:, column]
        design = data[:, predictors]
        coefficients, *_ = np.linalg.lstsq(design, response, rcond=None)
        residual = response - design @ coefficients
        inverse_vif = float(np.dot(residual, residual) / np.dot(response, response))
        factors[column] = 1.0 / max(1.0 / VIF_CEILING, min(1.0, inverse_vif))
    return factors


def variance_inflation_correlation(correlation, indices):
    """VIFs of ``indices`` from a correlation matrix (unit diagonal)."""
    if len(indices) == 1:
        return {indices[0]: 1.0}
    block = correlation[np.ix_(indices, indices)]
    factors = {}
    for position, column in enumerate(indices):
        others = [k for k in range(len(indices)) if k != position]
        response = block[others, position]
        design = block[np.ix_(others, others)]
        coefficients, *_ = np.linalg.lstsq(design, response, rcond=None)
        explained = float(response @ coefficients)
        # The response is centred by construction, so R² is the explained
        # share of its own sum of squares (which is one on the diagonal).
        inverse_vif = max(0.0, 1.0 - explained)
        factors[column] = 1.0 / max(1.0 / VIF_CEILING, min(1.0, inverse_vif))
    return factors


def column_stats(count, sums, cross):
    """Per-column variance from n, column sums and cross-products.

    Returns the standard deviations and the correlation matrix built from
    them. ``cross`` is the symmetric cross-product matrix ``XᵀX``.
    """
    count = float(count)
    sums = np.asarray(sums, dtype=float)
    cross = np.asarray(cross, dtype=float)
    means = sums / count
    variance = np.diag(cross) / count - means ** 2
    spread = np.sqrt(np.maximum(variance, 0.0))
    return spread, correlation_from(count, sums, cross, spread)


def correlation_from(count, sums, cross, spread):
    count = float(count)
    sums = np.asarray(sums, dtype=float)
    cross = np.asarray(cross, dtype=float)
    means = sums / count
    covariance = cross / count - np.outer(means, means)
    scale = np.outer(spread, spread)
    with np.errstate(divide="ignore", invalid="ignore"):
        correlation = np.where(scale > 1e-12, covariance / scale, 0.0)
    np.fill_diagonal(correlation, 1.0)
    return correlation


def ranked_for_removal(vifs):
    # Prefer the primary direct-flow measurement when correction is equally redundant.
    highest = max(vifs.values())
    tied = [column for column, value in vifs.items() if np.isclose(value, highest, rtol=0.01)]
    return max(tied)


def prune(initial, retained, vif_for, vif_limit):
    """Drop the most redundant channel until every VIF meets the limit.

    ``vif_for`` recomputes the factors for a subset of original channel
    indices. The same loop is used by row-based and sufficient-statistic
    evaluations so both follow one pruning rule.
    """
    retained = list(retained)
    final = dict(initial)
    removal_order = []
    while max(final.values()) > vif_limit:
        column = ranked_for_removal(final)
        retained.remove(column)
        removal_order.append(column)
        final = vif_for(retained)
    return final, retained, removal_order


def assemble(initial, final, retained, constants, removal_order, vif_limit):
    records = []
    for i, name in enumerate(CHANNELS):
        kept = i in final
        reason = "retained" if kept else ("constant" if i in constants else "multicollinearity")
        records.append({
            "id": name,
            "channel": name,
            "initial_vif": number(initial[i]) if i in initial else None,
            "retained_vif": number(final[i]) if kept else None,
            "outcome": reason,
            "review": not kept,
        })
    return {
        "metrics": {
            "max_final_vif": number(max(final.values())),
            "retained_channels": len(retained),
        },
        "diagnostics": {
            "vif_ceiling": VIF_CEILING,
            "vif_target": vif_limit,
            "removal_order": [CHANNELS[i] for i in removal_order],
            "constant_channels": [CHANNELS[i] for i in sorted(constants)],
            "retained_channels": [CHANNELS[i] for i in retained],
        },
        "records": records,
    }


def evaluate(rows, params):
    data = matrix(rows, CHANNELS)
    spread = data.std(axis=0)
    constants = set(np.flatnonzero(spread < 1e-9).tolist())
    retained = [i for i in range(len(CHANNELS)) if i not in constants]
    if not retained:
        raise ValueError("Steam channel pruning requires at least one nonconstant input.")
    normalized = (data - data.mean(axis=0)) / np.where(spread < 1e-9, 1, spread)
    initial = variance_inflation(normalized, retained)
    final, retained, removal_order = prune(
        initial, retained, lambda subset: variance_inflation(normalized, subset), params.vif_limit,
    )
    return assemble(initial, final, retained, constants, removal_order, params.vif_limit)


def evaluate_correlation(correlation, spread, vif_limit):
    """Run the same pruning rule from a correlation matrix and column spreads."""
    constants = set(np.flatnonzero(spread < 1e-9).tolist())
    retained = [i for i in range(len(CHANNELS)) if i not in constants]
    if not retained:
        raise ValueError("Steam channel pruning requires at least one nonconstant input.")
    initial = variance_inflation_correlation(correlation, retained)
    final, retained, removal_order = prune(
        initial, retained,
        lambda subset: variance_inflation_correlation(correlation, subset), vif_limit,
    )
    return assemble(initial, final, retained, constants, removal_order, vif_limit)
