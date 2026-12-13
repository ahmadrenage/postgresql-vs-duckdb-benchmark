-- The primary key already supplies an ART index on det_id.
CREATE INDEX idx_det_image ON detections (image_id);
