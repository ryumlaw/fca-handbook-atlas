-- FCA Handbook database (SQLite). Applied on every connect; everything is idempotent.
-- Node ids use the same form as the links in the source data, so edges join without translation.

CREATE TABLE IF NOT EXISTS handbook_node (
    node_id        TEXT PRIMARY KEY,   -- entityId: 'hls', 'prin', 'prin1', 'prin1s1'
    kind           TEXT NOT NULL,      -- block | sourcebook | chapter | section (or other tree type)
    label          TEXT,               -- full name, e.g. 'PRIN 1 Introduction'
    contains       TEXT,               -- citation prefix, e.g. 'PRIN 1'
    parent_id      TEXT,
    sort_order     INTEGER,            -- position among siblings
    depth          INTEGER,
    last_modified  TEXT,               -- tree lastmodifieddate
    sourcebook_id  TEXT,
    chapter_id     TEXT
);
CREATE INDEX IF NOT EXISTS handbook_node_parent  ON handbook_node(parent_id);
CREATE INDEX IF NOT EXISTS handbook_node_chapter ON handbook_node(chapter_id, kind);

CREATE TABLE IF NOT EXISTS provision (
    node_id         TEXT PRIMARY KEY,  -- '{chapter}/{section}#{ProvisionId}' or '{chapter}#{ProvisionId}'
    chapter_id      TEXT NOT NULL,
    section_id      TEXT,              -- NULL when the section could not be matched in the tree
    provision_id    TEXT NOT NULL,     -- 'p1' (unique within the chapter)
    name            TEXT,              -- 'PRIN 1.1.1'
    type            TEXT,              -- 'Guidance' | 'Rules' | ...
    effective_date  TEXT,
    subsection      TEXT,
    content_html    TEXT
);
CREATE INDEX IF NOT EXISTS provision_chapter ON provision(chapter_id, provision_id);
CREATE INDEX IF NOT EXISTS provision_section ON provision(section_id);

CREATE TABLE IF NOT EXISTS term (
    node_id          TEXT PRIMARY KEY, -- TermId, e.g. 'G2759'
    term             TEXT,
    definition_html  TEXT
);

CREATE TABLE IF NOT EXISTS document (
    node_id   TEXT PRIMARY KEY,        -- 'doc:' + normalised link
    doc_type  TEXT,                    -- metaData Tag, or 'Link' for hrefs found in HTML
    name      TEXT,
    url       TEXT
);

-- No foreign keys: targets may arrive in a later wave. See the broken_links view.
CREATE TABLE IF NOT EXISTS edge (
    src_id       TEXT NOT NULL,
    src_kind     TEXT NOT NULL,
    dst_id       TEXT NOT NULL,
    dst_kind     TEXT NOT NULL,
    dst_chapter  TEXT,                 -- chapter that holds the target (handbook links)
    rel          TEXT NOT NULL,        -- CONTAINS | USES_TERM | USED_IN | CROSS_REFS | DEFINED_USING | RELATED_TO
                                       -- | MADE_BY | CONSULTED_IN | POLICY | EXTERNAL | FEEDBACK | OTHER
    raw_link     TEXT,
    unit_id      TEXT NOT NULL,        -- source_unit that produced the edge (replaced with it)
    PRIMARY KEY (src_id, dst_id, rel)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS edge_dst  ON edge(dst_id);
CREATE INDEX IF NOT EXISTS edge_unit ON edge(unit_id);

-- One row per unit of work: 'tree', 'glossary', 'chapter:{entityId}'.
CREATE TABLE IF NOT EXISTS source_unit (
    unit_id             TEXT PRIMARY KEY,
    kind                TEXT NOT NULL,   -- tree | glossary | chapter
    sourcebook_id       TEXT,
    chapter_id          TEXT,
    file_path           TEXT,            -- relative to the project root
    seq                 INTEGER,         -- handbook order (chapters)
    tree_last_modified  TEXT,            -- chapter lastmodifieddate from the latest loaded tree
    fetched_at          TEXT,            -- ISO timestamp of the raw file
    file_hash           TEXT,            -- sha256 of the raw file
    loaded_hash         TEXT,            -- file_hash at the last successful load
    loaded_at           TEXT,
    status              TEXT NOT NULL DEFAULT 'pending',
                                         -- pending | fetched | loaded | fetch_error | load_error | removed
    error               TEXT
);

CREATE VIRTUAL TABLE IF NOT EXISTS text_fts USING fts5(
    node_id UNINDEXED, kind UNINDEXED, unit_id UNINDEXED, title, body,
    tokenize = 'porter unicode61'
);

-- Views are recreated on every connect so that changes here take effect.
DROP VIEW IF EXISTS stale_chapters;
CREATE VIEW stale_chapters AS
    SELECT * FROM source_unit
    WHERE kind = 'chapter' AND status <> 'removed'
      AND fetched_at IS NOT NULL AND tree_last_modified IS NOT NULL
      AND tree_last_modified > substr(fetched_at, 1, 10);

DROP VIEW IF EXISTS broken_links;
CREATE VIEW broken_links AS
    SELECT e.*,
        CASE
            WHEN e.dst_kind = 'unknown' THEN 'not understood'
            WHEN e.dst_kind = 'provision' AND COALESCE(
                (SELECT status FROM source_unit u WHERE u.unit_id = 'chapter:' || e.dst_chapter), '') <> 'loaded'
                THEN 'not fetched yet'
            WHEN e.dst_kind = 'term' AND COALESCE(
                (SELECT status FROM source_unit u WHERE u.unit_id = 'glossary'), '') <> 'loaded'
                THEN 'not fetched yet'
            WHEN e.dst_kind NOT IN ('provision', 'term', 'document') AND COALESCE(
                (SELECT status FROM source_unit u WHERE u.unit_id = 'tree'), '') <> 'loaded'
                THEN 'not fetched yet'
            ELSE 'broken'
        END AS reason
    FROM edge e
    WHERE CASE
        WHEN e.dst_kind = 'term' THEN
            NOT EXISTS (SELECT 1 FROM term t WHERE t.node_id = e.dst_id)
        WHEN e.dst_kind = 'provision' THEN
            NOT EXISTS (SELECT 1 FROM provision p WHERE p.node_id = e.dst_id)
            -- also accept a link whose section part differs, as long as chapter + ProvisionId match
            AND NOT EXISTS (SELECT 1 FROM provision p
                            WHERE p.chapter_id = e.dst_chapter
                              AND p.provision_id = substr(e.dst_id, instr(e.dst_id, '#') + 1))
        WHEN e.dst_kind = 'document' THEN 0
        WHEN e.dst_kind = 'unknown' THEN 1
        ELSE  -- block | sourcebook | chapter | section | other tree kinds
            NOT EXISTS (SELECT 1 FROM handbook_node h WHERE h.node_id = e.dst_id)
    END;
