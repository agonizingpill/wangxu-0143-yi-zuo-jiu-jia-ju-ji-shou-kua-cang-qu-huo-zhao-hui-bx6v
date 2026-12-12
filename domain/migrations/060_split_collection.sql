ALTER TABLE collection_permits
    ADD COLUMN kind TEXT NOT NULL DEFAULT 'whole' CHECK(kind IN ('whole','split'));
ALTER TABLE collection_permits
    ADD COLUMN batch TEXT;
CREATE TABLE collection_boxes (
    box TEXT PRIMARY KEY CHECK(length(box) BETWEEN 1 AND 80),
    batch TEXT NOT NULL,
    padded INTEGER NOT NULL CHECK(padded IN (0,1)),
    opened INTEGER NOT NULL DEFAULT 0 CHECK(opened IN (0,1)),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX boxes_by_batch ON collection_boxes(batch);
CREATE TABLE collection_doors (
    door TEXT PRIMARY KEY,
    batch TEXT NOT NULL,
    box TEXT NOT NULL REFERENCES collection_boxes(box),
    lot TEXT NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('glass','wood')),
    status TEXT NOT NULL DEFAULT 'packed' CHECK(status IN ('packed','retained','delivered')),
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX doors_by_box ON collection_doors(box);
CREATE INDEX doors_by_lot ON collection_doors(lot, batch);
