-- slowguard: today_ms=68 limit_ms=200
SELECT * FROM orders WHERE total > 4995 ORDER BY total DESC LIMIT 100;
