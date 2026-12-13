-- Q4. Selection by time: detections within one day, grouped by hour
SELECT date_trunc('hour', detected_at) AS hour,
       count(*)                        AS n,
       avg(confidence)                 AS avg_conf
FROM detections
WHERE detected_at >= TIMESTAMP '@T_FROM@'
  AND detected_at <  TIMESTAMP '@T_TO@'
GROUP BY date_trunc('hour', detected_at)
ORDER BY hour;
