-- Q3. Aggregates by run, model and class
SELECT run_id, model, class_name,
       count(*)                                  AS n,
       avg(confidence)                           AS avg_conf,
       count(*) FILTER (WHERE confidence >= 0.5) AS n_conf50
FROM detections
GROUP BY run_id, model, class_name
ORDER BY run_id, class_name;
