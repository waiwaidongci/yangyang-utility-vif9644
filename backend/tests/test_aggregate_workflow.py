"""End-to-end station aggregate workflow against a real PostgreSQL database."""
from src.domain.fixture import sample_rows
from tests.aggregate_support import station_stats
from tests.conftest import requires_db

pytestmark = requires_db

ROLES = ("analyst", "reviewer", "reader")


def make_batch(client, auth, name="zone6-late-shift", vif_limit=5):
    response = client.post(
        "/api/aggregate-batches", json={"name": name, "vif_limit": vif_limit},
        headers=auth["analyst"],
    )
    assert response.status_code == 201, response.text
    return response.json()


def submit(client, auth, batch, station, stats, version=1, key=None):
    headers = dict(auth["analyst"])
    if key:
        headers["Idempotency-Key"] = key
    return client.post(
        f"/api/aggregate-batches/{batch['id']}/submissions",
        json={"station": station, "version": version, **stats},
        headers=headers,
    )


def split_sample():
    rows = sample_rows()
    return rows[:90], rows[90:]


def approved_diagnostic(client, auth, batch):
    issued = client.post(
        f"/api/aggregate-batches/{batch['id']}/diagnostics", json={}, headers=auth["analyst"],
    )
    assert issued.status_code == 201, issued.text
    review = client.put(
        f"/api/diagnostics/{issued.json()['id']}/review",
        json={"verdict": "approve", "note": "Pooled gate passed for the late shift."},
        headers=auth["reviewer"],
    )
    assert review.status_code == 200, review.text
    return issued.json()


def serving_model(client, auth, batch, diagnostic, channels):
    model = client.post(
        "/api/loss-models", json={"name": "loss-zone6", "batch_id": batch["id"]},
        headers=auth["analyst"],
    )
    assert model.status_code == 201, model.text
    combination = client.post(
        f"/api/loss-models/{model.json()['id']}/combinations",
        json={"diagnostic_id": diagnostic["id"], "channels": channels,
              "note": "Initial channel combination for the loss model."},
        headers=auth["reviewer"],
    )
    assert combination.status_code == 201, combination.text
    return model.json(), combination.json()


def test_stations_submit_only_sufficient_statistics(client, auth):
    batch = make_batch(client, auth)
    left, right = split_sample()
    first = submit(client, auth, batch, "station-a", station_stats(left))
    second = submit(client, auth, batch, "station-b", station_stats(right))
    assert first.status_code == 201 and second.status_code == 201
    body = first.json()["submission"]
    assert set(body) >= {"count", "sums", "cross", "payload_sha256", "effective"}
    assert len(body["sums"]) == 6 and len(body["cross"]) == 6
    # No raw readings are present anywhere in the batch response.
    assert "rows" not in body and "observations" not in body


def test_pooled_diagnostic_matches_row_based_algorithm(client, auth):
    from src.domain import algorithm
    from src.domain.contract import Parameters

    batch = make_batch(client, auth)
    left, right = split_sample()
    submit(client, auth, batch, "station-a", station_stats(left))
    submit(client, auth, batch, "station-b", station_stats(right))
    issued = client.post(
        f"/api/aggregate-batches/{batch['id']}/diagnostics", json={}, headers=auth["analyst"],
    )
    assert issued.status_code == 201, issued.text
    body = issued.json()
    expected = algorithm.evaluate(sample_rows(), Parameters())
    assert body["result"]["records"] == expected["records"]
    assert body["result"]["diagnostics"] == expected["diagnostics"]
    assert body["pooled"]["count"] == len(sample_rows())
    assert {entry["station"] for entry in body["stations"]} == {"station-a", "station-b"}


def test_late_lower_version_is_ignored_higher_version_wins(client, auth):
    batch = make_batch(client, auth)
    rows = sample_rows()
    submit(client, auth, batch, "station-a", station_stats(rows[:90]), version=1)
    submit(client, auth, batch, "station-b", station_stats(rows[90:]), version=1)
    # Station A sends a late, lower-priority correction after version 2.
    submit(client, auth, batch, "station-a", station_stats(rows[:60]), version=2)
    late = submit(client, auth, batch, "station-a", station_stats(rows[:10]), version=1 + 0)
    assert late.status_code == 409
    assert late.json()["code"] == "version_exists"
    history = client.get(
        f"/api/aggregate-batches/{batch['id']}/submissions", headers=auth["reader"],
    ).json()
    effective = {(row["station"], row["version"]) for row in history if row["effective"]}
    assert effective == {("station-a", 2), ("station-b", 1)}


def test_first_version_may_arrive_out_of_order(client, auth):
    batch = make_batch(client, auth)
    rows = sample_rows()
    # The higher version arrives first; the late lower version is kept but
    # never becomes effective, so the pooled totals count only the higher one.
    high = submit(client, auth, batch, "station-a", station_stats(rows[:120]), version=2)
    assert high.status_code == 201 and high.json()["effective"] is True
    low = submit(client, auth, batch, "station-a", station_stats(rows[:10]), version=1)
    assert low.status_code == 201
    assert low.json()["effective"] is False
    history = client.get(
        f"/api/aggregate-batches/{batch['id']}/submissions", headers=auth["reader"],
    ).json()
    effective = [row for row in history if row["effective"]]
    assert len(effective) == 1 and effective[0]["version"] == 2


def test_retry_with_same_key_is_not_counted_twice(client, auth):
    batch = make_batch(client, auth)
    rows = sample_rows()
    stats = station_stats(rows[:90])
    first = submit(client, auth, batch, "station-a", stats, key="retry-a")
    assert first.status_code == 201 and first.json()["replayed"] is False
    again = submit(client, auth, batch, "station-a", stats, key="retry-a")
    assert again.status_code == 201
    assert again.json()["replayed"] is True
    assert again.json()["submission"]["id"] == first.json()["submission"]["id"]
    history = client.get(
        f"/api/aggregate-batches/{batch['id']}/submissions", headers=auth["reader"],
    ).json()
    assert len(history) == 1


def test_same_key_with_different_payload_conflicts(client, auth):
    batch = make_batch(client, auth)
    rows = sample_rows()
    submit(client, auth, batch, "station-a", station_stats(rows[:90]), key="same-key")
    conflict = submit(client, auth, batch, "station-a", station_stats(rows[:10]), key="same-key")
    assert conflict.status_code == 409
    assert conflict.json()["code"] == "request_key_conflict"


def test_three_station_split_matches_single_block(client, auth):
    from src.domain import algorithm
    from src.domain.contract import Parameters

    batch = make_batch(client, auth)
    rows = sample_rows()
    for station, chunk in (("station-a", rows[:60]), ("station-b", rows[60:125]),
                           ("station-c", rows[125:])):
        submit(client, auth, batch, station, station_stats(chunk))
    issued = client.post(
        f"/api/aggregate-batches/{batch['id']}/diagnostics", json={}, headers=auth["analyst"],
    ).json()
    expected = algorithm.evaluate(rows, Parameters())
    assert issued["result"]["records"] == expected["records"]
    assert issued["pooled"]["count"] == len(rows)


def test_issuing_diagnostic_freezes_it_for_verbatim_readback(client, auth):
    batch = make_batch(client, auth)
    rows = sample_rows()
    submit(client, auth, batch, "station-a", station_stats(rows[:90]))
    submit(client, auth, batch, "station-b", station_stats(rows[90:]))
    issued = client.post(
        f"/api/aggregate-batches/{batch['id']}/diagnostics", json={}, headers=auth["analyst"],
    ).json()
    # A later correction with a new version must not change the frozen readback.
    submit(client, auth, batch, "station-a", station_stats(rows[:30]), version=2)
    readback = client.get(
        f"/api/aggregate-batches/{batch['id']}/diagnostics/{issued['version']}",
        headers=auth["reader"],
    ).json()
    assert readback["result"] == issued["result"]
    assert readback["pooled"] == issued["pooled"]
    assert readback["stations"] == issued["stations"]


def test_live_combination_keeps_serving_when_all_columns_remain(client, auth):
    batch = make_batch(client, auth)
    rows = sample_rows()
    submit(client, auth, batch, "station-a", station_stats(rows[:90]))
    submit(client, auth, batch, "station-b", station_stats(rows[90:]))
    diagnostic = approved_diagnostic(client, auth, batch)
    retained = diagnostic["result"]["diagnostics"]["retained_channels"]
    model, _ = serving_model(client, auth, batch, diagnostic, retained)

    # A correction that keeps the same channel structure still retains all four.
    submit(client, auth, batch, "station-a", station_stats(rows[:120]), version=2)
    fetched = client.post(
        f"/api/loss-models/{model['id']}/fetch", headers=auth["analyst"],
    )
    assert fetched.status_code == 201, fetched.text
    body = fetched.json()
    assert set(body["result"]["channels"]) == set(retained)
    assert body["result"]["retained_vif"], "serving combination must return its per-column VIF"


def test_dropped_column_suspends_until_approved_recompute(client, auth):
    batch = make_batch(client, auth)
    rows = sample_rows()
    submit(client, auth, batch, "station-a", station_stats(rows[:90]))
    submit(client, auth, batch, "station-b", station_stats(rows[90:]))
    diagnostic = approved_diagnostic(client, auth, batch)
    retained = diagnostic["result"]["diagnostics"]["retained_channels"]
    assert "return_c" in retained
    model, _ = serving_model(client, auth, batch, diagnostic, retained)

    # The correction makes return_c exactly equal feed_c, so the pruning rule
    # drops return_c — a column the live combination uses.
    collapsed = [dict(row) for row in rows]
    for row in collapsed:
        row["return_c"] = row["feed_c"]
    submit(client, auth, batch, "station-a", station_stats(collapsed[:90]), version=2)
    submit(client, auth, batch, "station-b", station_stats(collapsed[90:]), version=2)

    stopped = client.post(f"/api/loss-models/{model['id']}/fetch", headers=auth["analyst"])
    assert stopped.status_code == 409, stopped.text
    assert stopped.json()["code"] == "combination_suspended"
    assert "return_c" in stopped.json()["detail"]

    # Issuing a recompute alone does not reconnect; the fetch stays stopped.
    recompute = client.post(
        f"/api/aggregate-batches/{batch['id']}/diagnostics", json={}, headers=auth["analyst"],
    )
    assert recompute.status_code == 201, recompute.text
    assert client.post(
        f"/api/loss-models/{model['id']}/fetch", headers=auth["analyst"],
    ).status_code == 409


def test_suspended_combination_reconnects_under_approved_recompute(client, auth):
    batch = make_batch(client, auth)
    rows = sample_rows()
    submit(client, auth, batch, "station-a", station_stats(rows[:90]))
    submit(client, auth, batch, "station-b", station_stats(rows[90:]))
    diagnostic = approved_diagnostic(client, auth, batch)
    retained = diagnostic["result"]["diagnostics"]["retained_channels"]
    model, _ = serving_model(client, auth, batch, diagnostic, retained)

    collapsed = [dict(row) for row in rows]
    for row in collapsed:
        row["return_c"] = row["feed_c"]
    submit(client, auth, batch, "station-a", station_stats(collapsed[:90]), version=2)
    submit(client, auth, batch, "station-b", station_stats(collapsed[90:]), version=2)
    assert client.post(
        f"/api/loss-models/{model['id']}/fetch", headers=auth["analyst"],
    ).status_code == 409

    # A later correction restores the independent readings, so the pooled
    # evaluation retains every column the combination uses again.
    submit(client, auth, batch, "station-a", station_stats(rows[:90]), version=3)
    submit(client, auth, batch, "station-b", station_stats(rows[90:]), version=3)
    recompute = client.post(
        f"/api/aggregate-batches/{batch['id']}/diagnostics", json={}, headers=auth["analyst"],
    ).json()
    assert set(retained) <= set(recompute["result"]["diagnostics"]["retained_channels"])

    # Fetch is still stopped while the healthy recompute is unapproved.
    assert client.post(
        f"/api/loss-models/{model['id']}/fetch", headers=auth["analyst"],
    ).status_code == 409

    client.put(
        f"/api/diagnostics/{recompute['id']}/review",
        json={"verdict": "approve", "note": "Healthy recompute covers every used column."},
        headers=auth["reviewer"],
    )
    resumed = client.post(f"/api/loss-models/{model['id']}/fetch", headers=auth["analyst"])
    assert resumed.status_code == 201, resumed.text
    assert set(resumed.json()["result"]["channels"]) == set(retained)


def test_fetch_receipt_freezes_pre_confirmation_versions(client, auth):
    batch = make_batch(client, auth)
    rows = sample_rows()
    submit(client, auth, batch, "station-a", station_stats(rows[:90]))
    submit(client, auth, batch, "station-b", station_stats(rows[90:]))
    diagnostic = approved_diagnostic(client, auth, batch)
    retained = diagnostic["result"]["diagnostics"]["retained_channels"]
    model, _ = serving_model(client, auth, batch, diagnostic, retained)

    fetched = client.post(
        f"/api/loss-models/{model['id']}/fetch", headers=auth["analyst"],
    )
    assert fetched.status_code == 201, fetched.text
    receipt = fetched.json()
    assert receipt["revision"] >= 2
    versions = {(entry["station"], entry["version"]) for entry in receipt["station_versions"]}
    assert versions == {("station-a", 1), ("station-b", 1)}

    # A later correction bumps the batch revision but not the stored receipt.
    submit(client, auth, batch, "station-a", station_stats(rows[:120]), version=2)
    replay = client.get(
        f"/api/loss-models/{model['id']}/fetches", headers=auth["reader"],
    ).json()
    assert replay[0]["revision"] == receipt["revision"]
    assert replay[0]["result"] == receipt["result"]


def test_fetch_retry_with_same_key_replays_receipt(client, auth):
    batch = make_batch(client, auth)
    rows = sample_rows()
    submit(client, auth, batch, "station-a", station_stats(rows[:90]))
    submit(client, auth, batch, "station-b", station_stats(rows[90:]))
    diagnostic = approved_diagnostic(client, auth, batch)
    retained = diagnostic["result"]["diagnostics"]["retained_channels"]
    model, _ = serving_model(client, auth, batch, diagnostic, retained)
    first = client.post(
        f"/api/loss-models/{model['id']}/fetch", headers={**auth["analyst"], "Idempotency-Key": "f-1"},
    )
    again = client.post(
        f"/api/loss-models/{model['id']}/fetch", headers={**auth["analyst"], "Idempotency-Key": "f-1"},
    )
    assert first.status_code == 201 and again.status_code == 201
    assert again.json()["id"] == first.json()["id"]
    assert again.json()["replayed"] is True


def test_unknown_or_unretained_channel_is_refused(client, auth):
    batch = make_batch(client, auth)
    rows = sample_rows()
    submit(client, auth, batch, "station-a", station_stats(rows[:90]))
    submit(client, auth, batch, "station-b", station_stats(rows[90:]))
    diagnostic = approved_diagnostic(client, auth, batch)
    model = client.post(
        "/api/loss-models", json={"name": "loss-zone6", "batch_id": batch["id"]},
        headers=auth["analyst"],
    ).json()
    unknown = client.post(
        f"/api/loss-models/{model['id']}/combinations",
        json={"diagnostic_id": diagnostic["id"], "channels": ["nope"],
              "note": "Reject an unknown channel name."},
        headers=auth["reviewer"],
    )
    assert unknown.status_code == 422
    dropped = client.post(
        f"/api/loss-models/{model['id']}/combinations",
        json={"diagnostic_id": diagnostic["id"], "channels": ["makeup_pct"],
              "note": "Reject a channel the diagnostic did not retain."},
        headers=auth["reviewer"],
    )
    assert dropped.status_code == 409
    assert dropped.json()["code"] == "combination_not_retained"


def test_combination_requires_approved_diagnostic(client, auth):
    batch = make_batch(client, auth)
    rows = sample_rows()
    submit(client, auth, batch, "station-a", station_stats(rows[:90]))
    submit(client, auth, batch, "station-b", station_stats(rows[90:]))
    issued = client.post(
        f"/api/aggregate-batches/{batch['id']}/diagnostics", json={}, headers=auth["analyst"],
    ).json()
    model = client.post(
        "/api/loss-models", json={"name": "loss-zone6", "batch_id": batch["id"]},
        headers=auth["analyst"],
    ).json()
    response = client.post(
        f"/api/loss-models/{model['id']}/combinations",
        json={"diagnostic_id": issued["id"], "channels": ["direct_tph"],
              "note": "Should be refused before reviewer approval."},
        headers=auth["reviewer"],
    )
    assert response.status_code == 409
    assert response.json()["code"] == "diagnostic_not_approved"


def test_role_guards(client, auth):
    batch = make_batch(client, auth)
    rows = sample_rows()
    denied = client.post(
        f"/api/aggregate-batches/{batch['id']}/submissions",
        json={"station": "station-a", "version": 1, **station_stats(rows[:90])},
        headers=auth["reviewer"],
    )
    assert denied.status_code == 403
    assert client.get(
        f"/api/aggregate-batches/{batch['id']}/submissions", headers=auth["reader"],
    ).status_code == 200


def test_rejected_diagnostic_cannot_activate_a_combination(client, auth):
    batch = make_batch(client, auth)
    rows = sample_rows()
    submit(client, auth, batch, "station-a", station_stats(rows[:90]))
    submit(client, auth, batch, "station-b", station_stats(rows[90:]))
    issued = client.post(
        f"/api/aggregate-batches/{batch['id']}/diagnostics", json={}, headers=auth["analyst"],
    ).json()
    client.put(
        f"/api/diagnostics/{issued['id']}/review",
        json={"verdict": "reject", "note": "Reviewer declined the pooled gate."},
        headers=auth["reviewer"],
    )
    model = client.post(
        "/api/loss-models", json={"name": "loss-zone6", "batch_id": batch["id"]},
        headers=auth["analyst"],
    ).json()
    response = client.post(
        f"/api/loss-models/{model['id']}/combinations",
        json={"diagnostic_id": issued["id"], "channels": ["direct_tph"],
              "note": "Rejected diagnostic must not activate."},
        headers=auth["reviewer"],
    )
    assert response.status_code == 409
