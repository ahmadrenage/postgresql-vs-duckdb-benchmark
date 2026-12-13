-- The baseline enforces the same detection ID primary key as PostgreSQL.
DROP TABLE IF EXISTS detections;

CREATE TABLE detections (
    det_id       BIGINT       PRIMARY KEY,
    run_id       INTEGER      NOT NULL,
    model        VARCHAR      NOT NULL,
    image_id     INTEGER      NOT NULL,
    image_name   VARCHAR      NOT NULL,
    class_id     SMALLINT     NOT NULL,
    class_name   VARCHAR      NOT NULL,
    confidence   REAL         NOT NULL,
    x            REAL         NOT NULL,
    y            REAL         NOT NULL,
    w            REAL         NOT NULL,
    h            REAL         NOT NULL,
    detected_at  TIMESTAMP    NOT NULL
);
