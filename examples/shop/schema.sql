CREATE TABLE customers (
    id int PRIMARY KEY,
    region text,
    created_at timestamptz
);

CREATE TABLE orders (
    id int PRIMARY KEY,
    customer_id int REFERENCES customers,
    status text,
    total numeric(10, 2),
    created_at timestamptz,
    note text
);

CREATE TABLE items (
    id int PRIMARY KEY,
    order_id int REFERENCES orders,
    product_id int,
    qty int
);

CREATE INDEX orders_customer ON orders (customer_id);
CREATE INDEX orders_created ON orders (created_at);
CREATE INDEX items_order ON items (order_id);
