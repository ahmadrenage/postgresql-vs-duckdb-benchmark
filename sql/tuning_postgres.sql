-- "Tuned" PostgreSQL: three secondary B-tree indexes added after loading.
CREATE INDEX idx_det_image      ON detections (image_id);
CREATE INDEX idx_det_class_conf ON detections (class_name, confidence);
CREATE INDEX idx_det_time       ON detections (detected_at);
ANALYZE detections;
