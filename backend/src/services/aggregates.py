"""Station aggregate batches, pooled diagnostics and loss-model serving.

Contract summary
----------------
* A station submits only ``count``, ``sums`` and ``cross`` for one batch; the
  loss group pools the effective submission per station and applies the
  project's original VIF rule, so raw readings never leave the station.
* Submissions are versioned per station. Only the highest version per station
  counts; a late lower version is stored for audit but left ineffective, and
  replaying a request key returns the stored row without counting it again.
* An issued diagnostic is frozen and read back verbatim.
* A loss model serves a fixed channel combination. After a correction, the
  combination keeps serving while the current pooled evaluation still retains
  every column it uses; losing any column suspends it until a recompute is
  approved, then a fresh combination reconnects.
* Fetch and correction concurrency is serialised on the batch row. A confirmed
  fetch freezes the batch revision and station versions effective before the
  confirmation, so a concurrent correction cannot change what was handed over.
"""
import hashlib
import json

from src.database import pool
from src.domain import aggregate, decision
from src.domain.contract import CHANNELS
from src.enums import CombinationState, Verdict
from src.errors import Problem
from src.models import aggregates, audit


def digest(stats):
    canonical = {
        "count": int(stats["count"]),
        "sums": [float(value) for value in stats["sums"]],
        "cross": [[float(value) for value in row] for row in stats["cross"]],
    }
    return hashlib.sha256(
        json.dumps(canonical, sort_keys=True, separators=(",", ":"), allow_nan=False).encode(),
    ).hexdigest()


def _validated(stats):
    try:
        return aggregate.validate_block(stats)
    except ValueError as error:
        raise Problem(422, "invalid_aggregate", str(error)) from None


def create_batch(name, vif_limit, actor_id):
    with pool.connection() as conn:
        batch = aggregates.insert_batch(conn, name, vif_limit, actor_id)
        if batch is None:
            raise Problem(409, "batch_exists", "That aggregate batch name already exists.")
        audit.record(conn, actor_id, "aggregate.batch_created", batch["id"],
                     {"name": name, "vif_limit": vif_limit})
    return batch


def list_batches(limit, offset):
    with pool.connection() as conn:
        return aggregates.latest_batches(conn, limit, offset)


def batch_detail(batch_id):
    with pool.connection() as conn:
        batch = aggregates.batch_by_id(conn, batch_id)
        if batch is None:
            raise Problem(404, "batch_missing", "Aggregate batch was not found.")
        latest = aggregates.latest_diagnostic(conn, batch_id)
    return {**batch, "latest_diagnostic": _diagnostic_view(latest) if latest else None}


def submit(batch_id, station, stats, actor_id, key):
    """Record one station's statistics for a batch.

    The new row is effective only when its version is the highest so far for
    that station; a late lower version is kept but stays ineffective. The same
    request key replays the first stored row; the same version without a key is
    rejected instead of being counted twice.
    """
    count, sums, cross = _validated(stats)
    fingerprint = digest(stats)
    version = int(stats["version"])
    with pool.connection() as conn:
        batch = aggregates.batch_by_id(conn, batch_id, lock=True)
        if batch is None:
            raise Problem(404, "batch_missing", "Aggregate batch was not found.")
        if key:
            existing = aggregates.submission_by_key(conn, batch_id, station, key)
            if existing is not None:
                if existing["payload_sha256"] != fingerprint:
                    raise Problem(409, "request_key_conflict",
                                  "That idempotency key already recorded different statistics.")
                return _submission_result(existing, existing["effective"], replayed=True)
        duplicate = aggregates.submission_by_version(conn, batch_id, station, version)
        if duplicate is not None:
            raise Problem(409, "version_exists",
                          "That station version already exists for this batch.")
        highest = aggregates.highest_submission(conn, batch_id, station)
        effective = highest is None or version > highest["version"]
        if effective and highest is not None:
            aggregates.deactivate_station(conn, batch_id, station)
        record = aggregates.insert_submission(
            conn, batch_id, station, version, count, sums.tolist(), cross.tolist(),
            fingerprint, effective, key, actor_id,
        )
        aggregates.bump_revision(conn, batch_id)
        audit.record(conn, actor_id, "aggregate.station_submitted", batch_id, {
            "station": station, "version": version, "effective": effective,
        })
    return _submission_result(record, effective)


def station_history(batch_id, limit, offset):
    with pool.connection() as conn:
        if aggregates.batch_by_id(conn, batch_id) is None:
            raise Problem(404, "batch_missing", "Aggregate batch was not found.")
        rows = aggregates.submissions(conn, batch_id, limit, offset)
    return [_submission_view(row) for row in rows]


def _submission_result(row, effective, replayed=False):
    return {"submission": _submission_view(row), "effective": effective, "replayed": replayed}


def issue(batch_id, vif_limit, actor_id):
    """Pool the effective submissions and freeze a new diagnostic version."""
    with pool.connection() as conn:
        batch = aggregates.batch_by_id(conn, batch_id, lock=True)
        if batch is None:
            raise Problem(404, "batch_missing", "Aggregate batch was not found.")
        effective = aggregates.effective_submissions(conn, batch_id)
        if not effective:
            raise Problem(409, "no_submissions", "At least one station must submit statistics.")
        limit = vif_limit if vif_limit is not None else batch["vif_limit"]
        try:
            result = aggregate.evaluate_pooled(
                [(row["count"], row["sums"], row["cross_products"]) for row in effective], limit,
            )
        except ValueError as error:
            raise Problem(422, "diagnostic_failed", str(error)) from None
        stations = [
            {"station": row["station"], "version": row["version"],
             "count": row["count"], "payload_sha256": row["payload_sha256"]}
            for row in effective
        ]
        pooled = aggregate.pooled_summary(effective)
        version = aggregates.next_diagnostic_version(conn, batch_id)
        record = aggregates.insert_diagnostic(
            conn, batch_id, version, batch["revision"], limit, stations, pooled, result, actor_id,
        )
        audit.record(conn, actor_id, "aggregate.diagnostic_issued", record["id"], {
            "batch_id": str(batch_id), "version": version, "vif_limit": limit,
            "stations": len(stations),
        })
    return _diagnostic_view(record)


def read_diagnostics(batch_id, limit, offset):
    with pool.connection() as conn:
        batch = aggregates.batch_by_id(conn, batch_id)
        if batch is None:
            raise Problem(404, "batch_missing", "Aggregate batch was not found.")
        rows = aggregates.diagnostics(conn, batch_id, limit, offset)
    return {"batch_id": batch_id, "offset": offset,
            "items": [_diagnostic_view(row) for row in rows]}


def read_diagnostic(batch_id, version):
    """Read one issued diagnostic back exactly as it was frozen."""
    with pool.connection() as conn:
        batch = aggregates.batch_by_id(conn, batch_id)
        if batch is None:
            raise Problem(404, "batch_missing", "Aggregate batch was not found.")
        record = aggregates.diagnostic_by_version(conn, batch_id, version)
    if record is None:
        raise Problem(404, "diagnostic_missing", "That diagnostic version was not found.")
    return _diagnostic_view(record)


def latest_diagnostic(batch_id):
    with pool.connection() as conn:
        if aggregates.batch_by_id(conn, batch_id) is None:
            raise Problem(404, "batch_missing", "Aggregate batch was not found.")
        record = aggregates.latest_diagnostic(conn, batch_id)
    if record is None:
        raise Problem(404, "diagnostic_missing", "The batch has no issued diagnostic.")
    return _diagnostic_view(record)


def review(diagnostic_id, verdict, note, actor_id):
    verdict = Verdict(verdict)
    with pool.connection() as conn:
        record = aggregates.diagnostic_by_id(conn, diagnostic_id, lock=True)
        if record is None:
            raise Problem(404, "diagnostic_missing", "That diagnostic version was not found.")
        if record["verification"] is not None:
            if record["verification"] == verdict.value and record["note"] == note:
                return _diagnostic_view(record)
            raise Problem(409, "diagnostic_finalized", "This diagnostic already has a verdict.")
        if verdict == Verdict.APPROVE and not decision.handoff(record["result"])["eligible"]:
            raise Problem(409, "gate_not_met", "The reported value did not meet the handoff rule.")
        saved = aggregates.record_verdict(conn, diagnostic_id, verdict.value, note, actor_id)
        audit.record(conn, actor_id, "aggregate.diagnostic_reviewed", diagnostic_id,
                     {"verdict": verdict.value})
    return _diagnostic_view(saved)


def create_model(name, batch_id, actor_id):
    with pool.connection() as conn:
        if aggregates.batch_by_id(conn, batch_id) is None:
            raise Problem(404, "batch_missing", "Aggregate batch was not found.")
        model = aggregates.insert_model(conn, name, batch_id, actor_id)
        if model is None:
            raise Problem(409, "model_exists", "That loss model name already exists.")
        audit.record(conn, actor_id, "aggregate.model_created", model["id"],
                     {"batch_id": str(batch_id)})
    return model


def list_models(limit, offset):
    with pool.connection() as conn:
        return aggregates.latest_models(conn, limit, offset)


def model_detail(model_id):
    with pool.connection() as conn:
        model = aggregates.model_by_id(conn, model_id)
        if model is None:
            raise Problem(404, "model_missing", "Loss model was not found.")
        live = aggregates.live_combination(conn, model_id)
        history = aggregates.combination_rows(conn, model_id, 30, 0)
    return {**model, "live_combination": _combination_view(live) if live else None,
            "history": [_combination_view(row) for row in history]}


def approve_combination(model_id, diagnostic_id, channels, actor_id, note):
    """Attach or reconnect a channel combination under an approved diagnostic."""
    with pool.connection() as conn:
        model = aggregates.model_by_id(conn, model_id, lock=True)
        if model is None:
            raise Problem(404, "model_missing", "Loss model was not found.")
        diagnostic = aggregates.diagnostic_by_id(conn, diagnostic_id)
        if diagnostic is None:
            raise Problem(404, "diagnostic_missing", "That diagnostic version was not found.")
        if diagnostic["batch_id"] != model["batch_id"]:
            raise Problem(422, "diagnostic_mismatch", "The diagnostic belongs to another batch.")
        if diagnostic["verification"] != Verdict.APPROVE.value:
            raise Problem(409, "diagnostic_not_approved",
                          "A combination requires an approved diagnostic.")
        if not channels:
            raise Problem(422, "empty_combination", "A combination needs at least one channel.")
        unknown = [channel for channel in channels if channel not in CHANNELS]
        if unknown:
            raise Problem(422, "unknown_channel", "Unknown channel: " + ", ".join(unknown) + ".")
        retained = set(diagnostic["result"]["diagnostics"]["retained_channels"])
        dropped = [channel for channel in channels if channel not in retained]
        if dropped:
            raise Problem(409, "combination_not_retained",
                          "Channels not retained by this diagnostic: " + ", ".join(dropped) + ".")
        aggregates.retire_live(conn, model_id, actor_id)
        record = aggregates.insert_combination(
            conn, model_id, diagnostic_id, list(channels), CombinationState.SERVING.value,
            note, actor_id, actor_id,
        )
        audit.record(conn, actor_id, "aggregate.combination_approved", record["id"], {
            "model_id": str(model_id), "diagnostic_id": str(diagnostic_id),
            "channels": list(channels),
        })
    return _combination_view(record)


def fetch(model_id, actor_id, key):
    """Serve the live combination under the batch version pre-confirmation.

    The batch row lock serialises this against corrections. A serving
    combination keeps serving while the current pooled evaluation still retains
    every column it uses. When a correction drops a column, the combination is
    suspended and stays stopped until a *later* diagnostic that retains those
    columns has been approved; only then does a fetch reconnect it. A stored
    receipt freezes the revision and station versions effective before the
    confirmation.
    """
    with pool.connection() as conn:
        model = aggregates.model_by_id(conn, model_id)
        if model is None:
            raise Problem(404, "model_missing", "Loss model was not found.")
        if key:
            stored = aggregates.fetch_by_key(conn, model_id, key)
            if stored is not None:
                return _fetch_view(stored, replayed=True)
        batch_id = model["batch_id"]
        batch = aggregates.batch_by_id(conn, batch_id, lock=True)
        live = aggregates.live_combination(conn, model_id, lock=True)
        if live is None:
            raise Problem(409, "no_combination", "This model has no live channel combination.")
        if live["state"] == CombinationState.SUSPENDED.value:
            live = _maybe_reconnect(conn, live, batch_id, actor_id)

        rule = aggregates.diagnostic_by_id(conn, live["diagnostic_id"])
        effective = aggregates.effective_submissions(conn, batch_id)
        try:
            current = aggregate.evaluate_pooled(
                [(row["count"], row["sums"], row["cross_products"]) for row in effective],
                rule["vif_limit"],
            )
        except ValueError as error:
            raise Problem(409, "combination_suspended", str(error)) from None
        retained = set(current["diagnostics"]["retained_channels"])
        dropped = [channel for channel in live["channels"] if channel not in retained]
        if dropped:
            aggregates.set_state(conn, live["id"], CombinationState.SUSPENDED.value,
                                 "Correction dropped a channel; awaiting a recompute.",
                                 actor_id)
            audit.record(conn, actor_id, "aggregate.combination_suspended", live["id"],
                         {"missing": dropped})
            # Commit the suspension before refusing, so a subsequent fetch sees it.
            conn.commit()
            raise Problem(409, "combination_suspended",
                          "The latest correction no longer retains "
                          + ", ".join(dropped) + "; fetch is stopped.")
        station_versions = [
            {"station": row["station"], "version": row["version"],
             "payload_sha256": row["payload_sha256"]}
            for row in effective
        ]
        values = {channel: _retained_vif(current, channel) for channel in live["channels"]}
        result = {
            "batch_id": str(batch_id), "revision": batch["revision"],
            "channels": list(live["channels"]), "retained_vif": values,
            "max_final_vif": current["metrics"]["max_final_vif"],
        }
        record = aggregates.insert_fetch(
            conn, model_id, live["id"], batch_id, batch["revision"], station_versions, result,
            key, actor_id,
        )
        audit.record(conn, actor_id, "aggregate.fetch_confirmed", record["id"],
                     {"model_id": str(model_id), "revision": batch["revision"]})
    return _fetch_view(record, replayed=False)


def _maybe_reconnect(conn, live, batch_id, actor_id):
    """Reconnect a suspended combination only under an approved later recompute.

    The approved recompute must retain every channel the combination uses and
    must be strictly newer than the diagnostic the combination was approved
    under. Without it the combination stays suspended.
    """
    approved = aggregates.approved_recompute(conn, batch_id, live["diagnostic_id"])
    if approved is None:
        raise Problem(409, "combination_suspended",
                      "A correction dropped a channel; reconnect waits for an approved recompute.")
    retained = set(approved["result"]["diagnostics"]["retained_channels"])
    if any(channel not in retained for channel in live["channels"]):
        raise Problem(409, "combination_suspended",
                      "The approved recompute does not retain every channel; fetch is stopped.")
    restored = aggregates.reconnect(
        conn, live["id"], approved["id"],
        f"Reconnected under approved diagnostic v{approved['version']}.", actor_id,
    )
    audit.record(conn, actor_id, "aggregate.combination_reconnected", live["id"],
                 {"diagnostic_version": approved["version"]})
    return restored


def fetch_history(model_id, limit, offset):
    with pool.connection() as conn:
        if aggregates.model_by_id(conn, model_id) is None:
            raise Problem(404, "model_missing", "Loss model was not found.")
        rows = aggregates.fetch_rows(conn, model_id, limit, offset)
    return [_fetch_view(row, replayed=False) for row in rows]


def _retained_vif(result, channel):
    for record in result["records"]:
        if record["channel"] == channel:
            return record["retained_vif"]
    return None


def _submission_view(row):
    return {
        "id": row["id"], "batch_id": row["batch_id"], "station": row["station"],
        "version": row["version"], "count": row["count"], "sums": row["sums"],
        "cross": row["cross_products"], "payload_sha256": row["payload_sha256"],
        "effective": row["effective"], "created_at": row["created_at"],
    }


def _diagnostic_view(row):
    return {
        "id": row["id"], "batch_id": row["batch_id"], "version": row["version"],
        "revision": row["revision"], "vif_limit": row["vif_limit"],
        "stations": row["stations"], "pooled": row["pooled"], "result": row["result"],
        "handoff": decision.handoff(row["result"]),
        "verdict": row["verification"], "note": row["note"],
        "approved_at": row["verified_at"], "created_at": row["created_at"],
    }


def _combination_view(row):
    return {
        "id": row["id"], "model_id": row["model_id"],
        "diagnostic_id": row["diagnostic_id"], "channels": row["channels"],
        "state": row["state"], "note": row["note"],
        "decided_at": row["decided_at"], "created_at": row["created_at"],
    }


def _fetch_view(row, replayed):
    return {
        "id": row["id"], "model_id": row["model_id"],
        "combination_id": row["combination_id"], "batch_id": row["batch_id"],
        "revision": row["revision"], "station_versions": row["station_versions"],
        "result": row["result"], "replayed": replayed, "created_at": row["created_at"],
    }
