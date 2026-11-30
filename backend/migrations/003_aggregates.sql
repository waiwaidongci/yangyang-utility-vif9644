-- Station aggregates: each station submits only sufficient statistics for one
-- batch (sample count, column sums and the cross-product matrix). The loss
-- group pools the highest version from every station and applies the project's
-- original VIF rule. No raw readings are stored here.
CREATE TABLE aggregate_batches (
    id uuid PRIMARY KEY,
    name text NOT NULL UNIQUE,
    vif_limit double precision NOT NULL CHECK (vif_limit BETWEEN 2 AND 15),
    revision integer NOT NULL DEFAULT 0 CHECK (revision >= 0),
    created_by uuid REFERENCES users(id),
    created_at timestamptz NOT NULL DEFAULT now()
);

-- Every (batch, station, version) is immutable. Only the highest version per
-- station is effective; an older late correction is kept for audit but left
-- non-effective, so it never doubles into the pooled totals. A repeated
-- request key returns the stored row instead of counting again.
CREATE TABLE station_submissions (
    id uuid PRIMARY KEY,
    batch_id uuid NOT NULL REFERENCES aggregate_batches(id),
    station text NOT NULL,
    version integer NOT NULL CHECK (version >= 1),
    count integer NOT NULL CHECK (count >= 1),
    sums jsonb NOT NULL CHECK (jsonb_typeof(sums) = 'array'),
    cross_products jsonb NOT NULL CHECK (jsonb_typeof(cross_products) = 'array'),
    payload_sha256 char(64) NOT NULL,
    effective boolean NOT NULL DEFAULT false,
    request_key text,
    created_by uuid NOT NULL REFERENCES users(id),
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (batch_id, station, version),
    UNIQUE (batch_id, station, request_key)
);
CREATE UNIQUE INDEX station_submissions_one_effective
    ON station_submissions (batch_id, station) WHERE effective;
CREATE INDEX station_submissions_batch
    ON station_submissions (batch_id, station, version DESC);

-- An issued diagnostic is frozen: the pooled sufficient statistics and the
-- full algorithm result stay readable verbatim even after later corrections.
-- Verification marks whether the gate was accepted. A recompute approved this
-- way may reconnect a suspended loss combination.
CREATE TABLE aggregate_diagnostics (
    id uuid PRIMARY KEY,
    batch_id uuid NOT NULL REFERENCES aggregate_batches(id),
    version integer NOT NULL CHECK (version >= 1),
    revision integer NOT NULL CHECK (revision >= 0),
    vif_limit double precision NOT NULL CHECK (vif_limit BETWEEN 2 AND 15),
    stations jsonb NOT NULL CHECK (jsonb_typeof(stations) = 'array'),
    pooled jsonb NOT NULL CHECK (jsonb_typeof(pooled) = 'object'),
    result jsonb NOT NULL CHECK (jsonb_typeof(result) = 'object'),
    verification text CHECK (verification IN ('approve','reject')),
    note text,
    verified_by uuid REFERENCES users(id),
    verified_at timestamptz,
    created_by uuid REFERENCES users(id),
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (batch_id, version),
    CHECK ((verification IS NULL) = (verified_by IS NULL AND verified_at IS NULL))
);
CREATE INDEX aggregate_diagnostics_batch
    ON aggregate_diagnostics (batch_id, version DESC);

-- A loss model consumes a fixed channel combination from one batch. After a
-- correction the combination keeps serving while every column it uses is still
-- retained; one missing column suspends it until a recompute is approved.
CREATE TABLE loss_models (
    id uuid PRIMARY KEY,
    name text NOT NULL UNIQUE,
    batch_id uuid NOT NULL REFERENCES aggregate_batches(id),
    created_by uuid NOT NULL REFERENCES users(id),
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE loss_combinations (
    id uuid PRIMARY KEY,
    model_id uuid NOT NULL REFERENCES loss_models(id),
    diagnostic_id uuid NOT NULL REFERENCES aggregate_diagnostics(id),
    channels jsonb NOT NULL CHECK (jsonb_typeof(channels) = 'array'),
    state text NOT NULL CHECK (state IN ('serving','suspended','retired')),
    note text,
    decided_by uuid REFERENCES users(id),
    decided_at timestamptz,
    created_by uuid NOT NULL REFERENCES users(id),
    created_at timestamptz NOT NULL DEFAULT now(),
    CHECK ((decided_by IS NULL) = (decided_at IS NULL))
);
-- At most one live (serving or suspended) combination per model.
CREATE UNIQUE INDEX loss_combinations_live
    ON loss_combinations (model_id) WHERE state IN ('serving','suspended');
CREATE INDEX loss_combinations_model
    ON loss_combinations (model_id, created_at DESC);

-- One row per confirmed fetch. It freezes which batch revision and which
-- station versions were effective before the confirmation, so a concurrent
-- correction cannot retroactively change what was handed over. A repeated
-- request key replays the stored receipt instead of fetching again.
CREATE TABLE loss_fetches (
    id uuid PRIMARY KEY,
    model_id uuid NOT NULL REFERENCES loss_models(id),
    combination_id uuid NOT NULL REFERENCES loss_combinations(id),
    batch_id uuid NOT NULL REFERENCES aggregate_batches(id),
    revision integer NOT NULL,
    station_versions jsonb NOT NULL CHECK (jsonb_typeof(station_versions) = 'array'),
    result jsonb NOT NULL CHECK (jsonb_typeof(result) = 'object'),
    request_key text,
    created_by uuid NOT NULL REFERENCES users(id),
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX loss_fetches_request
    ON loss_fetches (model_id, request_key) WHERE request_key IS NOT NULL;
CREATE INDEX loss_fetches_model
    ON loss_fetches (model_id, created_at DESC);
