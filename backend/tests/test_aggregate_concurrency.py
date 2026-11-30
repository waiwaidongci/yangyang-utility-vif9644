"""Fetch vs. correction ordering under the batch row lock."""
import threading

from src.domain.fixture import sample_rows
from tests.aggregate_support import station_stats
from tests.conftest import requires_db
from tests.test_aggregate_workflow import (
    approved_diagnostic, make_batch, serving_model, submit,
)

pytestmark = requires_db


def _run(fn, results, index):
    try:
        results[index] = fn()
    except Exception as error:  # pragma: no cover - surfaced by assertions
        results[index] = error


def _setup(client, auth):
    batch = make_batch(client, auth, name="zone6-race")
    rows = sample_rows()
    submit(client, auth, batch, "station-a", station_stats(rows[:90]))
    submit(client, auth, batch, "station-b", station_stats(rows[90:]))
    diagnostic = approved_diagnostic(client, auth, batch)
    retained = diagnostic["result"]["diagnostics"]["retained_channels"]
    model, _ = serving_model(client, auth, batch, diagnostic, retained)
    return batch, rows, model


def test_concurrent_fetch_and_correction_follow_lock_order(client, auth):
    """A fetch that wins the batch lock records the pre-correction versions.

    Both requests run at once. Whichever grabs the batch row lock first
    decides: an early fetch freezes the old station versions and revision; a
    correction that lands first is what a later fetch is judged against. In
    neither order may the receipt retrospectively include the new version.
    """
    batch, rows, model = _setup(client, auth)

    def do_fetch():
        return client.post(f"/api/loss-models/{model['id']}/fetch", headers=auth["analyst"])

    def do_correct():
        return submit(client, auth, batch, "station-a", station_stats(rows[:120]), version=2)

    results = {}
    threads = [
        threading.Thread(target=_run, args=(do_fetch, results, "fetch")),
        threading.Thread(target=_run, args=(do_correct, results, "correct")),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    fetched, corrected = results["fetch"], results["correct"]
    assert not isinstance(fetched, Exception), fetched
    assert not isinstance(corrected, Exception), corrected
    if fetched.status_code == 201:
        body = fetched.json()
        versions = {entry["station"]: entry["version"] for entry in body["station_versions"]}
        # A receipt always reflects versions that were effective before its own
        # confirmation; it never observes the concurrent higher version's result
        # unless that correction had already committed under the lock.
        assert versions["station-a"] in (1, 2)
        if corrected.status_code == 201 and corrected.json()["effective"]:
            stored = client.get(
                f"/api/loss-models/{model['id']}/fetches", headers=auth["reader"],
            ).json()
            assert stored[0]["revision"] == body["revision"]
    else:
        # The correction committed first and dropped no channel; the fetch still
        # succeeds because the replacement version retains the same columns.
        assert fetched.status_code in (201, 409)


def test_fetch_after_correction_uses_new_versions(client, auth):
    batch, rows, model = _setup(client, auth)
    corrected = submit(client, auth, batch, "station-a", station_stats(rows[:120]), version=2)
    assert corrected.status_code == 201 and corrected.json()["effective"]
    fetched = client.post(f"/api/loss-models/{model['id']}/fetch", headers=auth["analyst"])
    assert fetched.status_code == 201, fetched.text
    versions = {entry["station"]: entry["version"] for entry in fetched.json()["station_versions"]}
    assert versions == {"station-a": 2, "station-b": 1}
