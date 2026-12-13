-- Q2. Top-3 most confident detections per image (for one run)
SELECT image_id, class_name, confidence
FROM (
    SELECT image_id, class_name, confidence,
           row_number() OVER (PARTITION BY image_id ORDER BY confidence DESC, det_id) AS rn
    FROM detections
    WHERE run_id = @RUN@
) AS t
WHERE rn <= 3;
