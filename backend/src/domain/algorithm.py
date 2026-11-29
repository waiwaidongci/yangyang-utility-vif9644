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


def ranked_for_removal(vifs):
    # Prefer the primary direct-flow measurement when correction is equally redundant.
    highest = max(vifs.values())
    tied = [column for column, value in vifs.items() if np.isclose(value, highest, rtol=0.01)]
    return max(tied)


def evaluate(rows, params):
    data = matrix(rows, CHANNELS)
    spread = data.std(axis=0)
    constants = set(np.flatnonzero(spread < 1e-9).tolist())
    retained = [i for i in range(len(CHANNELS)) if i not in constants]
    if not retained:
        raise ValueError("Steam channel pruning requires at least one nonconstant input.")
    normalized = (data - data.mean(axis=0)) / np.where(spread < 1e-9, 1, spread)
    initial = variance_inflation(normalized, retained)
    final = initial
    removal_order = []
    while max(final.values()) > params.vif_limit:
        column = ranked_for_removal(final)
        retained.remove(column)
        removal_order.append(column)
        final = variance_inflation(normalized, retained)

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
            "vif_target": params.vif_limit,
            "removal_order": [CHANNELS[i] for i in removal_order],
            "constant_channels": [CHANNELS[i] for i in sorted(constants)],
            "retained_channels": [CHANNELS[i] for i in retained],
        },
        "records": records,
    }
