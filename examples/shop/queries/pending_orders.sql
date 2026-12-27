-- slowguard: today_ms=0.048 limit_ms=50
SELECT * FROM orders WHERE status = 'pending' ORDER BY created_at LIMIT 50;
