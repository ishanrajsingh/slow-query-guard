-- slowguard: today_ms=0.055 limit_ms=50 customer=orders.customer_id
SELECT * FROM orders WHERE customer_id = :customer ORDER BY created_at DESC LIMIT 20;
