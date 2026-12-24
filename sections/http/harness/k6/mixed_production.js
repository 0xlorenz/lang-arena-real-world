import http from "k6/http";
import { check } from "k6";

const BASE_URL = __ENV.TARGET_URL;
const TOKENS = open("/scripts/tokens.txt").trim().split("\n").filter((s) => s.length > 0);
const WARMUP = __ENV.WARMUP || "4s";
const DURATION = __ENV.DURATION || "15s";
const VUS = parseInt(__ENV.VUS || "64", 10);

const CATEGORIES = [
  "electronics", "books", "home-kitchen", "sports", "clothing",
  "toys", "automotive", "garden", "music", "office",
  "health", "beauty", "pets", "tools", "grocery",
  "gaming", "audio", "cameras", "watches", "luggage",
];
const REGIONS = ["us", "eu", "uk", "jp"];
const COUPONS = ["SAVE10", "SAVE20", "FLAT500", ""];
const TIERS = ["standard", "plus", "vip"];
const SORTS = ["price", "default"];

export const options = {
  insecureSkipTLSVerify: true,
  scenarios: {
    mixed: {
      executor: "constant-vus",
      vus: VUS,
      duration: __ENV.PHASE === "warmup" ? WARMUP : DURATION,
    },
  },
  summaryTrendStats: ["med", "p(95)", "p(99)"],
};

let seq = 0;

export default function () {
  seq += 1;
  const n = __VU * 100000 + seq;
  const bucket = n % 100;
  const reqId = `req-${__VU}-${seq}`;
  let res;
  let expectedStatus = 200;

  if (bucket < 45) {
    // 45%: Storefront HTML page (6-table LATERAL query + layout template + gzip + HTTP/2)
    const cat = CATEGORIES[n % CATEGORIES.length];
    const sortMode = SORTS[Math.floor(n / 20) % SORTS.length];
    const minPrice = (n % 5) * 1000;
    const page = 1 + (n % 3);
    res = http.get(
      `${BASE_URL}/categories/${cat}?min_price=${minPrice}&sort=${sortMode}&page=${page}&limit=25`,
      {
        headers: {
          Accept: "text/html",
          "Accept-Encoding": "gzip",
          "X-Request-Id": reqId,
        },
      }
    );
  } else if (bucket < 65) {
    // 20%: Catalog JSON API (6-table LATERAL query + JSON + gzip + HTTP/2)
    const cat = CATEGORIES[n % CATEGORIES.length];
    const sortMode = SORTS[Math.floor(n / 20) % SORTS.length];
    const minPrice = (n % 5) * 1000;
    const page = 1 + (n % 3);
    res = http.get(
      `${BASE_URL}/api/categories/${cat}/report?min_price=${minPrice}&sort=${sortMode}&page=${page}&limit=25`,
      {
        headers: {
          Accept: "application/json",
          "Accept-Encoding": "gzip",
          "X-Request-Id": reqId,
        },
      }
    );
  } else if (bucket < 80) {
    // 15%: Cart pricing quote (routing + JSON body parsing & validation)
    const region = REGIONS[n % REGIONS.length];
    const coupon = COUPONS[Math.floor(n / 4) % COUPONS.length];
    const tier = TIERS[n % TIERS.length];
    const body = JSON.stringify({
      customer_tier: tier,
      items: [
        { sku: `SKU-${String((n % 900) + 1).padStart(4, "0")}`, qty: (n % 4) + 1, unit_price_cents: 1200 + ((n * 37) % 4500), taxable: true },
        { sku: `SKU-${String(((n + 7) % 900) + 1).padStart(4, "0")}`, qty: (n % 3) + 1, unit_price_cents: 800 + ((n * 19) % 2500), taxable: false },
        { sku: `SKU-${String(((n + 13) % 900) + 1).padStart(4, "0")}`, qty: 1, unit_price_cents: 3500 + ((n * 53) % 8000), taxable: true },
      ],
    });
    res = http.post(
      `${BASE_URL}/api/cart/quote/${region}?coupon=${coupon}&currency=USD`,
      body,
      {
        headers: {
          "Content-Type": "application/json",
          "X-Request-Id": reqId,
        },
      }
    );
  } else if (bucket < 90) {
    // 10%: Authenticated customer order history (HS256 JWT + 5-table DB + gzip)
    const tok = TOKENS[n % TOKENS.length];
    res = http.get(`${BASE_URL}/api/account/orders?limit=10`, {
      headers: {
        Authorization: `Bearer ${tok}`,
        Accept: "application/json",
        "Accept-Encoding": "gzip",
        "X-Request-Id": reqId,
      },
    });
  } else {
    // 10%: Authenticated order checkout (HS256 JWT + JSON + 4-table ACID tx)
    expectedStatus = 201;
    const tok = TOKENS[n % TOKENS.length];
    const p1 = 1 + ((n * 17) % 8000);
    let p2 = 1 + ((n * 31 + 13) % 8000);
    if (p2 === p1) p2 = (p2 % 8000) + 1;
    const rating = 1 + (n % 5);
    const payload =
      n % 2 === 0
        ? {
            items: [
              { product_id: p1, quantity: 1 + (n % 3) },
              { product_id: p2, quantity: 1 + ((n + 1) % 2) },
            ],
            review: {
              product_id: p1,
              rating,
              title: `Order review #${n % 10000}`,
              body: "Reliable quality and quick fulfillment.",
            },
          }
        : {
            items: [
              { product_id: p1, quantity: 1 + (n % 4) },
              { product_id: p2, quantity: 1 + (n % 2) },
            ],
          };
    res = http.post(`${BASE_URL}/api/orders`, JSON.stringify(payload), {
      headers: {
        Authorization: `Bearer ${tok}`,
        "Content-Type": "application/json",
        "X-Request-Id": reqId,
      },
    });
  }

  check(res, {
    "status ok": (r) => r.status === expectedStatus,
    "http2+": (r) => r.proto === "HTTP/2.0" || r.proto === "HTTP/3.0",
  });
}

export function handleSummary(data) {
  const m = data.metrics;
  const reqs = m.http_reqs ? m.http_reqs.values.count : 0;
  const rps = m.http_reqs ? m.http_reqs.values.rate : 0;
  const failedRate = m.http_req_failed ? m.http_req_failed.values.rate : 0;
  const checksFailed = m.checks ? m.checks.values.fails : 0;
  const dur = m.http_req_duration ? m.http_req_duration.values : {};
  const dataRecv = m.data_received ? m.data_received.values.count : 0;

  const summary = {
    requests: reqs,
    rps: rps,
    error_rate: failedRate,
    check_failures: checksFailed,
    p50_ms: dur.med || 0,
    p95_ms: dur["p(95)"] || 0,
    p99_ms: dur["p(99)"] || 0,
    bytes: dataRecv,
  };
  return {
    stdout: `ARENA_K6_JSON:${JSON.stringify(summary)}\n`,
  };
}
