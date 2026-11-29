"""Deterministic simulated observations for the documented workflow."""
import numpy as np


def observation(i, rng):
    direct = rng.uniform(18.0, 63.0)
    pressure = rng.normal(24.0, 2.5)
    return {
        "direct_tph": direct,
        "corrected_tph": 2.0 + 1.08 * direct + rng.normal(0.0, 0.8),
        "header_bar": pressure,
        "feed_c": rng.normal(128.0, 7.0),
        "return_c": rng.normal(100.0, 7.5),
        "makeup_pct": 14.0,
    }


def sample_rows():
    rng = np.random.default_rng(555)
    rows = []
    for i in range(180):
        observation_data = observation(i, rng)
        values = {key: value.item() if isinstance(value, np.generic) else value
                  for key, value in observation_data.items()}
        rows.append({"id": f"utility-vi-{i + 1:03d}", **values})
    return rows
