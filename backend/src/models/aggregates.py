from uuid import uuid4

from psycopg.types.json import Jsonb


BATCH_SUMMARY = "id, name, vif_limit, revision, created_at"
SUBMISSION_SUMMARY = (
    "id, batch_id, station, version, count, sums, cross_products, payload_sha256, "
    "effective, request_key, created_at"
)
DIAGNOSTIC_SUMMARY = (
    "id, batch_id, version, revision, vif_limit, stations, pooled, result, "
    "verification, note, verified_at, created_at"
)
MODEL_SUMMARY = "id, name, batch_id, created_at"
COMBINATION_SUMMARY = (
    "id, model_id, diagnostic_id, channels, state, note, decided_at, created_at"
)
FETCH_SUMMARY = (
    "id, model_id, combination_id, batch_id, revision, station_versions, result, "
    "request_key, created_at"
)


def insert_batch(conn, name, vif_limit, actor_id):
    return conn.execute(
        f"""INSERT INTO aggregate_batches(id,name,vif_limit,created_by) VALUES (%s,%s,%s,%s)
        ON CONFLICT(name) DO NOTHING RETURNING {BATCH_SUMMARY}""",
        (uuid4(), name, vif_limit, actor_id),
    ).fetchone()


def batch_by_id(conn, batch_id, lock=False):
    suffix = " FOR UPDATE" if lock else ""
    return conn.execute(
        f"SELECT {BATCH_SUMMARY} FROM aggregate_batches WHERE id=%s{suffix}", (batch_id,),
    ).fetchone()


def batch_by_name(conn, name):
    return conn.execute(
        f"SELECT {BATCH_SUMMARY} FROM aggregate_batches WHERE name=%s", (name,),
    ).fetchone()


def latest_batches(conn, limit, offset):
    return conn.execute(
        f"SELECT {BATCH_SUMMARY} FROM aggregate_batches ORDER BY created_at DESC, id DESC "
        f"LIMIT %s OFFSET %s", (limit, offset),
    ).fetchall()


def bump_revision(conn, batch_id):
    row = conn.execute(
        "UPDATE aggregate_batches SET revision=revision+1 WHERE id=%s RETURNING revision",
        (batch_id,),
    ).fetchone()
    if row is None:
        raise LookupError("batch")
    return row["revision"]


def submission_by_version(conn, batch_id, station, version):
    return conn.execute(
        f"SELECT {SUBMISSION_SUMMARY} FROM station_submissions "
        f"WHERE batch_id=%s AND station=%s AND version=%s",
        (batch_id, station, version),
    ).fetchone()


def submission_by_key(conn, batch_id, station, key):
    return conn.execute(
        f"SELECT {SUBMISSION_SUMMARY} FROM station_submissions "
        f"WHERE batch_id=%s AND station=%s AND request_key=%s",
        (batch_id, station, key),
    ).fetchone()


def highest_submission(conn, batch_id, station):
    return conn.execute(
        f"SELECT {SUBMISSION_SUMMARY} FROM station_submissions "
        f"WHERE batch_id=%s AND station=%s ORDER BY version DESC LIMIT 1",
        (batch_id, station),
    ).fetchone()


def deactivate_station(conn, batch_id, station):
    conn.execute(
        "UPDATE station_submissions SET effective=false "
        "WHERE batch_id=%s AND station=%s AND effective",
        (batch_id, station),
    )


def insert_submission(conn, batch_id, station, version, count, sums, cross_products, digest,
                      effective, key, actor_id):
    return conn.execute(
        f"""INSERT INTO station_submissions(id,batch_id,station,version,count,sums,cross_products,
            payload_sha256,effective,request_key,created_by)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING {SUBMISSION_SUMMARY}""",
        (uuid4(), batch_id, station, version, count, Jsonb(sums), Jsonb(cross_products),
         digest, effective, key, actor_id),
    ).fetchone()


def submissions(conn, batch_id, limit, offset):
    return conn.execute(
        f"SELECT {SUBMISSION_SUMMARY} FROM station_submissions WHERE batch_id=%s "
        f"ORDER BY station, version DESC LIMIT %s OFFSET %s",
        (batch_id, limit, offset),
    ).fetchall()


def stations_of(conn, batch_id):
    return [
        row["station"] for row in conn.execute(
            "SELECT DISTINCT station FROM station_submissions WHERE batch_id=%s ORDER BY station",
            (batch_id,),
        ).fetchall()
    ]


def effective_submissions(conn, batch_id):
    return conn.execute(
        f"SELECT {SUBMISSION_SUMMARY} FROM station_submissions "
        f"WHERE batch_id=%s AND effective ORDER BY station",
        (batch_id,),
    ).fetchall()


def insert_diagnostic(conn, batch_id, version, revision, vif_limit, stations, pooled,
                      result, actor_id):
    return conn.execute(
        f"""INSERT INTO aggregate_diagnostics(id,batch_id,version,revision,vif_limit,
            stations,pooled,result,created_by)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING {DIAGNOSTIC_SUMMARY}""",
        (uuid4(), batch_id, version, revision, vif_limit, Jsonb(stations), Jsonb(pooled),
         Jsonb(result), actor_id),
    ).fetchone()


def diagnostic_by_id(conn, diagnostic_id, lock=False):
    suffix = " FOR UPDATE" if lock else ""
    return conn.execute(
        f"SELECT {DIAGNOSTIC_SUMMARY} FROM aggregate_diagnostics WHERE id=%s{suffix}",
        (diagnostic_id,),
    ).fetchone()


def diagnostic_by_version(conn, batch_id, version):
    return conn.execute(
        f"SELECT {DIAGNOSTIC_SUMMARY} FROM aggregate_diagnostics "
        f"WHERE batch_id=%s AND version=%s", (batch_id, version),
    ).fetchone()


def next_diagnostic_version(conn, batch_id):
    return conn.execute(
        "SELECT COALESCE(max(version), 0) + 1 AS version FROM aggregate_diagnostics "
        "WHERE batch_id=%s", (batch_id,),
    ).fetchone()["version"]


def latest_diagnostic(conn, batch_id):
    return conn.execute(
        f"SELECT {DIAGNOSTIC_SUMMARY} FROM aggregate_diagnostics WHERE batch_id=%s "
        f"ORDER BY version DESC LIMIT 1", (batch_id,),
    ).fetchone()


def diagnostics(conn, batch_id, limit, offset):
    return conn.execute(
        f"SELECT {DIAGNOSTIC_SUMMARY} FROM aggregate_diagnostics WHERE batch_id=%s "
        f"ORDER BY version DESC LIMIT %s OFFSET %s",
        (batch_id, limit, offset),
    ).fetchall()


def record_verdict(conn, diagnostic_id, verdict, note, actor_id):
    return conn.execute(
        f"""UPDATE aggregate_diagnostics SET verification=%s, note=%s, verified_by=%s,
            verified_at=now() WHERE id=%s AND verification IS NULL
        RETURNING {DIAGNOSTIC_SUMMARY}""",
        (verdict, note, actor_id, diagnostic_id),
    ).fetchone()


def approved_recompute(conn, batch_id, diagnostic_id):
    """Latest diagnostic issued after ``diagnostic_id`` that a reviewer approved."""
    return conn.execute(
        f"""SELECT {DIAGNOSTIC_SUMMARY} FROM aggregate_diagnostics
        WHERE batch_id=%s AND verification='approve'
          AND version > (SELECT version FROM aggregate_diagnostics WHERE id=%s)
        ORDER BY version DESC LIMIT 1""",
        (batch_id, diagnostic_id),
    ).fetchone()


def insert_model(conn, name, batch_id, actor_id):
    return conn.execute(
        f"""INSERT INTO loss_models(id,name,batch_id,created_by) VALUES (%s,%s,%s,%s)
        ON CONFLICT(name) DO NOTHING RETURNING {MODEL_SUMMARY}""",
        (uuid4(), name, batch_id, actor_id),
    ).fetchone()


def model_by_id(conn, model_id, lock=False):
    suffix = " FOR UPDATE" if lock else ""
    return conn.execute(
        f"SELECT {MODEL_SUMMARY} FROM loss_models WHERE id=%s{suffix}", (model_id,),
    ).fetchone()


def model_by_name(conn, name):
    return conn.execute(
        f"SELECT {MODEL_SUMMARY} FROM loss_models WHERE name=%s", (name,),
    ).fetchone()


def latest_models(conn, limit, offset):
    return conn.execute(
        f"SELECT {MODEL_SUMMARY} FROM loss_models ORDER BY created_at DESC, id DESC "
        f"LIMIT %s OFFSET %s", (limit, offset),
    ).fetchall()


def live_combination(conn, model_id, lock=False):
    suffix = " FOR UPDATE" if lock else ""
    return conn.execute(
        f"SELECT {COMBINATION_SUMMARY} FROM loss_combinations WHERE model_id=%s "
        f"AND state IN ('serving','suspended'){suffix}", (model_id,),
    ).fetchone()


def insert_combination(conn, model_id, diagnostic_id, channels, state, note,
                       decided_by, actor_id):
    return conn.execute(
        f"""INSERT INTO loss_combinations(id,model_id,diagnostic_id,channels,state,note,
            decided_by,decided_at,created_by)
        VALUES (%s,%s,%s,%s,%s,%s,%s,CASE WHEN %s THEN now() END,%s)
        RETURNING {COMBINATION_SUMMARY}""",
        (uuid4(), model_id, diagnostic_id, Jsonb(channels), state, note,
         decided_by, decided_by is not None, actor_id),
    ).fetchone()


def retire_live(conn, model_id, decided_by):
    conn.execute(
        "UPDATE loss_combinations SET state='retired', decided_by=%s, decided_at=now() "
        "WHERE model_id=%s AND state IN ('serving','suspended')",
        (decided_by, model_id),
    )


def set_state(conn, combination_id, state, note, decided_by):
    return conn.execute(
        f"""UPDATE loss_combinations SET state=%s, note=%s, decided_by=%s, decided_at=now()
        WHERE id=%s RETURNING {COMBINATION_SUMMARY}""",
        (state, note, decided_by, combination_id),
    ).fetchone()


def reconnect(conn, combination_id, diagnostic_id, note, decided_by):
    return conn.execute(
        f"""UPDATE loss_combinations SET state='serving', diagnostic_id=%s, note=%s,
            decided_by=%s, decided_at=now() WHERE id=%s AND state='suspended'
        RETURNING {COMBINATION_SUMMARY}""",
        (diagnostic_id, note, decided_by, combination_id),
    ).fetchone()


def combination_rows(conn, model_id, limit, offset):
    return conn.execute(
        f"SELECT {COMBINATION_SUMMARY} FROM loss_combinations WHERE model_id=%s "
        f"ORDER BY created_at DESC, id DESC LIMIT %s OFFSET %s",
        (model_id, limit, offset),
    ).fetchall()


def fetch_by_key(conn, model_id, key):
    return conn.execute(
        f"SELECT {FETCH_SUMMARY} FROM loss_fetches WHERE model_id=%s AND request_key=%s",
        (model_id, key),
    ).fetchone()


def insert_fetch(conn, model_id, combination_id, batch_id, revision, station_versions,
                 result, key, actor_id):
    return conn.execute(
        f"""INSERT INTO loss_fetches(id,model_id,combination_id,batch_id,revision,
            station_versions,result,request_key,created_by)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING {FETCH_SUMMARY}""",
        (uuid4(), model_id, combination_id, batch_id, revision, Jsonb(station_versions),
         Jsonb(result), key, actor_id),
    ).fetchone()


def fetch_rows(conn, model_id, limit, offset):
    return conn.execute(
        f"SELECT {FETCH_SUMMARY} FROM loss_fetches WHERE model_id=%s "
        f"ORDER BY created_at DESC, id DESC LIMIT %s OFFSET %s",
        (model_id, limit, offset),
    ).fetchall()
