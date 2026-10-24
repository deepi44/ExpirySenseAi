/* reports.js — Comprehensive product reporting, statistics breakdown, CSV export, and print view. */
(function () {
  "use strict";

  var CATS = ["Food", "Medicine", "Cosmetic", "Other"];
  // Legacy names remain filterable so older saved products stay visible.
  var LEGACY_CATS = ["Cosmetics", "Personal Care", "Baby Products", "Household"];
  var st = { dateFrom: "", dateTo: "", category: "" };

  function A() { return window.App; }
  function esc(s) { return A().esc(s); }

  function bar(label, count, max, color) {
    var pct = max > 0 ? Math.round((count / max) * 100) : 0;
    return '<div class="bar-row" style="margin-bottom: .45rem;">' +
      '<span class="small" style="font-weight: 600;">' + esc(label) + '</span>' +
      '<div class="bar-track">' +
        '<div class="bar-fill" style="width:' + pct + '%; background:' + (color || 'var(--primary)') + '"></div>' +
      '</div>' +
      '<span class="small" style="font-weight: 700; min-width: 30px; text-align: right;">' + count + '</span>' +
    '</div>';
  }

  async function loadReport(host) {
    var box = host.querySelector("[data-report-content]");
    if (!box) return;
    box.innerHTML = '<div class="loading-state"><div class="spinner"></div><p>Calculating inventory analytics…</p></div>';

    var q = new URLSearchParams();
    if (st.dateFrom) q.set("date_from", st.dateFrom);
    if (st.dateTo) q.set("date_to", st.dateTo);
    if (st.category) q.set("category", st.category);

    try {
      var r = await window.Api.get("/api/reports?" + q.toString());
      var summary = r.totals || {};
      var cats = r.category_distribution || [];
      var statuses = r.status_summary || [];
      var timeline = r.expiry_trends || [];

      var maxCat = cats.reduce(function (m, c) { return Math.max(m, c.count || 0); }, 0);
      var maxTimeline = timeline.reduce(function (m, t) { return Math.max(m, t.count || 0); }, 0);

      var catBars = cats.length ? cats.map(function (c) {
        return bar(c.category, c.count, maxCat, 'var(--primary)');
      }).join("") : '<p class="muted small">No category data matching these filters.</p>';

      var timelineBars = timeline.length ? timeline.map(function (t) {
        return bar(t.month, t.count, maxTimeline, 'var(--primary)');
      }).join("") : '<p class="muted small">No dated products recorded in this timeframe.</p>';

      var total = summary.products || 0;
      var expired = summary.expired || 0;
      var soon = summary.expiring_soon || 0;
      var safe = summary.safe || 0;
      var unverified = summary.verification_required || 0;
      var scans = summary.scans || 0;
      var scanStats = r.scan_stats || [];
      var scanChips = scanStats.length ? scanStats.map(function (s) {
        return '<span class="pill ' + (s.status === "SAFE" ? "safe" : (s.status === "EXPIRED" ? "exp" : "ver")) + '">' +
          esc(s.status) + ': ' + s.count + '</span>';
      }).join(" ") : '<span class="muted small">No scans in this period.</span>';

      var safePct = total > 0 ? Math.round((safe / total) * 100) : 0;
      var atRiskPct = total > 0 ? Math.round(((soon + expired) / total) * 100) : 0;

      box.innerHTML =
        '<div class="stats grid cols-4" style="margin-bottom: 1.2rem;">' +
          '<div class="stat"><div class="stat-value">' + total + '</div><div class="stat-label">Total Filtered Products</div></div>' +
          '<div class="stat safe"><div class="stat-value">' + safe + '</div><div class="stat-label">Safe (' + safePct + '%)</div></div>' +
          '<div class="stat soon"><div class="stat-value">' + soon + '</div><div class="stat-label">Expiring Soon</div></div>' +
          '<div class="stat exp"><div class="stat-value">' + expired + '</div><div class="stat-label">Expired Products</div></div>' +
        '</div>' +

        '<div class="card" style="margin-bottom: 1.2rem;">' +
          '<div class="row between"><h3>Scan Activity</h3><strong>' + scans + ' scan(s)</strong></div>' +
          '<div class="row" style="margin-top: .5rem; flex-wrap: wrap; gap: .4rem;">' + scanChips + '</div>' +
          '<p class="tiny muted" style="margin-top: .4rem;">Counts come from your stored scan records, not estimates.</p>' +
        '</div>' +

        (total === 0 ?
          '<div class="card" style="margin-bottom: 1.2rem;"><p class="muted">No products match these filters. Scan a product or adjust the date range.</p></div>' : '') +

        '<div class="grid cols-2" style="margin-bottom: 1.2rem;">' +
          '<div class="card">' +
            '<h3>📦 Category Distribution</h3>' +
            '<p class="muted tiny">Volume by product classification</p>' +
            '<div class="bars" style="margin-top: .8rem;">' + catBars + '</div>' +
          '</div>' +

          '<div class="card">' +
            '<h3>📅 Expiry Timeline Projection</h3>' +
            '<p class="muted tiny">Scheduled expirations grouped by month</p>' +
            '<div class="bars" style="margin-top: .8rem;">' + timelineBars + '</div>' +
          '</div>' +
        '</div>' +

        '<div class="grid cols-2">' +
          '<div class="card">' +
            '<h3>🛡️ Safety & Quality Health</h3>' +
            '<dl class="kv" style="margin-top: .8rem;">' +
              '<dt>Verification Coverage</dt><dd>' + (total - unverified) + ' of ' + total + ' verified (' + (total > 0 ? Math.round(((total - unverified) / total) * 100) : 100) + '%)</dd>' +
              '<dt>Products Requiring Check</dt><dd>' + unverified + ' item(s)</dd>' +
              '<dt>At-Risk Inventory</dt><dd>' + (soon + expired) + ' item(s) (' + atRiskPct + '%)</dd>' +
              '<dt>Average Trust Score</dt><dd>' + (summary.avg_trust_score != null ? Math.round(summary.avg_trust_score) + '/100' : '—') + '</dd>' +
            '</dl>' +
          '</div>' +

          '<div class="card">' +
            '<h3>💡 Expiry Insights & Recommendations</h3>' +
            '<ul class="list" style="margin-top: .6rem; padding-left: 1.2rem; font-size: .9rem;">' +
              (expired > 0 ? '<li class="exp" style="margin-bottom: .4rem;"><strong>' + expired + ' expired item(s)</strong> detected. Safely dispose of or recycle immediately.</li>' : '<li>✓ No expired items in this report.</li>') +
              (soon > 0 ? '<li class="soon" style="margin-bottom: .4rem;"><strong>' + soon + ' item(s) expiring soon</strong>. Prioritize consumption or inventory rotation.</li>' : '<li>✓ No immediate expirations pending.</li>') +
              (unverified > 0 ? '<li class="ver" style="margin-bottom: .4rem;"><strong>' + unverified + ' product(s) lack complete date evidence</strong>. Re-scan or manually confirm dates.</li>' : '<li>✓ All products have confirmed dates.</li>') +
            '</ul>' +
          '</div>' +
        '</div>';

    } catch (err) {
      box.innerHTML = A().errorBox(A().errMsg(err), true);
      var rBtn = box.querySelector("[data-retry]");
      if (rBtn) rBtn.addEventListener("click", function () { loadReport(host); });
    }
  }

  async function render(page) {
    page.innerHTML =
      '<h2>📈 Analytics & Expiry Reports</h2>' +
      '<p class="muted">Real-time inventory intelligence, expiration forecasting, and audit data export.</p>' +

      '<div class="card filters no-print" style="margin-bottom: 1.2rem;">' +
        '<div class="row between">' +
          '<div class="row gap">' +
            '<label class="small" style="display:flex; align-items:center; gap:.4rem;">' +
              'From: <input id="rep-from" type="date" value="' + esc(st.dateFrom) + '" style="width: auto; min-height: 38px;">' +
            '</label>' +
            '<label class="small" style="display:flex; align-items:center; gap:.4rem;">' +
              'To: <input id="rep-to" type="date" value="' + esc(st.dateTo) + '" style="width: auto; min-height: 38px;">' +
            '</label>' +
            '<select id="rep-cat" style="width: auto; min-height: 38px;">' +
              '<option value="">All categories</option>' +
              CATS.concat(LEGACY_CATS).map(function (c) { return '<option value="' + c + '"' + (st.category === c ? ' selected' : '') + '>' + c + '</option>'; }).join("") +
            '</select>' +
            '<button class="btn small primary" id="rep-apply" type="button">Apply Filter</button>' +
            '<button class="btn small" id="rep-reset" type="button">Reset</button>' +
          '</div>' +
          '<div class="row gap">' +
            '<button class="btn small" id="rep-csv" type="button">📥 Export CSV</button>' +
            '<button class="btn small" id="rep-json" type="button">Export JSON</button>' +
            '<button class="btn small" id="rep-print" type="button">🖨️ Print Report</button>' +
          '</div>' +
        '</div>' +
      '</div>' +

      '<div data-report-content></div>';

    var fromInp = page.querySelector("#rep-from");
    var toInp = page.querySelector("#rep-to");
    var catSel = page.querySelector("#rep-cat");
    var applyBtn = page.querySelector("#rep-apply");
    var resetBtn = page.querySelector("#rep-reset");
    var csvBtn = page.querySelector("#rep-csv");
    var jsonBtn = page.querySelector("#rep-json");
    var printBtn = page.querySelector("#rep-print");

    applyBtn.addEventListener("click", function () {
      st.dateFrom = fromInp.value;
      st.dateTo = toInp.value;
      st.category = catSel.value;
      loadReport(page);
    });

    resetBtn.addEventListener("click", function () {
      st.dateFrom = "";
      st.dateTo = "";
      st.category = "";
      fromInp.value = "";
      toInp.value = "";
      catSel.value = "";
      loadReport(page);
    });

    csvBtn.addEventListener("click", function () {
      var q = new URLSearchParams();
      if (st.dateFrom) q.set("date_from", st.dateFrom);
      if (st.dateTo) q.set("date_to", st.dateTo);
      if (st.category) q.set("category", st.category);
      var downloadUrl = window.Api.apiUrl("/api/reports/csv?" + q.toString());
      var a = document.createElement("a");
      a.href = downloadUrl;
      a.download = "expirysense-report.csv";
      document.body.appendChild(a);
      a.click();
      a.remove();
      A().toast("Exporting CSV report…", "success");
    });

    jsonBtn.addEventListener("click", function () {
      var q = new URLSearchParams();
      if (st.dateFrom) q.set("date_from", st.dateFrom);
      if (st.dateTo) q.set("date_to", st.dateTo);
      if (st.category) q.set("category", st.category);
      var a = document.createElement("a");
      a.href = window.Api.apiUrl("/api/reports/json?" + q.toString());
      a.download = "expirysense-report.json";
      document.body.appendChild(a);
      a.click();
      a.remove();
      A().toast("Exporting JSON report...", "success");
    });

    printBtn.addEventListener("click", function () {
      window.print();
    });

    await loadReport(page);
  }

  window.Pages = window.Pages || {};
  window.Pages.reports = render;
})();
