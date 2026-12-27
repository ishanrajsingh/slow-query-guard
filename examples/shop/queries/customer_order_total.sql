-- slowguard: today_ms=0.064 limit_ms=60 customer=orders.customer_id
SELECT sum(total) FROM orders WHERE customer_id = :customer;
