const LANG_COLORS = {
  rust: "#f97316",
  go: "#06b6d4",
  valk: "#a855f7",
};

function colorFor(name) {
  if (LANG_COLORS[name]) return LANG_COLORS[name];
  let h = 0;
  for (let i = 0; i < name.length; i++) h = (h * 31 + name.charCodeAt(i)) % 360;
  return `hsl(${h}, 72%, 58%)`;
}

function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
  }[c]));
}

function fmtNum(n, digits = 1) {
  return Number(n || 0).toLocaleString(undefined, {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  });
}

let currentSection = "http";
let currentReport = null;

async function init() {
  const res = await fetch("/api/sections");
  const data = await res.json();
  renderTabs(data.sections || []);
  document.getElementById("sort-select").addEventListener("change", () => {
    if (currentReport) renderAll(currentReport);
  });
  await loadSection(currentSection);
}

function renderTabs(sections) {
  const nav = document.getElementById("section-tabs");
  nav.innerHTML = sections.map((s) => `
    <button class="tab-btn ${s.id === currentSection ? "active" : ""} ${s.status === "planned" ? "planned" : ""}"
            data-id="${esc(s.id)}">
      ${esc(s.name)} ${s.status === "planned" ? "(Planned)" : `(${s.entry_count})`}
    </button>
  `).join("");
  nav.querySelectorAll("button").forEach((btn) => {
    btn.addEventListener("click", () => {
      currentSection = btn.dataset.id;
      nav.querySelectorAll("button").forEach((b) => b.classList.toggle("active", b === btn));
      loadSection(currentSection);
    });
  });
}

async function loadSection(sectionId) {
  const res = await fetch(`/api/sections/${encodeURIComponent(sectionId)}/results`);
  if (!res.ok) {
    currentReport = null;
    document.getElementById("meta-bar").innerHTML = "";
    document.getElementById("hero-cards").innerHTML = "";
    document.getElementById("leaderboard-table").innerHTML =
      `<tr><td class="empty-state">No benchmark scores stored yet for section <strong>${esc(sectionId)}</strong>.</td></tr>`;
    document.getElementById("pillar-charts").innerHTML = "";
    document.getElementById("stack-cards").innerHTML = "";
    return;
  }
  currentReport = await res.json();
  renderAll(currentReport);
}

function sortedEntries(entries, mode) {
  const copy = [...entries];
  copy.sort((a, b) => {
    if (mode === "final") return b.final_score - a.final_score;
    if (mode === "rps") return (b.mixed?.rps || 0) - (a.mixed?.rps || 0);
    if (mode === "p95") return (a.mixed?.p95_ms || 1e9) - (b.mixed?.p95_ms || 1e9);
    if (mode === "peak_rss") return (a.mixed?.peak_rss_mb || 1e9) - (b.mixed?.peak_rss_mb || 1e9);
    if (mode === "sloc") return (a.code?.total_sloc || 1e9) - (b.code?.total_sloc || 1e9);
    if (mode === "gzip") return (a.gzip?.total_gzip_bytes || 1e9) - (b.gzip?.total_gzip_bytes || 1e9);
    return b.final_score - a.final_score;
  });
  return copy;
}

function renderAll(report) {
  const mode = document.getElementById("sort-select").value;
  const entries = sortedEntries(report.entries || [], mode);
  if (entries.length === 0) return;

  const cfg = report.config || {};
  document.getElementById("meta-bar").innerHTML = `
    <span class="meta-pill">Updated: <strong>${esc(new Date(report.timestamp).toLocaleString())}</strong></span>
    <span class="meta-pill">Limits: <strong>${esc(cfg.cpus)} CPUs / ${esc(cfg.memory)} RAM</strong></span>
    <span class="meta-pill">k6 (HTTP/2+TLS): <strong>${esc(cfg.connections)} VUs (${esc(cfg.warmup_sec)}s warmup + ${esc(cfg.duration_sec)}s)</strong></span>
    <span class="meta-pill">Stored: <strong>${(report.stored_entries || []).map(esc).join(", ")}</strong></span>
  `;

  const byFinal = sortedEntries(entries, "final");
  const byRPS = sortedEntries(entries, "rps");
  const byP95 = sortedEntries(entries, "p95");
  const byMem = sortedEntries(entries, "peak_rss");
  const bySLOC = sortedEntries(entries, "sloc");
  const byGzip = sortedEntries(entries, "gzip");

  const leader = byFinal[0];
  document.getElementById("hero-cards").innerHTML = `
    <div class="hero-card">
      <div class="label">Overall Leader</div>
      <div class="value" style="color:${colorFor(leader.meta.name)}">${esc(leader.meta.language)}</div>
      <div class="sub">Score ${fmtNum(leader.final_score)} / 100 (${esc(leader.meta.framework)})</div>
    </div>
    <div class="hero-card">
      <div class="label">Highest Mixed RPS</div>
      <div class="value">${fmtNum(byRPS[0].mixed.rps, 0)} req/s</div>
      <div class="sub">${esc(byRPS[0].meta.language)} &middot; p50 ${fmtNum(byRPS[0].mixed.p50_ms, 2)} ms</div>
    </div>
    <div class="hero-card">
      <div class="label">Lowest p95 Tail Latency</div>
      <div class="value">${fmtNum(byP95[0].mixed.p95_ms, 2)} ms</div>
      <div class="sub">${esc(byP95[0].meta.language)} &middot; p99 ${fmtNum(byP95[0].mixed.p99_ms, 2)} ms</div>
    </div>
    <div class="hero-card">
      <div class="label">Lowest Peak Memory</div>
      <div class="value">${fmtNum(byMem[0].mixed.peak_rss_mb, 1)} MB</div>
      <div class="sub">${esc(byMem[0].meta.language)} &middot; Most concise: ${esc(bySLOC[0].meta.language)} (${bySLOC[0].code.total_sloc} SLOC)</div>
    </div>
  `;

  document.getElementById("leaderboard-table").innerHTML = `
    <thead>
      <tr>
        <th class="num">#</th>
        <th>Entry</th>
        <th>Stack</th>
        <th class="num">Final</th>
        <th class="num">Mixed RPS (55%)</th>
        <th class="num">p50</th>
        <th class="num">p95 (15%)</th>
        <th class="num">p99</th>
        <th class="num">Peak RSS (10%)</th>
        <th class="num">SLOC (5%)</th>
        <th class="num">Gzip (15%)</th>
        <th class="num">Avg CPU</th>
        <th class="num">Err %</th>
      </tr>
    </thead>
    <tbody>
      ${entries.map((e, i) => `
        <tr>
          <td class="num">${i + 1}</td>
          <td>
            <span class="lang-pill">
              <span class="lang-dot" style="background:${colorFor(e.meta.name)}"></span>
              ${esc(e.meta.language)} <span class="muted">${esc(e.meta.version)}</span>
            </span>
          </td>
          <td class="muted">${esc(e.meta.framework)}</td>
          <td class="num"><span class="score-badge">${fmtNum(e.final_score)}</span></td>
          <td class="num"><strong>${fmtNum(e.mixed.rps, 0)}/s</strong></td>
          <td class="num">${fmtNum(e.mixed.p50_ms, 2)} ms</td>
          <td class="num"><strong>${fmtNum(e.mixed.p95_ms, 2)} ms</strong></td>
          <td class="num">${fmtNum(e.mixed.p99_ms, 2)} ms</td>
          <td class="num"><strong>${fmtNum(e.mixed.peak_rss_mb, 1)} MB</strong></td>
          <td class="num">${e.code.total_sloc}</td>
          <td class="num">${e.gzip?.total_gzip_bytes ? fmtNum(e.gzip.total_gzip_bytes, 0) + " B" : "—"}</td>
          <td class="num">${fmtNum(e.mixed.avg_cpu_pct, 0)}%</td>
          <td class="num">${fmtNum((e.mixed.error_rate || 0) * 100, 2)}%</td>
        </tr>
      `).join("")}
    </tbody>
  `;

  const maxRps = Math.max(...entries.map((e) => e.mixed.rps || 0), 1);
  const maxP95 = Math.max(...entries.map((e) => e.mixed.p95_ms || 0), 1);
  const maxMem = Math.max(...entries.map((e) => e.mixed.peak_rss_mb || 0), 1);
  const maxSloc = Math.max(...entries.map((e) => e.code.total_sloc || 0), 1);
  const maxGzip = Math.max(...entries.map((e) => e.gzip?.total_gzip_bytes || 0), 1);

  const charts = [
    {
      title: "Mixed Production Throughput (Higher is Better)",
      weight: "55%",
      featured: true,
      list: byRPS,
      pct: (e) => Math.max(3, (e.mixed.rps / maxRps) * 100),
      label: (e) => `${fmtNum(e.mixed.rps, 0)} req/s (${fmtNum(e.scores.rps, 1)} pts)`,
    },
    {
      title: "p95 Tail Latency (Lower is Better)",
      weight: "15%",
      featured: false,
      list: byP95,
      pct: (e) => Math.max(3, (e.mixed.p95_ms / maxP95) * 100),
      label: (e) => `${fmtNum(e.mixed.p95_ms, 2)} ms · p99 ${fmtNum(e.mixed.p99_ms, 2)} ms (${fmtNum(e.scores.p95, 1)} pts)`,
    },
    {
      title: "Peak Memory Usage — RSS (Lower is Better)",
      weight: "10%",
      featured: false,
      list: byMem,
      pct: (e) => Math.max(3, (e.mixed.peak_rss_mb / maxMem) * 100),
      label: (e) => `${fmtNum(e.mixed.peak_rss_mb, 1)} MB (${fmtNum(e.scores.memory, 1)} pts)`,
    },
    {
      title: "Lines of Code — SLOC (Lower is Better)",
      weight: "5%",
      featured: false,
      list: bySLOC,
      pct: (e) => Math.max(3, (e.code.total_sloc / maxSloc) * 100),
      label: (e) => `${e.code.total_sloc} SLOC (${e.code.code_sloc} code + ${e.code.template_sloc} html · ${fmtNum(e.scores.loc, 1)} pts)`,
    },
    {
      title: "Gzip Compression Size — HTML + JSON (Lower is Better)",
      weight: "15%",
      featured: false,
      list: byGzip,
      pct: (e) => Math.max(3, ((e.gzip?.total_gzip_bytes || 0) / maxGzip) * 100),
      label: (e) => `${fmtNum(e.gzip?.total_gzip_bytes || 0, 0)} B (HTML ${fmtNum(e.gzip?.html_gzip_bytes || 0, 0)} B + JSON ${fmtNum(e.gzip?.json_gzip_bytes || 0, 0)} B · ${fmtNum(e.scores.gzip || 0, 1)} pts)`,
    },
  ];

  document.getElementById("pillar-charts").innerHTML = charts.map((ch) => `
    <div class="chart-card ${ch.featured ? "featured" : ""}">
      <div class="chart-title">
        <span>${esc(ch.title)}</span>
        <span class="weight-tag">Weight ${ch.weight}</span>
      </div>
      ${ch.list.map((e) => `
        <div class="bar-row">
          <div class="bar-meta">
            <span><strong>${esc(e.meta.language)}</strong></span>
            <span>${esc(ch.label(e))}</span>
          </div>
          <div class="bar-track">
            <div class="bar-fill" style="width:${ch.pct(e)}%; background:${colorFor(e.meta.name)}"></div>
          </div>
        </div>
      `).join("")}
    </div>
  `).join("");

  document.getElementById("stack-cards").innerHTML = byFinal.map((e) => {
    const libs = e.meta.libraries || {};
    return `
      <div class="stack-card">
        <div class="stack-top">
          <span class="lang-pill">
            <span class="lang-dot" style="background:${colorFor(e.meta.name)}"></span>
            ${esc(e.meta.language)} ${esc(e.meta.version)}
          </span>
          <span class="muted">Startup ${fmtNum(e.startup_ms, 0)} ms &middot; Image ${fmtNum(e.image_size_mb, 1)} MB &middot; Transfer ${fmtNum(e.mixed.transfer_mb, 1)} MB</span>
        </div>
        <div class="stack-kv">
          ${Object.entries(libs).map(([k, v]) => `<div>${esc(k.toUpperCase())}: <strong>${esc(v)}</strong></div>`).join("")}
        </div>
      </div>
    `;
  }).join("");
}

init();
