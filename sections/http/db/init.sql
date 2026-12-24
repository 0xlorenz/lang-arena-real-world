-- lang-arena-real-world: HTTP section PostgreSQL schema & deterministic seed
-- ~128,420 rows across 7 normalized tables

CREATE TABLE categories (
    id          SERIAL PRIMARY KEY,
    slug        TEXT NOT NULL UNIQUE,
    name        TEXT NOT NULL,
    description TEXT NOT NULL
);

CREATE TABLE merchants (
    id          SERIAL PRIMARY KEY,
    name        TEXT NOT NULL,
    country     CHAR(2) NOT NULL,
    tier        TEXT NOT NULL,
    verified    BOOLEAN NOT NULL DEFAULT TRUE,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE products (
    id          SERIAL PRIMARY KEY,
    merchant_id INT NOT NULL REFERENCES merchants(id),
    category_id INT NOT NULL REFERENCES categories(id),
    sku         TEXT NOT NULL UNIQUE,
    name        TEXT NOT NULL,
    description TEXT NOT NULL,
    price_cents INT NOT NULL CHECK (price_cents > 0),
    stock       INT NOT NULL DEFAULT 0,
    active      BOOLEAN NOT NULL DEFAULT TRUE,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE customers (
    id          SERIAL PRIMARY KEY,
    email       TEXT NOT NULL UNIQUE,
    full_name   TEXT NOT NULL,
    country     CHAR(2) NOT NULL,
    segment     TEXT NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE orders (
    id          BIGSERIAL PRIMARY KEY,
    customer_id INT NOT NULL REFERENCES customers(id),
    status      TEXT NOT NULL,
    total_cents BIGINT NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE order_items (
    id               BIGSERIAL PRIMARY KEY,
    order_id         BIGINT NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
    product_id       INT NOT NULL REFERENCES products(id),
    quantity         INT NOT NULL CHECK (quantity > 0),
    unit_price_cents INT NOT NULL
);

CREATE TABLE reviews (
    id          BIGSERIAL PRIMARY KEY,
    product_id  INT NOT NULL REFERENCES products(id),
    customer_id INT NOT NULL REFERENCES customers(id),
    rating      SMALLINT NOT NULL CHECK (rating BETWEEN 1 AND 5),
    title       TEXT NOT NULL,
    body        TEXT NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Seed watermarks table so the harness can cleanly reset benchmark writes between entries
CREATE TABLE seed_watermarks (
    table_name TEXT PRIMARY KEY,
    max_id     BIGINT NOT NULL
);

-- 1. Categories (20)
INSERT INTO categories (slug, name, description) VALUES
    ('electronics',  'Electronics',       'Consumer electronics, adapters, monitors, and smart peripherals'),
    ('books',        'Books',             'Technical books, fiction, biographies, and reference volumes'),
    ('home-kitchen', 'Home & Kitchen',    'Cookware, appliances, organization, and home essentials'),
    ('sports',       'Sports & Outdoors', 'Fitness equipment, cycling, hiking, and team sports gear'),
    ('clothing',     'Clothing',          'Everyday apparel, outerwear, footwear, and technical fabrics'),
    ('toys',         'Toys & Games',      'Board games, puzzles, building kits, and educational toys'),
    ('automotive',   'Automotive',        'Maintenance parts, interior accessories, and diagnostic tools'),
    ('garden',       'Garden & Patio',    'Planters, irrigation, outdoor lighting, and landscaping tools'),
    ('music',        'Music & Studio',    'Instruments, MIDI controllers, studio monitors, and cables'),
    ('office',       'Office Supplies',   'Ergonomic desks, chairs, stationery, and productivity gear'),
    ('health',       'Health & Wellness', 'Monitors, recovery gear, hydration, and daily essentials'),
    ('beauty',       'Beauty & Care',     'Skincare, grooming kits, fragrances, and personal care'),
    ('pets',         'Pet Supplies',      'Nutrition, beds, carriers, and interactive pet accessories'),
    ('tools',        'Tools & Hardware',  'Power tools, precision drivers, fasteners, and shop gear'),
    ('grocery',      'Gourmet Grocery',   'Specialty coffee, teas, spices, and pantry staples'),
    ('gaming',       'Gaming',            'Controllers, mechanical keyboards, headsets, and accessories'),
    ('audio',        'Hi-Fi Audio',       'DACs, headphones, turntables, and acoustic treatment'),
    ('cameras',      'Cameras & Optics',  'Mirrorless lenses, tripods, lighting rigs, and storage'),
    ('watches',      'Watches',           'Mechanical, quartz, dive, and smart timepieces'),
    ('luggage',      'Travel & Luggage',  'Carry-on cases, backpacks, packing cubes, and travel adapters');

-- 2. Merchants (400)
INSERT INTO merchants (name, country, tier, verified, created_at)
SELECT
    'Merchant ' || i || ' ' || (ARRAY['Labs', 'Direct', 'Supply', 'Co', 'Works', 'Trading'])[1 + (i % 6)],
    (ARRAY['US', 'DE', 'GB', 'JP', 'NL', 'CA', 'FR', 'SE'])[1 + (i % 8)],
    (ARRAY['standard', 'pro', 'enterprise'])[1 + (i % 3)],
    (i % 10 <> 0),
    TIMESTAMPTZ '2024-01-01 00:00:00+00' + ((i % 365) || ' days')::INTERVAL
FROM generate_series(1, 400) AS s(i);

-- 3. Products (8,000 — 400 per category)
INSERT INTO products (merchant_id, category_id, sku, name, description, price_cents, stock, active, created_at)
SELECT
    1 + ((i * 7) % 400),
    1 + ((i - 1) % 20),
    'SKU-' || LPAD(i::TEXT, 6, '0'),
    CASE
        WHEN i = 1 THEN 'Pro <USB-C> & "HDMI" 4K Hub'
        ELSE (ARRAY['Apex', 'Nova', 'Core', 'Prime', 'Velo', 'Nord', 'Pulse', 'Zen'])[1 + (i % 8)]
             || ' ' ||
             (ARRAY['Series', 'Edition', 'Kit', 'Unit', 'Pack', 'Module', 'System', 'Pro'])[1 + ((i / 8) % 8)]
             || ' #' || i
    END,
    CASE
        WHEN i = 1 THEN 'Supports <script>alert(1)</script> safe-escape check & dual 4K@60Hz output.'
        ELSE 'Production-grade catalog item #' || i || ' engineered for daily reliability.'
    END,
    CASE WHEN i = 1 THEN 49999 ELSE 500 + ((i * 137) % 49500) END,
    (i * 13) % 250,
    CASE WHEN i = 1 THEN TRUE ELSE (i % 25 <> 0) END,
    TIMESTAMPTZ '2024-06-01 00:00:00+00' + ((i % 300) || ' days')::INTERVAL
FROM generate_series(1, 8000) AS s(i);

-- 4. Customers (4,000)
INSERT INTO customers (email, full_name, country, segment, created_at)
SELECT
    'customer' || i || '@example.test',
    (ARRAY['Alex', 'Jordan', 'Sam', 'Taylor', 'Morgan', 'Casey', 'Riley', 'Quinn'])[1 + (i % 8)]
        || ' ' ||
    (ARRAY['Vance', 'Mercer', 'Lindqvist', 'Tanaka', 'Bauer', 'Kowalski', 'Sato', 'Moreau'])[1 + ((i / 8) % 8)],
    (ARRAY['US', 'DE', 'GB', 'JP', 'NL', 'CA', 'FR', 'AU'])[1 + (i % 8)],
    (ARRAY['standard', 'plus', 'vip'])[1 + (i % 3)],
    TIMESTAMPTZ '2024-01-15 00:00:00+00' + ((i % 400) || ' days')::INTERVAL
FROM generate_series(1, 4000) AS s(i);

-- 5. Orders (24,000)
INSERT INTO orders (customer_id, status, total_cents, created_at)
SELECT
    1 + ((i * 11) % 4000),
    (ARRAY['delivered', 'delivered', 'delivered', 'shipped', 'confirmed', 'cancelled'])[1 + (i % 6)],
    0,
    TIMESTAMPTZ '2025-01-01 00:00:00+00' + ((i % 360) || ' days')::INTERVAL + ((i % 86400) || ' seconds')::INTERVAL
FROM generate_series(1, 24000) AS s(i);

-- 6. Order Items (72,000 — 3 per order, skewed slightly so rankings have interesting spread)
INSERT INTO order_items (order_id, product_id, quantity, unit_price_cents)
SELECT
    o_id,
    p.id,
    1 + ((o_id + slot) % 5),
    p.price_cents
FROM generate_series(1, 24000) AS o(o_id)
CROSS JOIN generate_series(0, 2) AS sl(slot)
JOIN products p ON p.id = 1 + (((o_id * 31 + slot * 997) % 8000));

-- Backfill accurate order totals
UPDATE orders o
SET total_cents = agg.total
FROM (
    SELECT order_id, SUM(quantity::BIGINT * unit_price_cents::BIGINT) AS total
    FROM order_items
    GROUP BY order_id
) agg
WHERE o.id = agg.order_id;

-- 7. Reviews (20,000)
INSERT INTO reviews (product_id, customer_id, rating, title, body, created_at)
SELECT
    1 + ((i * 17) % 8000),
    1 + ((i * 23) % 4000),
    1 + ((i * 3) % 5),
    (ARRAY['Solid build', 'Exceeded expectations', 'Good value', 'Decent quality', 'Highly recommended'])[1 + (i % 5)],
    'Verified customer feedback #' || i || ' covering performance, ergonomics, and durability.',
    TIMESTAMPTZ '2025-02-01 00:00:00+00' + ((i % 300) || ' days')::INTERVAL
FROM generate_series(1, 20000) AS s(i);

-- Record seed watermarks
INSERT INTO seed_watermarks (table_name, max_id) VALUES
    ('orders',      (SELECT COALESCE(MAX(id), 0) FROM orders)),
    ('order_items', (SELECT COALESCE(MAX(id), 0) FROM order_items)),
    ('reviews',     (SELECT COALESCE(MAX(id), 0) FROM reviews));

-- Production indexes
CREATE INDEX idx_products_cat_active_price      ON products (category_id, active, price_cents DESC, id ASC);
CREATE INDEX idx_products_cat_active_id         ON products (category_id, active, id ASC);
CREATE INDEX idx_products_merchant              ON products (merchant_id);
CREATE INDEX idx_orders_customer_created        ON orders (customer_id, created_at DESC, id DESC);
CREATE INDEX idx_orders_customer_status         ON orders (customer_id, status);
CREATE INDEX idx_order_items_product            ON order_items (product_id);
CREATE INDEX idx_order_items_order              ON order_items (order_id);
CREATE INDEX idx_reviews_product                ON reviews (product_id);

ANALYZE;
