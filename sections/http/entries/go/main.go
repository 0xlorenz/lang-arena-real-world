package main

import (
	"bytes"
	"compress/gzip"
	"context"
	"crypto/tls"
	"embed"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"log"
	"net/http"
	"os"
	"runtime"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"

	"github.com/CloudyKit/jet/v6"
	gojson "github.com/goccy/go-json"
	"github.com/golang-jwt/jwt/v5"
	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgconn"
	"github.com/jackc/pgx/v5/pgxpool"
)

//go:embed templates
var embeddedTemplates embed.FS

var reqCounter atomic.Uint64

var gzipWriterPool = sync.Pool{
	New: func() any {
		w, _ := gzip.NewWriterLevel(io.Discard, gzip.DefaultCompression)
		return w
	},
}

var bufPool = sync.Pool{
	New: func() any {
		return bytes.NewBuffer(make([]byte, 0, 16384))
	},
}

const sqlCategoryBySlug = `SELECT id, slug, name, description FROM categories WHERE slug = $1`

const sqlCatalogPrice = `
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
`

const sqlCatalogDefault = `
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
`

const sqlCustomerByID = `SELECT id, email, full_name, country, segment FROM customers WHERE id = $1`

const sqlAccountOrders = `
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
`

type Server struct {
	pool         *pgxpool.Pool
	categoryTmpl *jet.Template
	jwtSecret    []byte
}

// --- DTOs ---

type ErrorBody struct {
	Error string `json:"error"`
}

type QuoteItemIn struct {
	SKU            string `json:"sku"`
	Qty            int64  `json:"qty"`
	UnitPriceCents int64  `json:"unit_price_cents"`
	Taxable        bool   `json:"taxable"`
}

type QuoteReq struct {
	CustomerTier string        `json:"customer_tier"`
	Items        []QuoteItemIn `json:"items"`
}

type QuoteLineOut struct {
	SKU            string `json:"sku"`
	Qty            int64  `json:"qty"`
	LineTotalCents int64  `json:"line_total_cents"`
}

type QuoteResp struct {
	Region        string         `json:"region"`
	Currency      string         `json:"currency"`
	ItemCount     int64          `json:"item_count"`
	SubtotalCents int64          `json:"subtotal_cents"`
	DiscountCents int64          `json:"discount_cents"`
	TaxCents      int64          `json:"tax_cents"`
	TotalCents    int64          `json:"total_cents"`
	Lines         []QuoteLineOut `json:"lines"`
}

type OrderItemIn struct {
	ProductID int32 `json:"product_id"`
	Quantity  int32 `json:"quantity"`
}

type ReviewIn struct {
	ProductID int32  `json:"product_id"`
	Rating    int16  `json:"rating"`
	Title     string `json:"title"`
	Body      string `json:"body"`
}

type CreateOrderReq struct {
	Items  []OrderItemIn `json:"items"`
	Review *ReviewIn     `json:"review,omitempty"`
}

type CreateOrderResp struct {
	OrderID       int64  `json:"order_id"`
	CustomerID    int32  `json:"customer_id"`
	Status        string `json:"status"`
	ItemCount     int    `json:"item_count"`
	TotalCents    int64  `json:"total_cents"`
	ReviewCreated bool   `json:"review_created"`
}

type CustomerProfile struct {
	ID       int32  `json:"id"`
	Email    string `json:"email"`
	FullName string `json:"full_name"`
	Country  string `json:"country"`
	Segment  string `json:"segment"`
}

type AccountOrderRow struct {
	OrderID         int64  `json:"order_id"`
	Status          string `json:"status"`
	TotalCents      int64  `json:"total_cents"`
	ItemCount       int64  `json:"item_count"`
	PrimaryProduct  string `json:"primary_product"`
	PrimaryMerchant string `json:"primary_merchant"`
}

type AccountOrdersResp struct {
	Customer CustomerProfile   `json:"customer"`
	Orders   []AccountOrderRow `json:"orders"`
}

type CategoryInfo struct {
	Slug        string `json:"slug"`
	Name        string `json:"name"`
	Description string `json:"description"`
}

type CategorySummary struct {
	TotalProducts    int64 `json:"total_products"`
	PageRevenueCents int64 `json:"page_revenue_cents"`
}

type PaginationInfo struct {
	Page       int64 `json:"page"`
	Limit      int64 `json:"limit"`
	TotalPages int64 `json:"total_pages"`
}

type ProductReportRow struct {
	ID              int32   `json:"id"`
	SKU             string  `json:"sku"`
	Name            string  `json:"name"`
	PriceCents      int32   `json:"price_cents"`
	Stock           int32   `json:"stock"`
	MerchantName    string  `json:"merchant_name"`
	MerchantCountry string  `json:"merchant_country"`
	MerchantTier    string  `json:"merchant_tier"`
	UnitsSold       int64   `json:"units_sold"`
	RevenueCents    int64   `json:"revenue_cents"`
	OrderCount      int64   `json:"order_count"`
	AvgRating       float64 `json:"avg_rating"`
	ReviewCount     int64   `json:"review_count"`
}

type CategoryReportResp struct {
	Category   CategoryInfo       `json:"category"`
	Summary    CategorySummary    `json:"summary"`
	Pagination PaginationInfo     `json:"pagination"`
	Products   []ProductReportRow `json:"products"`
}

type ProductViewRow struct {
	SKU             string
	Name            string
	MerchantName    string
	MerchantCountry string
	MerchantTier    string
	PriceFmt        string
	Stock           int32
	UnitsSold       int64
	OrderCount      int64
	RevenueFmt      string
	RatingFmt       string
	ReviewCount     int64
}

type CategoryPageData struct {
	CategorySlug        string
	CategoryName        string
	CategoryDescription string
	TotalProducts       int64
	PageRevenueFmt      string
	MinPrice            int32
	Sort                string
	Page                int64
	Limit               int64
	TotalPages          int64
	Products            []ProductViewRow
}

func formatCents(cents int64) string {
	sign := ""
	if cents < 0 {
		sign = "-"
		cents = -cents
	}
	return fmt.Sprintf("%s$%d.%02d", sign, cents/100, cents%100)
}

func loadCategoryTemplate() *jet.Template {
	loader := jet.NewInMemLoader()
	sub, err := fs.Sub(embeddedTemplates, "templates")
	if err != nil {
		log.Fatalf("sub templates: %v", err)
	}
	err = fs.WalkDir(sub, ".", func(path string, d fs.DirEntry, err error) error {
		if err != nil || d.IsDir() {
			return err
		}
		raw, err := fs.ReadFile(sub, path)
		if err != nil {
			return err
		}
		loader.Set(path, string(raw))
		return nil
	})
	if err != nil {
		log.Fatalf("load templates: %v", err)
	}

	views := jet.NewSet(loader)
	categoryTmpl, err := views.GetTemplate("category.html")
	if err != nil {
		log.Fatalf("parse category.html: %v", err)
	}
	return categoryTmpl
}

// --- Middleware & Response Helpers ---

func securityMiddleware(next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		h := w.Header()
		h.Set("X-Content-Type-Options", "nosniff")
		h.Set("X-Frame-Options", "DENY")
		h.Set("Referrer-Policy", "strict-origin-when-cross-origin")

		reqID := r.Header.Get("X-Request-Id")
		if reqID == "" || len(reqID) > 64 {
			reqID = "g-" + strconv.FormatUint(reqCounter.Add(1), 10)
		}
		h.Set("X-Request-Id", reqID)
		next.ServeHTTP(w, r)
	})
}

func writeMaybeGzip(w http.ResponseWriter, r *http.Request, code int, contentType string, body []byte) {
	h := w.Header()
	h.Set("Content-Type", contentType)
	if len(body) >= 512 && strings.Contains(r.Header.Get("Accept-Encoding"), "gzip") {
		h.Set("Content-Encoding", "gzip")
		h.Set("Vary", "Accept-Encoding")
		w.WriteHeader(code)
		gz := gzipWriterPool.Get().(*gzip.Writer)
		gz.Reset(w)
		_, _ = gz.Write(body)
		_ = gz.Close()
		gzipWriterPool.Put(gz)
		return
	}
	w.WriteHeader(code)
	_, _ = w.Write(body)
}

func writeJSON(w http.ResponseWriter, r *http.Request, code int, v any) {
	buf := bufPool.Get().(*bytes.Buffer)
	buf.Reset()
	defer bufPool.Put(buf)

	if err := gojson.NewEncoder(buf).Encode(v); err != nil {
		w.Header().Set("Content-Type", "application/json")
		w.WriteHeader(http.StatusInternalServerError)
		_, _ = w.Write([]byte(`{"error":"encode failed"}`))
		return
	}
	raw := buf.Bytes()
	if len(raw) > 0 && raw[len(raw)-1] == '\n' {
		raw = raw[:len(raw)-1]
	}
	writeMaybeGzip(w, r, code, "application/json", raw)
}

func writeError(w http.ResponseWriter, r *http.Request, code int, msg string) {
	writeJSON(w, r, code, ErrorBody{Error: msg})
}

func (s *Server) authenticate(r *http.Request) (int32, bool) {
	auth := r.Header.Get("Authorization")
	if !strings.HasPrefix(auth, "Bearer ") {
		return 0, false
	}
	tokenStr := strings.TrimPrefix(auth, "Bearer ")
	var claims jwt.RegisteredClaims
	tok, err := jwt.ParseWithClaims(
		tokenStr,
		&claims,
		func(t *jwt.Token) (any, error) {
			return s.jwtSecret, nil
		},
		jwt.WithValidMethods([]string{jwt.SigningMethodHS256.Alg()}),
		jwt.WithExpirationRequired(),
	)
	if err != nil || !tok.Valid {
		return 0, false
	}
	id, err := strconv.Atoi(claims.Subject)
	if err != nil || id <= 0 {
		return 0, false
	}
	return int32(id), true
}

func main() {
	port := os.Getenv("PORT")
	if port == "" {
		port = "8443"
	}
	tlsCert := os.Getenv("TLS_CERT")
	if tlsCert == "" {
		tlsCert = "/certs/cert.pem"
	}
	tlsKey := os.Getenv("TLS_KEY")
	if tlsKey == "" {
		tlsKey = "/certs/key.pem"
	}
	dsn := os.Getenv("DATABASE_URL")
	if dsn == "" {
		dsn = "postgres://arena:arena@127.0.0.1:5432/arena?sslmode=disable"
	}
	jwtSecret := os.Getenv("JWT_SECRET")
	if jwtSecret == "" {
		jwtSecret = "arena-real-world-jwt-secret-key-2026"
	}
	workers := runtime.GOMAXPROCS(0)
	if wStr := os.Getenv("WORKERS"); wStr != "" {
		if w, err := strconv.Atoi(wStr); err == nil && w > 0 {
			workers = w
		}
	}

	poolCfg, err := pgxpool.ParseConfig(dsn)
	if err != nil {
		log.Fatalf("parse DATABASE_URL: %v", err)
	}
	maxConns := int32(workers * 16)
	if maxConns < 32 {
		maxConns = 32
	}
	poolCfg.MaxConns = maxConns
	poolCfg.MinConns = int32(workers * 2)

	pool, err := pgxpool.NewWithConfig(context.Background(), poolCfg)
	if err != nil {
		log.Fatalf("connect postgres: %v", err)
	}
	defer pool.Close()

	s := &Server{
		pool:         pool,
		categoryTmpl: loadCategoryTemplate(),
		jwtSecret:    []byte(jwtSecret),
	}

	mux := http.NewServeMux()
	mux.HandleFunc("GET /health", func(w http.ResponseWriter, r *http.Request) {
		writeJSON(w, r, http.StatusOK, map[string]string{"status": "ok"})
	})
	mux.HandleFunc("POST /api/cart/quote/{region}", s.handleCartQuote)
	mux.HandleFunc("GET /api/account/orders", s.handleAccountOrders)
	mux.HandleFunc("POST /api/orders", s.handleCreateOrder)
	mux.HandleFunc("GET /api/categories/{slug}/report", s.handleCategoryReport)
	mux.HandleFunc("GET /categories/{slug}", s.handleCategoryPage)

	srv := &http.Server{
		Addr:    "0.0.0.0:" + port,
		Handler: securityMiddleware(mux),
		TLSConfig: &tls.Config{
			MinVersion: tls.VersionTLS12,
			NextProtos: []string{"h2", "http/1.1"},
		},
	}

	log.Fatal(srv.ListenAndServeTLS(tlsCert, tlsKey))
}

func (s *Server) handleCartQuote(w http.ResponseWriter, r *http.Request) {
	region := r.PathValue("region")
	var taxBps int64
	switch region {
	case "us":
		taxBps = 825
	case "eu", "uk":
		taxBps = 2000
	case "jp":
		taxBps = 1000
	default:
		writeError(w, r, http.StatusBadRequest, "invalid region")
		return
	}

	var req QuoteReq
	if err := gojson.NewDecoder(r.Body).Decode(&req); err != nil {
		writeError(w, r, http.StatusBadRequest, "invalid json")
		return
	}
	if len(req.Items) == 0 || len(req.Items) > 100 {
		writeError(w, r, http.StatusBadRequest, "items must contain 1..100 entries")
		return
	}

	var itemCount, subtotalCents, taxableSubtotalCents int64
	lines := make([]QuoteLineOut, len(req.Items))
	for i, item := range req.Items {
		if strings.TrimSpace(item.SKU) == "" || item.Qty <= 0 || item.UnitPriceCents <= 0 {
			writeError(w, r, http.StatusBadRequest, "invalid line item")
			return
		}
		lineTotal := item.Qty * item.UnitPriceCents
		itemCount += item.Qty
		subtotalCents += lineTotal
		if item.Taxable {
			taxableSubtotalCents += lineTotal
		}
		lines[i] = QuoteLineOut{
			SKU:            item.SKU,
			Qty:            item.Qty,
			LineTotalCents: lineTotal,
		}
	}

	var tierDiscount int64
	switch req.CustomerTier {
	case "vip":
		tierDiscount = subtotalCents * 5 / 100
	case "plus":
		tierDiscount = subtotalCents * 2 / 100
	}

	q := r.URL.Query()
	var couponDiscount int64
	switch q.Get("coupon") {
	case "SAVE10":
		couponDiscount = subtotalCents * 10 / 100
	case "SAVE20":
		couponDiscount = subtotalCents * 20 / 100
	case "FLAT500":
		couponDiscount = 500
		if subtotalCents < couponDiscount {
			couponDiscount = subtotalCents
		}
	}

	discountCents := tierDiscount + couponDiscount
	if discountCents > subtotalCents {
		discountCents = subtotalCents
	}

	var taxableAfterDiscount int64
	if subtotalCents > 0 {
		taxableAfterDiscount = taxableSubtotalCents - (discountCents * taxableSubtotalCents / subtotalCents)
		if taxableAfterDiscount < 0 {
			taxableAfterDiscount = 0
		}
	}
	taxCents := taxableAfterDiscount * taxBps / 10000
	totalCents := subtotalCents - discountCents + taxCents

	currency := strings.ToUpper(q.Get("currency"))
	if currency == "" {
		currency = "USD"
	}

	writeJSON(w, r, http.StatusOK, QuoteResp{
		Region:        region,
		Currency:      currency,
		ItemCount:     itemCount,
		SubtotalCents: subtotalCents,
		DiscountCents: discountCents,
		TaxCents:      taxCents,
		TotalCents:    totalCents,
		Lines:         lines,
	})
}

func (s *Server) handleAccountOrders(w http.ResponseWriter, r *http.Request) {
	customerID, ok := s.authenticate(r)
	if !ok {
		writeError(w, r, http.StatusUnauthorized, "unauthorized")
		return
	}

	limit := int64(10)
	if v, err := strconv.ParseInt(r.URL.Query().Get("limit"), 10, 64); err == nil {
		if v < 1 {
			limit = 1
		} else if v > 25 {
			limit = 25
		} else {
			limit = v
		}
	}

	ctx := r.Context()
	var cust CustomerProfile
	var countryRaw string
	err := s.pool.QueryRow(ctx, sqlCustomerByID, customerID).Scan(
		&cust.ID, &cust.Email, &cust.FullName, &countryRaw, &cust.Segment,
	)
	if errors.Is(err, pgx.ErrNoRows) {
		writeError(w, r, http.StatusNotFound, "customer not found")
		return
	}
	if err != nil {
		writeError(w, r, http.StatusInternalServerError, "database error")
		return
	}
	cust.Country = strings.TrimSpace(countryRaw)

	rows, err := s.pool.Query(ctx, sqlAccountOrders, customerID, limit)
	if err != nil {
		writeError(w, r, http.StatusInternalServerError, "database error")
		return
	}
	defer rows.Close()

	orders := make([]AccountOrderRow, 0, limit)
	for rows.Next() {
		var o AccountOrderRow
		if err := rows.Scan(
			&o.OrderID, &o.Status, &o.TotalCents, &o.ItemCount,
			&o.PrimaryProduct, &o.PrimaryMerchant,
		); err != nil {
			writeError(w, r, http.StatusInternalServerError, "scan failed")
			return
		}
		orders = append(orders, o)
	}

	writeJSON(w, r, http.StatusOK, AccountOrdersResp{
		Customer: cust,
		Orders:   orders,
	})
}

func (s *Server) handleCreateOrder(w http.ResponseWriter, r *http.Request) {
	customerID, ok := s.authenticate(r)
	if !ok {
		writeError(w, r, http.StatusUnauthorized, "unauthorized")
		return
	}

	var req CreateOrderReq
	if err := gojson.NewDecoder(r.Body).Decode(&req); err != nil {
		writeError(w, r, http.StatusBadRequest, "invalid json")
		return
	}
	if len(req.Items) == 0 || len(req.Items) > 50 {
		writeError(w, r, http.StatusBadRequest, "invalid items")
		return
	}
	for _, it := range req.Items {
		if it.ProductID <= 0 || it.Quantity <= 0 {
			writeError(w, r, http.StatusBadRequest, "invalid item")
			return
		}
	}
	if req.Review != nil {
		if req.Review.ProductID <= 0 || req.Review.Rating < 1 || req.Review.Rating > 5 || strings.TrimSpace(req.Review.Title) == "" {
			writeError(w, r, http.StatusBadRequest, "invalid review")
			return
		}
	}

	ctx := r.Context()
	tx, err := s.pool.Begin(ctx)
	if err != nil {
		writeError(w, r, http.StatusInternalServerError, "begin tx failed")
		return
	}
	defer tx.Rollback(ctx)

	pids := make([]int32, len(req.Items))
	for i, it := range req.Items {
		pids[i] = it.ProductID
	}

	rows, err := tx.Query(ctx, "SELECT id, price_cents FROM products WHERE id = ANY($1::int[])", pids)
	if err != nil {
		writeError(w, r, http.StatusInternalServerError, "product lookup failed")
		return
	}
	prices := make(map[int32]int32, len(req.Items))
	for rows.Next() {
		var id, price int32
		if err := rows.Scan(&id, &price); err != nil {
			rows.Close()
			writeError(w, r, http.StatusInternalServerError, "scan price failed")
			return
		}
		prices[id] = price
	}
	rows.Close()

	var totalCents int64
	itemPids := make([]int32, len(req.Items))
	itemQtys := make([]int32, len(req.Items))
	itemPrices := make([]int32, len(req.Items))
	for i, it := range req.Items {
		price, ok := prices[it.ProductID]
		if !ok {
			writeError(w, r, http.StatusNotFound, "product not found")
			return
		}
		totalCents += int64(price) * int64(it.Quantity)
		itemPids[i] = it.ProductID
		itemQtys[i] = it.Quantity
		itemPrices[i] = price
	}

	var orderID int64
	err = tx.QueryRow(ctx,
		"INSERT INTO orders (customer_id, status, total_cents) VALUES ($1, 'confirmed', $2) RETURNING id",
		customerID, totalCents,
	).Scan(&orderID)
	if err != nil {
		var pgErr *pgconn.PgError
		if errors.As(err, &pgErr) && pgErr.Code == "23503" {
			writeError(w, r, http.StatusNotFound, "customer not found")
			return
		}
		writeError(w, r, http.StatusInternalServerError, "insert order failed")
		return
	}

	_, err = tx.Exec(ctx,
		"INSERT INTO order_items (order_id, product_id, quantity, unit_price_cents) SELECT $1, * FROM UNNEST($2::int[], $3::int[], $4::int[])",
		orderID, itemPids, itemQtys, itemPrices,
	)
	if err != nil {
		writeError(w, r, http.StatusInternalServerError, "insert order_items failed")
		return
	}

	reviewCreated := false
	if req.Review != nil {
		_, err = tx.Exec(ctx,
			"INSERT INTO reviews (product_id, customer_id, rating, title, body) VALUES ($1, $2, $3, $4, $5)",
			req.Review.ProductID, customerID, req.Review.Rating, req.Review.Title, req.Review.Body,
		)
		if err != nil {
			var pgErr *pgconn.PgError
			if errors.As(err, &pgErr) && pgErr.Code == "23503" {
				writeError(w, r, http.StatusNotFound, "review product not found")
				return
			}
			writeError(w, r, http.StatusInternalServerError, "insert review failed")
			return
		}
		reviewCreated = true
	}

	if err := tx.Commit(ctx); err != nil {
		writeError(w, r, http.StatusInternalServerError, "commit failed")
		return
	}

	writeJSON(w, r, http.StatusCreated, CreateOrderResp{
		OrderID:       orderID,
		CustomerID:    customerID,
		Status:        "confirmed",
		ItemCount:     len(req.Items),
		TotalCents:    totalCents,
		ReviewCreated: reviewCreated,
	})
}

func parseCategoryQuery(r *http.Request) (minPrice int32, sortMode string, page int64, limit int64) {
	q := r.URL.Query()
	if v, err := strconv.Atoi(q.Get("min_price")); err == nil && v > 0 {
		minPrice = int32(v)
	}
	if q.Get("sort") == "default" {
		sortMode = "default"
	} else {
		sortMode = "price"
	}
	page = 1
	if v, err := strconv.ParseInt(q.Get("page"), 10, 64); err == nil && v >= 1 {
		page = v
	}
	limit = 25
	if v, err := strconv.ParseInt(q.Get("limit"), 10, 64); err == nil {
		if v < 1 {
			limit = 1
		} else if v > 50 {
			limit = 50
		} else {
			limit = v
		}
	}
	return
}

func (s *Server) fetchCategoryReport(ctx context.Context, slug string, minPrice int32, sortMode string, page, limit int64) (*CategoryReportResp, error) {
	var catID int32
	var cat CategoryInfo
	err := s.pool.QueryRow(ctx, sqlCategoryBySlug, slug).Scan(&catID, &cat.Slug, &cat.Name, &cat.Description)
	if errors.Is(err, pgx.ErrNoRows) {
		return nil, nil
	}
	if err != nil {
		return nil, err
	}

	sql := sqlCatalogPrice
	if sortMode == "default" {
		sql = sqlCatalogDefault
	}

	offset := (page - 1) * limit
	rows, err := s.pool.Query(ctx, sql, catID, minPrice, limit, offset)
	if err != nil {
		return nil, err
	}
	defer rows.Close()

	var totalProducts, pageRevenue int64
	products := make([]ProductReportRow, 0, limit)
	for rows.Next() {
		var p ProductReportRow
		var countryRaw string
		if err := rows.Scan(
			&p.ID, &p.SKU, &p.Name, &p.PriceCents, &p.Stock,
			&p.MerchantName, &countryRaw, &p.MerchantTier,
			&p.UnitsSold, &p.RevenueCents, &p.OrderCount, &p.AvgRating, &p.ReviewCount,
			&totalProducts,
		); err != nil {
			return nil, err
		}
		p.MerchantCountry = strings.TrimSpace(countryRaw)
		pageRevenue += p.RevenueCents
		products = append(products, p)
	}
	if err := rows.Err(); err != nil {
		return nil, err
	}

	var totalPages int64
	if totalProducts > 0 {
		totalPages = (totalProducts + limit - 1) / limit
	}

	return &CategoryReportResp{
		Category: cat,
		Summary: CategorySummary{
			TotalProducts:    totalProducts,
			PageRevenueCents: pageRevenue,
		},
		Pagination: PaginationInfo{
			Page:       page,
			Limit:      limit,
			TotalPages: totalPages,
		},
		Products: products,
	}, nil
}

func (s *Server) handleCategoryReport(w http.ResponseWriter, r *http.Request) {
	slug := r.PathValue("slug")
	minPrice, sortMode, page, limit := parseCategoryQuery(r)

	rep, err := s.fetchCategoryReport(r.Context(), slug, minPrice, sortMode, page, limit)
	if err != nil {
		writeError(w, r, http.StatusInternalServerError, "database error")
		return
	}
	if rep == nil {
		writeError(w, r, http.StatusNotFound, "category not found")
		return
	}
	writeJSON(w, r, http.StatusOK, rep)
}

func (s *Server) handleCategoryPage(w http.ResponseWriter, r *http.Request) {
	slug := r.PathValue("slug")
	minPrice, sortMode, page, limit := parseCategoryQuery(r)

	rep, err := s.fetchCategoryReport(r.Context(), slug, minPrice, sortMode, page, limit)
	if err != nil {
		w.WriteHeader(http.StatusInternalServerError)
		_, _ = w.Write([]byte("database error"))
		return
	}
	if rep == nil {
		w.Header().Set("Content-Type", "text/html; charset=utf-8")
		w.WriteHeader(http.StatusNotFound)
		_, _ = w.Write([]byte("<h1>404 - Category Not Found</h1>"))
		return
	}

	viewRows := make([]ProductViewRow, len(rep.Products))
	for i, p := range rep.Products {
		viewRows[i] = ProductViewRow{
			SKU:             p.SKU,
			Name:            p.Name,
			MerchantName:    p.MerchantName,
			MerchantCountry: p.MerchantCountry,
			MerchantTier:    p.MerchantTier,
			PriceFmt:        formatCents(int64(p.PriceCents)),
			Stock:           p.Stock,
			UnitsSold:       p.UnitsSold,
			OrderCount:      p.OrderCount,
			RevenueFmt:      formatCents(p.RevenueCents),
			RatingFmt:       fmt.Sprintf("%.2f", p.AvgRating),
			ReviewCount:     p.ReviewCount,
		}
	}

	data := CategoryPageData{
		CategorySlug:        rep.Category.Slug,
		CategoryName:        rep.Category.Name,
		CategoryDescription: rep.Category.Description,
		TotalProducts:       rep.Summary.TotalProducts,
		PageRevenueFmt:      formatCents(rep.Summary.PageRevenueCents),
		MinPrice:            minPrice,
		Sort:                sortMode,
		Page:                rep.Pagination.Page,
		Limit:               rep.Pagination.Limit,
		TotalPages:          rep.Pagination.TotalPages,
		Products:            viewRows,
	}

	buf := bufPool.Get().(*bytes.Buffer)
	buf.Reset()
	defer bufPool.Put(buf)

	if err := s.categoryTmpl.Execute(buf, nil, data); err != nil {
		w.WriteHeader(http.StatusInternalServerError)
		_, _ = w.Write([]byte("template render error"))
		return
	}
	writeMaybeGzip(w, r, http.StatusOK, "text/html; charset=utf-8", buf.Bytes())
}
