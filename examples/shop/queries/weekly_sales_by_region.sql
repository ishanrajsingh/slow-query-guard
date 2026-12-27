-- slowguard: today_ms=13 limit_ms=100
SELECT region, sum(total)
FROM orders o JOIN customers c ON c.id = o.customer_id
WHERE o.created_at > now() - interval '7 days'
GROUP BY region;
