PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS supermarkets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    slug TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    website TEXT NOT NULL,
    city TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE TABLE IF NOT EXISTS stores (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    supermarket_id INTEGER NOT NULL,
    name TEXT NOT NULL,
    city TEXT NOT NULL,
    region_key TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    FOREIGN KEY (supermarket_id) REFERENCES supermarkets(id) ON DELETE CASCADE,
    UNIQUE (supermarket_id, region_key)
);

CREATE TABLE IF NOT EXISTS categories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    slug TEXT NOT NULL UNIQUE
);

CREATE TABLE IF NOT EXISTS products (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    supermarket_id INTEGER NOT NULL,
    external_id TEXT,
    sku_id TEXT,
    ean TEXT,
    name TEXT NOT NULL,
    description TEXT,
    brand TEXT,
    unit TEXT NOT NULL DEFAULT 'un',
    base_unit TEXT CHECK (base_unit IN ('kg', 'l', 'un')),
    base_quantity REAL CHECK (base_quantity IS NULL OR base_quantity > 0),
    image_url TEXT,
    category_id INTEGER,
    dedup_key TEXT NOT NULL,
    enrichment_status TEXT NOT NULL DEFAULT 'pending'
        CHECK (enrichment_status IN ('pending', 'matched', 'not_found', 'ambiguous', 'skipped')),
    enriched_at TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    FOREIGN KEY (supermarket_id) REFERENCES supermarkets(id) ON DELETE CASCADE,
    FOREIGN KEY (category_id) REFERENCES categories(id) ON DELETE SET NULL,
    UNIQUE (supermarket_id, dedup_key)
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_products_supermarket_external_id
    ON products (supermarket_id, external_id)
    WHERE external_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_products_name ON products (name);
CREATE INDEX IF NOT EXISTS idx_products_category_id ON products (category_id);
CREATE INDEX IF NOT EXISTS idx_products_ean
    ON products (ean)
    WHERE ean IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_products_active_enrichment
    ON products (supermarket_id, enrichment_status)
    WHERE ean IS NULL;

CREATE TABLE IF NOT EXISTS offers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    product_id INTEGER NOT NULL,
    store_id INTEGER,
    channel TEXT NOT NULL DEFAULT 'online' CHECK (channel IN ('online', 'physical')),
    campaign_key TEXT,
    store_scope TEXT NOT NULL DEFAULT 'specific' CHECK (store_scope IN ('all', 'specific', 'unknown')),
    current_price REAL NOT NULL CHECK (current_price > 0),
    previous_price REAL CHECK (previous_price IS NULL OR previous_price >= current_price),
    club_price REAL CHECK (club_price IS NULL OR (club_price > 0 AND club_price < current_price)),
    club_type TEXT,
    requires_membership INTEGER NOT NULL DEFAULT 0 CHECK (requires_membership IN (0, 1)),
    min_quantity INTEGER NOT NULL DEFAULT 1 CHECK (min_quantity >= 1),
    combo_unit_price REAL CHECK (combo_unit_price IS NULL OR combo_unit_price > 0),
    limit_per_customer TEXT,
    discount_pct REAL CHECK (discount_pct IS NULL OR (discount_pct >= 0 AND discount_pct <= 100)),
    valid_from TEXT,
    valid_until TEXT,
    campaign_tags TEXT NOT NULL DEFAULT '[]',
    confidence REAL CHECK (confidence IS NULL OR (confidence >= 0 AND confidence <= 1)),
    needs_review INTEGER NOT NULL DEFAULT 0 CHECK (needs_review IN (0, 1)),
    review_reason TEXT,
    is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
    source_url TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    collected_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    FOREIGN KEY (product_id) REFERENCES products(id) ON DELETE CASCADE,
    FOREIGN KEY (store_id) REFERENCES stores(id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_offers_product_active ON offers (product_id, is_active);
CREATE INDEX IF NOT EXISTS idx_offers_active_pricing
    ON offers (product_id, channel, requires_membership, current_price, club_price)
    WHERE is_active = 1;
CREATE INDEX IF NOT EXISTS idx_offers_current_price ON offers (current_price);
CREATE INDEX IF NOT EXISTS idx_offers_is_active ON offers (is_active);
CREATE INDEX IF NOT EXISTS idx_offers_channel_campaign_active
    ON offers (channel, campaign_key, is_active);
CREATE INDEX IF NOT EXISTS idx_offers_needs_review
    ON offers (needs_review)
    WHERE needs_review = 1;

CREATE TABLE IF NOT EXISTS offer_stores (
    offer_id INTEGER NOT NULL,
    store_id INTEGER NOT NULL,
    PRIMARY KEY (offer_id, store_id),
    FOREIGN KEY (offer_id) REFERENCES offers(id) ON DELETE CASCADE,
    FOREIGN KEY (store_id) REFERENCES stores(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_offer_stores_store_id ON offer_stores (store_id);

CREATE TABLE IF NOT EXISTS price_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    product_id INTEGER NOT NULL,
    store_id INTEGER,
    channel TEXT NOT NULL DEFAULT 'online' CHECK (channel IN ('online', 'physical')),
    current_price REAL NOT NULL,
    previous_price REAL,
    club_price REAL,
    requires_membership INTEGER NOT NULL DEFAULT 0 CHECK (requires_membership IN (0, 1)),
    collected_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    FOREIGN KEY (product_id) REFERENCES products(id) ON DELETE CASCADE,
    FOREIGN KEY (store_id) REFERENCES stores(id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_price_history_product ON price_history (product_id, collected_at DESC);

CREATE TABLE IF NOT EXISTS scrape_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    supermarket_id INTEGER NOT NULL,
    store_id INTEGER,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    status TEXT NOT NULL CHECK (status IN ('running', 'success', 'partial', 'failed')),
    items_found INTEGER NOT NULL DEFAULT 0,
    items_new INTEGER NOT NULL DEFAULT 0,
    items_updated INTEGER NOT NULL DEFAULT 0,
    error TEXT,
    FOREIGN KEY (supermarket_id) REFERENCES supermarkets(id) ON DELETE CASCADE,
    FOREIGN KEY (store_id) REFERENCES stores(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS scrape_extractions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    scrape_run_id INTEGER NOT NULL,
    supermarket_id INTEGER NOT NULL,
    store_id INTEGER,
    channel TEXT NOT NULL DEFAULT 'online' CHECK (channel IN ('online', 'physical')),
    campaign_key TEXT,
    extraction_type TEXT NOT NULL,
    source_url TEXT NOT NULL,
    file_path TEXT,
    file_size_bytes INTEGER,
    page_number INTEGER,
    band_index INTEGER,
    http_status INTEGER,
    payload_sha256 TEXT NOT NULL,
    model_name TEXT,
    prompt_version TEXT,
    parser_version TEXT,
    status TEXT NOT NULL DEFAULT 'success' CHECK (status IN ('pending', 'success', 'failed')),
    error TEXT,
    html_valid_until TEXT,
    pdf_valid_from TEXT,
    pdf_valid_until TEXT,
    raw_payload TEXT NOT NULL,
    extracted_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    FOREIGN KEY (scrape_run_id) REFERENCES scrape_runs(id) ON DELETE CASCADE,
    FOREIGN KEY (supermarket_id) REFERENCES supermarkets(id) ON DELETE CASCADE,
    FOREIGN KEY (store_id) REFERENCES stores(id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_scrape_extractions_cache
    ON scrape_extractions (
        supermarket_id,
        extraction_type,
        payload_sha256,
        model_name,
        prompt_version,
        parser_version,
        page_number,
        band_index
    );

CREATE INDEX IF NOT EXISTS idx_scrape_extractions_run
    ON scrape_extractions (scrape_run_id);

CREATE TABLE IF NOT EXISTS product_normalizations (
    product_id INTEGER PRIMARY KEY,
    source_hash TEXT NOT NULL,
    canonical_item TEXT NOT NULL,
    canonical_label TEXT NOT NULL,
    canonical_brand TEXT,
    canonical_variant TEXT,
    canonical_category TEXT,
    base_unit TEXT CHECK (base_unit IN ('kg', 'l', 'un')),
    base_quantity REAL CHECK (base_quantity IS NULL OR base_quantity > 0),
    confidence REAL NOT NULL DEFAULT 1.0 CHECK (confidence >= 0 AND confidence <= 1),
    model_name TEXT,
    prompt_version TEXT,
    normalized_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    FOREIGN KEY (product_id) REFERENCES products(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_product_normalizations_item
    ON product_normalizations (canonical_item, base_unit);

CREATE INDEX IF NOT EXISTS idx_product_normalizations_brand_item
    ON product_normalizations (canonical_brand, canonical_item, base_unit);

CREATE TABLE IF NOT EXISTS catalog_reference (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    supermarket_slug TEXT NOT NULL,
    external_id TEXT,
    ean TEXT,
    name TEXT NOT NULL,
    brand TEXT,
    unit TEXT NOT NULL DEFAULT 'un',
    base_unit TEXT CHECK (base_unit IN ('kg', 'l', 'un')),
    base_quantity REAL CHECK (base_quantity IS NULL OR base_quantity > 0),
    image_url TEXT,
    product_url TEXT,
    category_path TEXT,
    dedup_key TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'site_extract',
    imported_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    UNIQUE (supermarket_slug, dedup_key)
);

CREATE INDEX IF NOT EXISTS idx_catalog_reference_ean
    ON catalog_reference (ean)
    WHERE ean IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_catalog_reference_measure
    ON catalog_reference (supermarket_slug, base_unit, base_quantity);

CREATE INDEX IF NOT EXISTS idx_catalog_reference_product_url
    ON catalog_reference (supermarket_slug, product_url)
    WHERE product_url IS NOT NULL;
