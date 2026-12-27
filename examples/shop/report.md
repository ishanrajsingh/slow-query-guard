## Slow Query Guard: No query is likely to be too slow within 90 days

| Query | Who | Time now | Limit | Likely slow | Range | Why | Suggested fix |
|---|---|---|---|---|---|---|---|
| product_sales | typical (product = 251) | 66 ms | 150 ms | **21 May 2027** | 3 May 2027 to 23 Nov 2027 | it reads all of items | `CREATE INDEX CONCURRENTLY ON items (product_id);` (should last at least until about 5 Feb 2028) |
| large_orders | everyone | 68 ms | 200 ms | **6 Jul 2027** | 11 Jun 2027 to 30 May 2028 | it reads all of orders | `CREATE INDEX CONCURRENTLY ON orders (total);` (should last over 2 years) |
| weekly_sales_by_region | everyone | 13 ms | 100 ms | **5 Jan 2028** | 18 Nov 2027 to after 2 years | it reads more rows as the data grows | no single index helps enough |
| customer_order_total | largest (customer = 1) | 3.81 ms | 60 ms | **8 Feb 2028** | 19 Sep 2027 to after 2 years | it reads more rows as the data grows | no single index helps enough |

4 other checks stay under the limit for 2 years.
