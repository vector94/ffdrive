-- Industrial knowledge graph: canonical entities (things), boundary-safe aliases, piece-to-entity mentions,
-- reference-counted undirected entity-pair links with per-piece grounded evidence, and curation audit history.

ALTER TABLE relations DROP CONSTRAINT IF EXISTS relations_kind_check;
ALTER TABLE relations ADD CONSTRAINT relations_kind_check
    CHECK (kind IN ('same_content', 'version_of', 'shares_slides', 'mentions', 'part_of', 'same_topic'));

ALTER TABLE pieces ADD COLUMN kg_extracted_at TIMESTAMPTZ;
CREATE INDEX pieces_kg_unextracted ON pieces (id) WHERE kg_extracted_at IS NULL;

CREATE TABLE things (
    id             BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    canonical_name TEXT NOT NULL UNIQUE,
    kind           TEXT NOT NULL CHECK (kind IN ('product', 'part', 'person', 'project', 'doc_code', 'topic')),
    number_lock    TEXT,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX things_kind ON things (kind);
CREATE INDEX things_number_lock ON things (number_lock) WHERE number_lock IS NOT NULL;

CREATE TABLE thing_aliases (
    alias_norm TEXT PRIMARY KEY,
    thing_id   BIGINT NOT NULL REFERENCES things(id) ON DELETE CASCADE,
    raw_alias  TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX thing_aliases_thing ON thing_aliases (thing_id);

CREATE TABLE piece_mentions (
    piece_id   BIGINT NOT NULL REFERENCES pieces(id) ON DELETE CASCADE,
    thing_id   BIGINT NOT NULL REFERENCES things(id) ON DELETE CASCADE,
    source     TEXT NOT NULL CHECK (source IN ('exact_code', 'alias_match', 'extracted')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (piece_id, thing_id)
);
CREATE INDEX piece_mentions_thing ON piece_mentions (thing_id);

CREATE TABLE thing_links (
    id                    BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    thing_a_id            BIGINT NOT NULL REFERENCES things(id) ON DELETE CASCADE,
    thing_b_id            BIGINT NOT NULL REFERENCES things(id) ON DELETE CASCADE,
    dominant_relation     TEXT NOT NULL
                          CHECK (dominant_relation IN ('has_part', 'depends_on', 'affects', 'owned_by', 'documented_in')),
    is_forward            BOOLEAN NOT NULL DEFAULT TRUE,
    state                 TEXT NOT NULL DEFAULT 'active' CHECK (state IN ('active', 'replaced', 'dormant')),
    curation              TEXT NOT NULL DEFAULT 'auto' CHECK (curation IN ('auto', 'confirmed', 'wrong')),
    active_evidence_count INTEGER NOT NULL DEFAULT 0 CHECK (active_evidence_count >= 0),
    weight                REAL NOT NULL DEFAULT 0.0 CHECK (weight >= 0.0 AND weight <= 1.0),
    created_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK (thing_a_id < thing_b_id),
    UNIQUE (thing_a_id, thing_b_id)
);
CREATE INDEX thing_links_state_a ON thing_links (state, thing_a_id);
CREATE INDEX thing_links_state_b ON thing_links (state, thing_b_id);

CREATE TABLE link_evidence (
    link_id        BIGINT NOT NULL REFERENCES thing_links(id) ON DELETE CASCADE,
    piece_id       BIGINT NOT NULL REFERENCES pieces(id) ON DELETE CASCADE,
    relation_kind  TEXT NOT NULL
                   CHECK (relation_kind IN ('has_part', 'depends_on', 'affects', 'owned_by', 'documented_in')),
    is_forward     BOOLEAN NOT NULL DEFAULT TRUE,
    confidence     REAL NOT NULL DEFAULT 1.0 CHECK (confidence > 0.0 AND confidence <= 1.0),
    evidence_quote TEXT,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (link_id, piece_id)
);
CREATE INDEX link_evidence_piece ON link_evidence (piece_id);

CREATE TABLE kg_audit_log (
    id         BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    actor      TEXT NOT NULL,
    action     TEXT NOT NULL
               CHECK (action IN ('mark_wrong', 'confirm_link', 'reset_link_auto',
                                 'merge_things', 'split_thing', 'version_replace', 'orphan_prune')),
    target_id  BIGINT,
    detail     JSONB NOT NULL DEFAULT '{}',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
