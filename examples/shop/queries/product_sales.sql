-- slowguard: today_ms=66 limit_ms=150 product=items.product_id
SELECT sum(qty) FROM items WHERE product_id = :product;
