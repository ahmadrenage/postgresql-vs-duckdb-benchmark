-- B3. Selective read: detections within a one-minute window
SELECT det_id, class_name, confidence
FROM detections
WHERE detected_at >= TIMESTAMP '@M_FROM@'
  AND detected_at <  TIMESTAMP '@M_TO@';
