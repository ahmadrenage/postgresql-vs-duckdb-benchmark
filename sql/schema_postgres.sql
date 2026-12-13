-- One flat table: one row = one detected box (detection).
-- Classic PostgreSQL setup: a primary key and no other indexes.
DROP TABLE IF EXISTS detections;

CREATE TABLE detections (
    det_id       BIGINT       PRIMARY KEY,
    run_id       INTEGER      NOT NULL,   -- model run number
    model        VARCHAR(16)  NOT NULL,   -- model name
    image_id     INTEGER      NOT NULL,
    image_name   VARCHAR(32)  NOT NULL,
    class_id     SMALLINT     NOT NULL,
    class_name   VARCHAR(32)  NOT NULL,
    confidence   REAL         NOT NULL,   -- model confidence, 0..1
    x            REAL         NOT NULL,   -- box: top-left corner, width, height
    y            REAL         NOT NULL,
    w            REAL         NOT NULL,
    h            REAL         NOT NULL,
    detected_at  TIMESTAMP    NOT NULL    -- time when the model processed the image
);
