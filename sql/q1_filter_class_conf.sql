-- Q1. Filter by class and confidence
SELECT image_id, class_name, confidence, x, y, w, h
FROM detections
WHERE class_name = '@CLASS@'
  AND confidence >= CAST(@CONF@ AS REAL);
