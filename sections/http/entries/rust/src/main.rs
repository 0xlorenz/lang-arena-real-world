use std::cell::Cell;
use std::collections::HashMap;
use std::env;
use std::fs::File;
use std::io::BufReader;
use std::rc::Rc;
use std::sync::atomic::{AtomicU64, Ordering};

use askama::Template;
use deadpool_postgres::{Config, ManagerConfig, Pool, RecyclingMethod, Runtime};
use jsonwebtoken::{decode, Algorithm, DecodingKey, Validation};
use ntex::http::header::{HeaderName, HeaderValue};
use ntex::web::middleware::{from_fn, Compress, DefaultHeaders};
use ntex::web::{self, App, AppState, HttpRequest, HttpResponse, HttpServer};
use ntex::SharedCfg;
use rustls::ServerConfig as RustlsServerConfig;
use serde::{Deserialize, Serialize};
use tokio_postgres::types::ToSql;
use tokio_postgres::{Client, NoTls, Statement};

static REQ_COUNTER: AtomicU64 = AtomicU64::new(1);

const SQL_CATEGORY_BY_SLUG: &str =
    "SELECT id, slug, name, description FROM categories WHERE slug = $1";

const SQL_CATALOG_PRICE: &str = r#"
WITH matching AS (
    SELECT p.id, p.sku, p.name, p.price_cents, p.stock, p.merchant_id
    FROM products p
    WHERE p.category_id = $1
      AND p.active = TRUE
      AND p.price_cents >= $2
),
page_products AS (
    SELECT m_p.id, m_p.sku, m_p.name, m_p.price_cents, m_p.stock,
           mc.name AS merchant_name, mc.country AS merchant_country, mc.tier AS merchant_tier,
           (SELECT COUNT(*)::BIGINT FROM matching) AS total_products
    FROM matching m_p
    JOIN merchants mc ON mc.id = m_p.merchant_id
    ORDER BY m_p.price_cents DESC, m_p.id ASC
    LIMIT $3 OFFSET $4
)
SELECT pp.id, pp.sku, pp.name, pp.price_cents, pp.stock,
       pp.merchant_name, pp.merchant_country, pp.merchant_tier,
       COALESCE(s.units_sold, 0)::BIGINT AS units_sold,
       COALESCE(s.revenue_cents, 0)::BIGINT AS revenue_cents,
       COALESCE(s.order_count, 0)::BIGINT AS order_count,
       COALESCE(rv.avg_rating, 0.0)::DOUBLE PRECISION AS avg_rating,
       COALESCE(rv.review_count, 0)::BIGINT AS review_count,
       pp.total_products
FROM page_products pp
LEFT JOIN LATERAL (
    SELECT SUM(oi.quantity)::BIGINT AS units_sold,
           SUM(oi.quantity::BIGINT * oi.unit_price_cents::BIGINT)::BIGINT AS revenue_cents,
           COUNT(DISTINCT oi.order_id)::BIGINT AS order_count
    FROM order_items oi
    JOIN orders o ON o.id = oi.order_id
    WHERE oi.product_id = pp.id AND o.status <> 'cancelled'
) s ON TRUE
LEFT JOIN LATERAL (
    SELECT ROUND(AVG(r.rating)::numeric, 2)::DOUBLE PRECISION AS avg_rating,
           COUNT(*)::BIGINT AS review_count
    FROM reviews r
    WHERE r.product_id = pp.id
) rv ON TRUE
ORDER BY pp.price_cents DESC, pp.id ASC
"#;

const SQL_CATALOG_DEFAULT: &str = r#"
WITH matching AS (
    SELECT p.id, p.sku, p.name, p.price_cents, p.stock, p.merchant_id
    FROM products p
    WHERE p.category_id = $1
      AND p.active = TRUE
      AND p.price_cents >= $2
),
page_products AS (
    SELECT m_p.id, m_p.sku, m_p.name, m_p.price_cents, m_p.stock,
           mc.name AS merchant_name, mc.country AS merchant_country, mc.tier AS merchant_tier,
           (SELECT COUNT(*)::BIGINT FROM matching) AS total_products
    FROM matching m_p
    JOIN merchants mc ON mc.id = m_p.merchant_id
    ORDER BY m_p.id ASC
    LIMIT $3 OFFSET $4
)
SELECT pp.id, pp.sku, pp.name, pp.price_cents, pp.stock,
       pp.merchant_name, pp.merchant_country, pp.merchant_tier,
       COALESCE(s.units_sold, 0)::BIGINT AS units_sold,
       COALESCE(s.revenue_cents, 0)::BIGINT AS revenue_cents,
       COALESCE(s.order_count, 0)::BIGINT AS order_count,
       COALESCE(rv.avg_rating, 0.0)::DOUBLE PRECISION AS avg_rating,
       COALESCE(rv.review_count, 0)::BIGINT AS review_count,
       pp.total_products
FROM page_products pp
LEFT JOIN LATERAL (
    SELECT SUM(oi.quantity)::BIGINT AS units_sold,
           SUM(oi.quantity::BIGINT * oi.unit_price_cents::BIGINT)::BIGINT AS revenue_cents,
           COUNT(DISTINCT oi.order_id)::BIGINT AS order_count
    FROM order_items oi
    JOIN orders o ON o.id = oi.order_id
    WHERE oi.product_id = pp.id AND o.status <> 'cancelled'
) s ON TRUE
LEFT JOIN LATERAL (
    SELECT ROUND(AVG(r.rating)::numeric, 2)::DOUBLE PRECISION AS avg_rating,
           COUNT(*)::BIGINT AS review_count
    FROM reviews r
    WHERE r.product_id = pp.id
) rv ON TRUE
ORDER BY pp.id ASC
"#;

const SQL_CUSTOMER_BY_ID: &str =
    "SELECT id, email, full_name, country, segment FROM customers WHERE id = $1";

const SQL_ACCOUNT_ORDERS: &str = r#"
SELECT o.id, o.status, o.total_cents,
       COALESCE(items.item_count, 0)::BIGINT AS item_count,
       COALESCE(items.primary_product, '') AS primary_product,
       COALESCE(items.primary_merchant, '') AS primary_merchant
FROM orders o
LEFT JOIN LATERAL (
    SELECT SUM(oi.quantity)::BIGINT AS item_count,
           (ARRAY_AGG(p.name ORDER BY oi.id))[1] AS primary_product,
           (ARRAY_AGG(m.name ORDER BY oi.id))[1] AS primary_merchant
    FROM order_items oi
    JOIN products p ON p.id = oi.product_id
    JOIN merchants m ON m.id = p.merchant_id
    WHERE oi.order_id = o.id
) items ON TRUE
WHERE o.customer_id = $1
ORDER BY o.created_at DESC, o.id DESC
LIMIT $2
"#;

struct ReadSlot {
    client: Client,
    stmt_category: Statement,
    stmt_catalog_price: Statement,
    stmt_catalog_default: Statement,
    stmt_customer: Statement,
    stmt_account_orders: Statement,
}

struct WorkerState {
    tx_pool: Pool,
    read_slots: Vec<ReadSlot>,
    next_slot: Cell<usize>,
    jwt_key: DecodingKey,
    jwt_validation: Validation,
}

type St = AppState<Rc<WorkerState>>;

// --- Auth & DTOs ---

#[derive(Deserialize)]
struct JwtClaims {
    sub: String,
    #[allow(dead_code)]
    exp: usize,
}

#[derive(Serialize)]
struct ErrorBody<'a> {
    error: &'a str,
}

#[derive(Serialize)]
struct HealthResp<'a> {
    status: &'a str,
}

#[derive(Deserialize)]
struct QuoteQuery {
    coupon: Option<String>,
    currency: Option<String>,
}

#[derive(Deserialize)]
struct QuoteItemIn {
    sku: String,
    qty: i64,
    unit_price_cents: i64,
    taxable: bool,
}

#[derive(Deserialize)]
struct QuoteReq {
    #[serde(default)]
    customer_tier: String,
    items: Vec<QuoteItemIn>,
}

#[derive(Serialize)]
struct QuoteLineOut {
    sku: String,
    qty: i64,
    line_total_cents: i64,
}

#[derive(Serialize)]
struct QuoteResp {
    region: String,
    currency: String,
    item_count: i64,
    subtotal_cents: i64,
    discount_cents: i64,
    tax_cents: i64,
    total_cents: i64,
    lines: Vec<QuoteLineOut>,
}

#[derive(Deserialize)]
struct OrderItemIn {
    product_id: i32,
    quantity: i32,
}

#[derive(Deserialize)]
struct ReviewIn {
    product_id: i32,
    rating: i16,
    title: String,
    #[serde(default)]
    body: String,
}

#[derive(Deserialize)]
struct CreateOrderReq {
    items: Vec<OrderItemIn>,
    review: Option<ReviewIn>,
}

#[derive(Serialize)]
struct CreateOrderResp {
    order_id: i64,
    customer_id: i32,
    status: &'static str,
    item_count: usize,
    total_cents: i64,
    review_created: bool,
}

#[derive(Deserialize)]
struct AccountOrdersQuery {
    limit: Option<i64>,
}

#[derive(Serialize)]
struct CustomerProfile {
    id: i32,
    email: String,
    full_name: String,
    country: String,
    segment: String,
}

#[derive(Serialize)]
struct AccountOrderRow {
    order_id: i64,
    status: String,
    total_cents: i64,
    item_count: i64,
    primary_product: String,
    primary_merchant: String,
}

#[derive(Serialize)]
struct AccountOrdersResp {
    customer: CustomerProfile,
    orders: Vec<AccountOrderRow>,
}

#[derive(Deserialize)]
struct CategoryQuery {
    min_price: Option<i32>,
    sort: Option<String>,
    page: Option<i64>,
    limit: Option<i64>,
}

#[derive(Serialize)]
struct CategoryInfo {
    slug: String,
    name: String,
    description: String,
}

#[derive(Serialize)]
struct CategorySummary {
    total_products: i64,
    page_revenue_cents: i64,
}

#[derive(Serialize)]
struct PaginationInfo {
    page: i64,
    limit: i64,
    total_pages: i64,
}

#[derive(Serialize)]
struct ProductReportRow {
    id: i32,
    sku: String,
    name: String,
    price_cents: i32,
    stock: i32,
    merchant_name: String,
    merchant_country: String,
    merchant_tier: String,
    units_sold: i64,
    revenue_cents: i64,
    order_count: i64,
    avg_rating: f64,
    review_count: i64,
}

#[derive(Serialize)]
struct CategoryReportResp {
    category: CategoryInfo,
    summary: CategorySummary,
    pagination: PaginationInfo,
    products: Vec<ProductReportRow>,
}

struct ProductViewRow {
    sku: String,
    name: String,
    merchant_name: String,
    merchant_country: String,
    merchant_tier: String,
    price_fmt: String,
    stock: i32,
    units_sold: i64,
    order_count: i64,
    revenue_fmt: String,
    rating_fmt: String,
    review_count: i64,
}

#[derive(Template)]
#[template(path = "category.html")]
struct CategoryTemplate {
    category_slug: String,
    category_name: String,
    category_description: String,
    total_products: i64,
    page_revenue_fmt: String,
    min_price: i32,
    sort: String,
    page: i64,
    limit: i64,
    total_pages: i64,
    products: Vec<ProductViewRow>,
}

fn format_cents(cents: i64) -> String {
    let abs = cents.unsigned_abs();
    let sign = if cents < 0 { "-" } else { "" };
    format!("{}${}.{:02}", sign, abs / 100, abs % 100)
}

fn authenticate(state: &WorkerState, req: &HttpRequest) -> Option<i32> {
    let auth = req.headers().get("authorization")?.to_str().ok()?;
    let token = auth.strip_prefix("Bearer ")?;
    let data = decode::<JwtClaims>(token, &state.jwt_key, &state.jwt_validation).ok()?;
    data.claims.sub.parse::<i32>().ok().filter(|&id| id > 0)
}

// --- Handlers ---

async fn health() -> HttpResponse {
    HttpResponse::Ok().json(&HealthResp { status: "ok" })
}

async fn cart_quote(
    path: web::types::Path<String>,
    query: web::types::Query<QuoteQuery>,
    body: web::types::Json<QuoteReq>,
) -> HttpResponse {
    let region = path.into_inner();
    let tax_bps: i64 = match region.as_str() {
        "us" => 825,
        "eu" => 2000,
        "uk" => 2000,
        "jp" => 1000,
        _ => {
            return HttpResponse::BadRequest().json(&ErrorBody {
                error: "invalid region",
            });
        }
    };

    let req = body.into_inner();
    if req.items.is_empty() || req.items.len() > 100 {
        return HttpResponse::BadRequest().json(&ErrorBody {
            error: "items must contain between 1 and 100 entries",
        });
    }

    let mut item_count: i64 = 0;
    let mut subtotal_cents: i64 = 0;
    let mut taxable_subtotal_cents: i64 = 0;
    let mut lines = Vec::with_capacity(req.items.len());

    for item in req.items {
        if item.sku.trim().is_empty() || item.qty <= 0 || item.unit_price_cents <= 0 {
            return HttpResponse::BadRequest().json(&ErrorBody {
                error: "invalid line item",
            });
        }
        let line_total = item.qty * item.unit_price_cents;
        item_count += item.qty;
        subtotal_cents += line_total;
        if item.taxable {
            taxable_subtotal_cents += line_total;
        }
        lines.push(QuoteLineOut {
            sku: item.sku,
            qty: item.qty,
            line_total_cents: line_total,
        });
    }

    let tier_discount = match req.customer_tier.as_str() {
        "vip" => subtotal_cents * 5 / 100,
        "plus" => subtotal_cents * 2 / 100,
        _ => 0,
    };

    let coupon = query.coupon.as_deref().unwrap_or("");
    let coupon_discount = match coupon {
        "SAVE10" => subtotal_cents * 10 / 100,
        "SAVE20" => subtotal_cents * 20 / 100,
        "FLAT500" => subtotal_cents.min(500),
        _ => 0,
    };

    let discount_cents = subtotal_cents.min(tier_discount + coupon_discount);
    let taxable_after_discount = if subtotal_cents > 0 {
        (taxable_subtotal_cents - (discount_cents * taxable_subtotal_cents / subtotal_cents)).max(0)
    } else {
        0
    };
    let tax_cents = taxable_after_discount * tax_bps / 10000;
    let total_cents = subtotal_cents - discount_cents + tax_cents;

    let currency = query
        .currency
        .as_deref()
        .filter(|s| !s.is_empty())
        .unwrap_or("USD")
        .to_uppercase();

    HttpResponse::Ok().json(&QuoteResp {
        region,
        currency,
        item_count,
        subtotal_cents,
        discount_cents,
        tax_cents,
        total_cents,
        lines,
    })
}

async fn account_orders(
    state: &St,
    (): (),
    http_req: HttpRequest,
    query: web::types::Query<AccountOrdersQuery>,
) -> HttpResponse {
    let Some(customer_id) = authenticate(state, &http_req) else {
        return HttpResponse::Unauthorized().json(&ErrorBody {
            error: "unauthorized",
        });
    };

    let limit = query.limit.unwrap_or(10).clamp(1, 25);
    let idx = state.next_slot.get();
    state.next_slot.set((idx + 1) % state.read_slots.len());
    let slot = &state.read_slots[idx];

    let cust_row = match slot
        .client
        .query_opt(&slot.stmt_customer, &[&customer_id])
        .await
    {
        Ok(Some(r)) => r,
        Ok(None) => {
            return HttpResponse::NotFound().json(&ErrorBody {
                error: "customer not found",
            })
        }
        Err(_) => {
            return HttpResponse::InternalServerError().json(&ErrorBody {
                error: "database error",
            })
        }
    };

    let country_raw: String = cust_row.get(3);
    let customer = CustomerProfile {
        id: cust_row.get(0),
        email: cust_row.get(1),
        full_name: cust_row.get(2),
        country: country_raw.trim().to_string(),
        segment: cust_row.get(4),
    };

    let params: [&(dyn ToSql + Sync); 2] = [&customer_id, &limit];
    let rows = match slot.client.query(&slot.stmt_account_orders, &params).await {
        Ok(r) => r,
        Err(_) => {
            return HttpResponse::InternalServerError().json(&ErrorBody {
                error: "database error",
            })
        }
    };

    let mut orders = Vec::with_capacity(rows.len());
    for row in rows {
        orders.push(AccountOrderRow {
            order_id: row.get(0),
            status: row.get(1),
            total_cents: row.get(2),
            item_count: row.get(3),
            primary_product: row.get(4),
            primary_merchant: row.get(5),
        });
    }

    HttpResponse::Ok().json(&AccountOrdersResp { customer, orders })
}

async fn create_order(
    state: &St,
    (): (),
    http_req: HttpRequest,
    body: web::types::Json<CreateOrderReq>,
) -> HttpResponse {
    let Some(customer_id) = authenticate(state, &http_req) else {
        return HttpResponse::Unauthorized().json(&ErrorBody {
            error: "unauthorized",
        });
    };

    let req = body.into_inner();
    if req.items.is_empty() || req.items.len() > 50 {
        return HttpResponse::BadRequest().json(&ErrorBody {
            error: "invalid items",
        });
    }
    for it in &req.items {
        if it.product_id <= 0 || it.quantity <= 0 {
            return HttpResponse::BadRequest().json(&ErrorBody {
                error: "invalid item product_id or quantity",
            });
        }
    }
    if let Some(ref rev) = req.review {
        if rev.product_id <= 0 || rev.rating < 1 || rev.rating > 5 || rev.title.trim().is_empty() {
            return HttpResponse::BadRequest().json(&ErrorBody {
                error: "invalid review fields",
            });
        }
    }

    let mut client = match state.tx_pool.get().await {
        Ok(c) => c,
        Err(_) => {
            return HttpResponse::InternalServerError().json(&ErrorBody {
                error: "database unavailable",
            })
        }
    };

    let tx = match client.transaction().await {
        Ok(t) => t,
        Err(_) => {
            return HttpResponse::InternalServerError().json(&ErrorBody {
                error: "failed to begin transaction",
            })
        }
    };

    let product_ids: Vec<i32> = req.items.iter().map(|i| i.product_id).collect();
    let price_stmt = match tx
        .prepare_cached("SELECT id, price_cents FROM products WHERE id = ANY($1::int[])")
        .await
    {
        Ok(s) => s,
        Err(_) => {
            return HttpResponse::InternalServerError().json(&ErrorBody {
                error: "prepare failed",
            })
        }
    };
    let price_rows = match tx.query(&price_stmt, &[&product_ids]).await {
        Ok(r) => r,
        Err(_) => {
            return HttpResponse::InternalServerError().json(&ErrorBody {
                error: "product lookup failed",
            })
        }
    };

    let mut prices: HashMap<i32, i32> = HashMap::with_capacity(price_rows.len());
    for row in price_rows {
        prices.insert(row.get(0), row.get(1));
    }

    let mut total_cents: i64 = 0;
    let mut item_pids = Vec::with_capacity(req.items.len());
    let mut item_qtys = Vec::with_capacity(req.items.len());
    let mut item_prices = Vec::with_capacity(req.items.len());

    for it in &req.items {
        let Some(&unit_price) = prices.get(&it.product_id) else {
            let _ = tx.rollback().await;
            return HttpResponse::NotFound().json(&ErrorBody {
                error: "product not found",
            });
        };
        total_cents += (unit_price as i64) * (it.quantity as i64);
        item_pids.push(it.product_id);
        item_qtys.push(it.quantity);
        item_prices.push(unit_price);
    }

    let insert_order_stmt = match tx
        .prepare_cached(
            "INSERT INTO orders (customer_id, status, total_cents) VALUES ($1, 'confirmed', $2) RETURNING id",
        )
        .await
    {
        Ok(s) => s,
        Err(_) => {
            return HttpResponse::InternalServerError().json(&ErrorBody {
                error: "prepare order insert failed",
            })
        }
    };

    let order_params: [&(dyn ToSql + Sync); 2] = [&customer_id, &total_cents];
    let order_id: i64 = match tx.query_one(&insert_order_stmt, &order_params).await {
        Ok(row) => row.get(0),
        Err(e) => {
            let _ = tx.rollback().await;
            if e.as_db_error()
                .map(|db| db.code().code() == "23503")
                .unwrap_or(false)
            {
                return HttpResponse::NotFound().json(&ErrorBody {
                    error: "customer not found",
                });
            }
            return HttpResponse::InternalServerError().json(&ErrorBody {
                error: "order insert failed",
            });
        }
    };

    let insert_items_stmt = match tx
        .prepare_cached(
            "INSERT INTO order_items (order_id, product_id, quantity, unit_price_cents) \
             SELECT $1, * FROM UNNEST($2::int[], $3::int[], $4::int[])",
        )
        .await
    {
        Ok(s) => s,
        Err(_) => {
            return HttpResponse::InternalServerError().json(&ErrorBody {
                error: "prepare items insert failed",
            })
        }
    };

    let item_params: [&(dyn ToSql + Sync); 4] = [&order_id, &item_pids, &item_qtys, &item_prices];
    if tx.execute(&insert_items_stmt, &item_params).await.is_err() {
        let _ = tx.rollback().await;
        return HttpResponse::InternalServerError().json(&ErrorBody {
            error: "order_items insert failed",
        });
    }

    let mut review_created = false;
    if let Some(rev) = req.review {
        let insert_rev_stmt = match tx
            .prepare_cached(
                "INSERT INTO reviews (product_id, customer_id, rating, title, body) VALUES ($1, $2, $3, $4, $5)",
            )
            .await
        {
            Ok(s) => s,
            Err(_) => {
                return HttpResponse::InternalServerError().json(&ErrorBody {
                    error: "prepare review insert failed",
                })
            }
        };
        let rev_params: [&(dyn ToSql + Sync); 5] = [
            &rev.product_id,
            &customer_id,
            &rev.rating,
            &rev.title,
            &rev.body,
        ];
        if let Err(e) = tx.execute(&insert_rev_stmt, &rev_params).await {
            let _ = tx.rollback().await;
            if e.as_db_error()
                .map(|db| db.code().code() == "23503")
                .unwrap_or(false)
            {
                return HttpResponse::NotFound().json(&ErrorBody {
                    error: "review product not found",
                });
            }
            return HttpResponse::InternalServerError().json(&ErrorBody {
                error: "review insert failed",
            });
        }
        review_created = true;
    }

    if tx.commit().await.is_err() {
        return HttpResponse::InternalServerError().json(&ErrorBody {
            error: "commit failed",
        });
    }

    HttpResponse::Created().json(&CreateOrderResp {
        order_id,
        customer_id,
        status: "confirmed",
        item_count: req.items.len(),
        total_cents,
        review_created,
    })
}

async fn fetch_category_report(
    state: &WorkerState,
    slug: &str,
    min_price: i32,
    sort_mode: &str,
    page: i64,
    limit: i64,
) -> Result<Option<CategoryReportResp>, &'static str> {
    let idx = state.next_slot.get();
    state.next_slot.set((idx + 1) % state.read_slots.len());
    let slot = &state.read_slots[idx];

    let cat_row = match slot.client.query_opt(&slot.stmt_category, &[&slug]).await {
        Ok(Some(r)) => r,
        Ok(None) => return Ok(None),
        Err(_) => return Err("category query failed"),
    };

    let cat_id: i32 = cat_row.get(0);
    let category = CategoryInfo {
        slug: cat_row.get(1),
        name: cat_row.get(2),
        description: cat_row.get(3),
    };

    let stmt = if sort_mode == "default" {
        &slot.stmt_catalog_default
    } else {
        &slot.stmt_catalog_price
    };

    let offset = (page - 1) * limit;
    let params: [&(dyn ToSql + Sync); 4] = [&cat_id, &min_price, &limit, &offset];
    let rows = slot
        .client
        .query(stmt, &params)
        .await
        .map_err(|_| "report query failed")?;

    let mut total_products: i64 = 0;
    let mut page_revenue_cents: i64 = 0;
    let mut products = Vec::with_capacity(rows.len());

    for row in rows {
        total_products = row.get(13);
        let rev: i64 = row.get(9);
        page_revenue_cents += rev;
        let country_raw: String = row.get(6);
        products.push(ProductReportRow {
            id: row.get(0),
            sku: row.get(1),
            name: row.get(2),
            price_cents: row.get(3),
            stock: row.get(4),
            merchant_name: row.get(5),
            merchant_country: country_raw.trim().to_string(),
            merchant_tier: row.get(7),
            units_sold: row.get(8),
            revenue_cents: rev,
            order_count: row.get(10),
            avg_rating: row.get(11),
            review_count: row.get(12),
        });
    }

    let total_pages = if total_products == 0 {
        0
    } else {
        (total_products + limit - 1) / limit
    };

    Ok(Some(CategoryReportResp {
        category,
        summary: CategorySummary {
            total_products,
            page_revenue_cents,
        },
        pagination: PaginationInfo {
            page,
            limit,
            total_pages,
        },
        products,
    }))
}

fn normalize_query(q: &CategoryQuery) -> (i32, &'static str, i64, i64) {
    let min_price = q.min_price.unwrap_or(0).max(0);
    let sort_mode = match q.sort.as_deref() {
        Some("default") => "default",
        _ => "price",
    };
    let page = q.page.unwrap_or(1).max(1);
    let limit = q.limit.unwrap_or(25).clamp(1, 50);
    (min_price, sort_mode, page, limit)
}

async fn category_report(
    state: &St,
    (): (),
    path: web::types::Path<String>,
    query: web::types::Query<CategoryQuery>,
) -> HttpResponse {
    let slug = path.into_inner();
    let (min_price, sort_mode, page, limit) = normalize_query(&query);

    match fetch_category_report(state, &slug, min_price, sort_mode, page, limit).await {
        Ok(Some(rep)) => HttpResponse::Ok().json(&rep),
        Ok(None) => HttpResponse::NotFound().json(&ErrorBody {
            error: "category not found",
        }),
        Err(msg) => HttpResponse::InternalServerError().json(&ErrorBody { error: msg }),
    }
}

async fn category_page(
    state: &St,
    (): (),
    path: web::types::Path<String>,
    query: web::types::Query<CategoryQuery>,
) -> HttpResponse {
    let slug = path.into_inner();
    let (min_price, sort_mode, page, limit) = normalize_query(&query);

    let rep = match fetch_category_report(state, &slug, min_price, sort_mode, page, limit).await {
        Ok(Some(r)) => r,
        Ok(None) => {
            return HttpResponse::NotFound()
                .content_type("text/html; charset=utf-8")
                .body("<h1>404 - Category Not Found</h1>")
        }
        Err(_) => return HttpResponse::InternalServerError().body("database error"),
    };

    let products: Vec<ProductViewRow> = rep
        .products
        .into_iter()
        .map(|p| ProductViewRow {
            sku: p.sku,
            name: p.name,
            merchant_name: p.merchant_name,
            merchant_country: p.merchant_country,
            merchant_tier: p.merchant_tier,
            price_fmt: format_cents(p.price_cents as i64),
            stock: p.stock,
            units_sold: p.units_sold,
            order_count: p.order_count,
            revenue_fmt: format_cents(p.revenue_cents),
            rating_fmt: format!("{:.2}", p.avg_rating),
            review_count: p.review_count,
        })
        .collect();

    let tmpl = CategoryTemplate {
        category_slug: rep.category.slug,
        category_name: rep.category.name,
        category_description: rep.category.description,
        total_products: rep.summary.total_products,
        page_revenue_fmt: format_cents(rep.summary.page_revenue_cents),
        min_price,
        sort: sort_mode.to_string(),
        page: rep.pagination.page,
        limit: rep.pagination.limit,
        total_pages: rep.pagination.total_pages,
        products,
    };

    let mut html = String::with_capacity(16384);
    match tmpl.render_into(&mut html) {
        Ok(()) => HttpResponse::Ok()
            .content_type("text/html; charset=utf-8")
            .body(html),
        Err(_) => HttpResponse::InternalServerError().body("template render error"),
    }
}

async fn open_read_slots(dsn: &str, count: usize) -> Vec<ReadSlot> {
    let mut slots = Vec::with_capacity(count);
    for _ in 0..count {
        let (client, connection) = tokio_postgres::connect(dsn, NoTls)
            .await
            .expect("failed to open pipelined postgres read connection");
        tokio::spawn(async move {
            let _ = connection.await;
        });
        let stmt_category = client
            .prepare(SQL_CATEGORY_BY_SLUG)
            .await
            .expect("prepare category");
        let stmt_catalog_price = client
            .prepare(SQL_CATALOG_PRICE)
            .await
            .expect("prepare catalog_price");
        let stmt_catalog_default = client
            .prepare(SQL_CATALOG_DEFAULT)
            .await
            .expect("prepare catalog_default");
        let stmt_customer = client
            .prepare(SQL_CUSTOMER_BY_ID)
            .await
            .expect("prepare customer");
        let stmt_account_orders = client
            .prepare(SQL_ACCOUNT_ORDERS)
            .await
            .expect("prepare account_orders");
        slots.push(ReadSlot {
            client,
            stmt_category,
            stmt_catalog_price,
            stmt_catalog_default,
            stmt_customer,
            stmt_account_orders,
        });
    }
    slots
}

fn load_tls_config(cert_path: &str, key_path: &str) -> RustlsServerConfig {
    let _ = rustls::crypto::ring::default_provider().install_default();
    let cert_file = File::open(cert_path).expect("failed to open TLS_CERT");
    let mut cert_reader = BufReader::new(cert_file);
    let certs: Vec<_> = rustls_pemfile::certs(&mut cert_reader)
        .collect::<Result<Vec<_>, _>>()
        .expect("failed to parse TLS_CERT");

    let key_file = File::open(key_path).expect("failed to open TLS_KEY");
    let mut key_reader = BufReader::new(key_file);
    let key = rustls_pemfile::private_key(&mut key_reader)
        .expect("failed to parse TLS_KEY")
        .expect("no private key found in TLS_KEY");

    let mut tls_cfg = RustlsServerConfig::builder()
        .with_no_client_auth()
        .with_single_cert(certs, key)
        .expect("invalid TLS certificate/key");
    tls_cfg.alpn_protocols = vec![b"h2".to_vec(), b"http/1.1".to_vec()];
    tls_cfg
}

#[ntex::main]
async fn main() -> std::io::Result<()> {
    let port: u16 = env::var("PORT")
        .ok()
        .and_then(|s| s.parse().ok())
        .unwrap_or(8443);
    let tls_cert = env::var("TLS_CERT").unwrap_or_else(|_| "/certs/cert.pem".to_string());
    let tls_key = env::var("TLS_KEY").unwrap_or_else(|_| "/certs/key.pem".to_string());
    let dsn = env::var("DATABASE_URL").unwrap_or_else(|_| {
        "postgres://arena:arena@127.0.0.1:5432/arena?sslmode=disable".to_string()
    });
    let jwt_secret = env::var("JWT_SECRET")
        .unwrap_or_else(|_| "arena-real-world-jwt-secret-key-2026".to_string());
    let workers: usize = env::var("WORKERS")
        .ok()
        .and_then(|s| s.parse().ok())
        .filter(|&w| w > 0)
        .unwrap_or_else(|| {
            std::thread::available_parallelism()
                .map(|n| n.get())
                .unwrap_or(4)
        });

    let tls_cfg = load_tls_config(&tls_cert, &tls_key);

    let mut cfg = Config::new();
    cfg.url = Some(dsn.clone());
    cfg.manager = Some(ManagerConfig {
        recycling_method: RecyclingMethod::Fast,
    });
    cfg.pool = Some(deadpool_postgres::PoolConfig::new((workers * 10).max(32)));

    let tx_pool = cfg
        .create_pool(Some(Runtime::Tokio1), NoTls)
        .expect("failed to create postgres tx pool");

    HttpServer::with_config(
        async move || {
            let read_slots = open_read_slots(&dsn, 6).await;
            let mut jwt_validation = Validation::new(Algorithm::HS256);
            jwt_validation.validate_exp = true;
            jwt_validation.leeway = 0;
            Ok(AppState::new(Rc::new(WorkerState {
                tx_pool: tx_pool.clone(),
                read_slots,
                next_slot: Cell::new(0),
                jwt_key: DecodingKey::from_secret(jwt_secret.as_bytes()),
                jwt_validation,
            })))
        },
        async |_| {
            App::<St>::new()
                .middleware(Compress::default())
                .middleware(
                    DefaultHeaders::new()
                        .header("X-Content-Type-Options", "nosniff")
                        .header("X-Frame-Options", "DENY")
                        .header("Referrer-Policy", "strict-origin-when-cross-origin"),
                )
                .middleware(from_fn(async |req, next| {
                    let req_id = req
                        .headers()
                        .get("x-request-id")
                        .and_then(|v| v.to_str().ok())
                        .filter(|s| !s.is_empty() && s.len() <= 64)
                        .map(|s| s.to_owned())
                        .unwrap_or_else(|| {
                            format!("r-{}", REQ_COUNTER.fetch_add(1, Ordering::Relaxed))
                        });
                    let mut res = next.call(req).await?;
                    if let Ok(val) = HeaderValue::from_str(&req_id) {
                        res.headers_mut()
                            .insert(HeaderName::from_static("x-request-id"), val);
                    }
                    Ok(res)
                }))
                .service(web::resource("/health").route(web::get().to(health)))
                .service(
                    web::resource("/api/cart/quote/{region}").route(web::post().to(cart_quote)),
                )
                .service(
                    web::resource("/api/account/orders")
                        .route(web::get().to_with_state(account_orders)),
                )
                .service(
                    web::resource("/api/orders").route(web::post().to_with_state(create_order)),
                )
                .service(
                    web::resource("/api/categories/{slug}/report")
                        .route(web::get().to_with_state(category_report)),
                )
                .service(
                    web::resource("/categories/{slug}")
                        .route(web::get().to_with_state(category_page)),
                )
        },
    )
    .workers(workers)
    .bind_rustls(("0.0.0.0", port), &tls_cfg, SharedCfg::default())?
    .run()
    .await
}
