-- B2. Selective read: every detection of one image (all runs)
SELECT det_id, run_id, class_name, confidence, x, y, w, h
FROM detections
WHERE image_id = @IMAGE@;
