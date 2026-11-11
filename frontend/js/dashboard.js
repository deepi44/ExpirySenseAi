/* dashboard.js - real aggregated data, premium overview, empty + error states. */
(function () {
"use strict";

function A() { return window.App; }
function esc(s) { return A().esc(s); }

function categoryIcon(category) {
 if (category === "Medicine") return "Rx";
 if (category === "Cosmetic" || category === "Cosmetics") return "C";
 if (category === "Food") return "F";
 return "O";
}

function thumbForProduct(p) {
 var img = p && p.images && p.images.length ? p.images[0] : null;
 var src = img ? (img.url || window.Api.imageUrl(img.id)) : "";
 if (src) {
  return '<img class="thumb" src="' + esc(window.Api.imageUrl(src)) + '" alt="' + esc(p.name) + '" loading="lazy">';
 }
 return '<span class="thumb thumb-fallback">' + categoryIcon(p && p.category) + '</span>';
}

function thumbForUpcoming(u) {
 var src = u.image_url || (u.image_id ? window.Api.imageUrl(u.image_id) : "");
 if (src) {
  return '<img class="thumb" src="' + esc(window.Api.imageUrl(src)) + '" alt="' + esc(u.name) + '" loading="lazy">';
 }
 return '<span class="thumb thumb-fallback">' + categoryIcon(u.category) + '</span>';
}

function daysText(expiry, days) {
 if (!expiry) return "No expiry date";
 if (days == null) days = A().daysLeft(expiry);
 if (days == null) return "";
 if (days < 0) return "Expired " + Math.abs(days) + "d ago";
 if (days === 0) return "Expires today";
 return days + "d left";
}

function statusBadge(status, days) {
 if (status === "EXPIRING_SOON" && days === 0) {
  return '<span class="badge-status soon">EXPIRES TODAY</span>';
 }
 return A().badge(status);
}

function bar(label, count, max, pct) {
 var w = max > 0 ? Math.round((count / max) * 100) : 0;
 var suffix = pct == null ? "" : " · " + pct + "%";
 return '<div class="bar-row"><span>' + esc(label) + '</span>' +
  '<div class="bar-track"><div class="bar-fill" style="width:' + w + '%"></div></div>' +
  "<strong>" + count + suffix + "</strong></div>";
}

function renderSafetyHealthCards(opts) {
  var total = Number(opts.total || 0);
  var unverified = Number(opts.unverified || 0);
  var soon = Number(opts.soon || 0);
  var expired = Number(opts.expired || 0);
  var avgTrust = opts.avgTrust;

  // 1. Verification Coverage
  var verified = Math.max(0, total - unverified);
  var covValHtml, covBadge, covDesc;
  if (total === 0) {
    covValHtml = '<div class="health-card-value empty-state">No products verified yet</div>';
    covBadge = '<span class="badge-status muted">No Data</span>';
    covDesc = 'No eligible saved products to verify';
  } else {
    var covPct = Math.round((verified / total) * 100);
    covValHtml = '<div class="health-card-value">' + verified + ' of ' + total + ' verified (' + covPct + '%)</div>';
    covBadge = covPct === 100
      ? '<span class="badge-status safe">100% Verified</span>'
      : (covPct >= 70 ? '<span class="badge-status safe">Good</span>' : '<span class="badge-status ver">Review Needed</span>');
    covDesc = 'Products confirmed with complete label evidence';
  }

  // 2. Products Requiring Check
  var checkValHtml = '<div class="health-card-value">' + unverified + ' item(s)</div>';
  var checkBadge = unverified > 0
    ? '<span class="badge-status ver">Needs Review</span>'
    : '<span class="badge-status safe">All Clear</span>';
  var checkDesc = unverified > 0
    ? 'Action needed: confirm or re-scan label evidence'
    : 'Zero products requiring confirmation or review';

  // 3. At-Risk Inventory
  var atRiskCount = soon + expired;
  var atRiskPct = total > 0 ? Math.round((atRiskCount / total) * 100) : 0;
  var atRiskValHtml = '<div class="health-card-value">' + atRiskCount + ' item(s) (' + atRiskPct + '%)</div>';
  var atRiskBadge, atRiskDesc;
  if (total === 0) {
    atRiskBadge = '<span class="badge-status safe">No Risk</span>';
    atRiskDesc = 'No active inventory at risk of expiration';
  } else if (expired > 0) {
    atRiskBadge = '<span class="badge-status exp">' + expired + ' Expired</span>';
    atRiskDesc = expired + ' expired, ' + soon + ' expiring within window';
  } else if (soon > 0) {
    atRiskBadge = '<span class="badge-status soon">' + soon + ' Expiring</span>';
    atRiskDesc = soon + ' item(s) expiring within alert window';
  } else {
    atRiskBadge = '<span class="badge-status safe">Optimal</span>';
    atRiskDesc = 'All inventory within safe shelf life';
  }

  // 4. Average Trust Score
  var trustValHtml, trustBadge, trustDesc;
  if (avgTrust == null || avgTrust === "" || total === 0) {
    trustValHtml = '<div class="health-card-value empty-state">N/A</div>';
    trustBadge = '<span class="badge-status muted">No Scores</span>';
    trustDesc = 'Valid trust scores appear once products are verified';
  } else {
    var scoreNum = Math.round(Number(avgTrust));
    trustValHtml = '<div class="health-card-value">' + scoreNum + '/100</div>';
    trustBadge = scoreNum >= 80
      ? '<span class="badge-status safe">High</span>'
      : (scoreNum >= 50 ? '<span class="badge-status soon">Moderate</span>' : '<span class="badge-status exp">Low</span>');
    trustDesc = 'Average confidence across analyzed product labels';
  }

  return (
    '<div class="health-section">' +
      '<div class="health-head">' +
        '<h3>' +
          '<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" style="color:var(--primary);"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/><path d="m9 12 2 2 4-4"/></svg>' +
          'Safety & Quality Health' +
        '</h3>' +
        '<span class="tiny muted">Real-time inventory verification metrics</span>' +
      '</div>' +
      '<div class="health-grid">' +
        '<div class="health-card">' +
          '<div class="health-card-top">' +
            '<div class="health-card-title-wrap">' +
              '<span class="health-card-icon">' +
                '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/><path d="m9 12 2 2 4-4"/></svg>' +
              '</span>' +
              '<span class="health-card-title">Verification Coverage</span>' +
            '</div>' +
            covBadge +
          '</div>' +
          covValHtml +
          '<div class="health-card-desc">' + covDesc + '</div>' +
        '</div>' +

        '<div class="health-card ' + (unverified > 0 ? 'warn' : 'success') + '">' +
          '<div class="health-card-top">' +
            '<div class="health-card-title-wrap">' +
              '<span class="health-card-icon">' +
                '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3Z"/><line x1="12" y1="9" x2="12" y2="13"/><line x1="12" y1="17" x2="12.01" y2="17"/></svg>' +
              '</span>' +
              '<span class="health-card-title">Products Requiring Check</span>' +
            '</div>' +
            checkBadge +
          '</div>' +
          checkValHtml +
          '<div class="health-card-desc">' + checkDesc + '</div>' +
        '</div>' +

        '<div class="health-card ' + (expired > 0 ? 'danger' : (soon > 0 ? 'warn' : 'success')) + '">' +
          '<div class="health-card-top">' +
            '<div class="health-card-title-wrap">' +
              '<span class="health-card-icon">' +
                '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><polyline points="12 6 12 12 16 14"/></svg>' +
              '</span>' +
              '<span class="health-card-title">At-Risk Inventory</span>' +
            '</div>' +
            atRiskBadge +
          '</div>' +
          atRiskValHtml +
          '<div class="health-card-desc">' + atRiskDesc + '</div>' +
        '</div>' +

        '<div class="health-card">' +
          '<div class="health-card-top">' +
            '<div class="health-card-title-wrap">' +
              '<span class="health-card-icon">' +
                '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M22 12h-4l-3 9L9 3l-3 9H2"/></svg>' +
              '</span>' +
              '<span class="health-card-title">Average Trust Score</span>' +
            '</div>' +
            trustBadge +
          '</div>' +
          trustValHtml +
          '<div class="health-card-desc">' + trustDesc + '</div>' +
        '</div>' +
      '</div>' +
    '</div>'
  );
}
window.renderSafetyHealthCards = renderSafetyHealthCards;

function activeItem(p) {
 var days = p.days_remaining != null ? p.days_remaining : A().daysLeft(p.expiry_date);
 return '<li class="inventory-row">' +
  thumbForProduct(p) +
  '<div class="inventory-main">' +
   '<strong class="inventory-name truncate" title="' + esc(p.name) + '">' + esc(p.name) + '</strong>' +
   '<span class="muted tiny inventory-sub truncate">' + esc(p.category) + (p.brand ? ' · ' + esc(p.brand) : '') +
    ' · ' + daysText(p.expiry_date, days) + '</span>' +
  '</div>' +
  '<div class="inventory-status-col">' +
   statusBadge(p.status, days) +
  '</div>' +
  '<div class="inventory-score-col">' +
   A().scoreChip(p.trust_score) +
  '</div>' +
 '</li>';
}

function upcomingItem(u) {
 var days = u.days_left;
 return '<li class="inventory-row">' +
  thumbForUpcoming(u) +
  '<div class="inventory-main">' +
   '<strong class="inventory-name truncate" title="' + esc(u.name) + '">' + esc(u.name) + '</strong>' +
   '<span class="muted tiny inventory-sub truncate">' + A().fmtDate(u.expiry_date) + ' · ' + daysText(u.expiry_date, days) + '</span>' +
  '</div>' +
  '<div class="inventory-status-col">' +
   statusBadge(u.status, days) +
  '</div>' +
  '<div class="inventory-score-col">' +
   (u.reminder_enabled ? '<span class="pill-reminder on">Alerts on</span>' : '<span class="pill-reminder off">Alerts off</span>') +
  '</div>' +
 '</li>';
}

function overdueItem(p) {
 var days = p.days_remaining != null ? p.days_remaining : A().daysLeft(p.expiry_date);
 return '<li class="inventory-row">' +
  thumbForProduct(p) +
  '<div class="inventory-main">' +
   '<strong class="inventory-name truncate" title="' + esc(p.name) + '">' + esc(p.name) + '</strong>' +
   '<span class="muted tiny inventory-sub truncate">' + esc(p.category) + ' · ' + A().fmtDate(p.expiry_date) + ' · ' + daysText(p.expiry_date, days) + '</span>' +
  '</div>' +
  '<div class="inventory-status-col">' +
   A().badge("EXPIRED") +
  '</div>' +
  '<div class="inventory-score-col">' +
   A().scoreChip(p.trust_score) +
  '</div>' +
 '</li>';
}

function donut(cats, total) {
 if (!total) return '<div class="donut empty-donut"><span>No data</span></div>';
 var colors = {
  Food: "#22c55e", Medicine: "#0ea5e9", Cosmetics: "#ec4899",
  Cosmetic: "#ec4899", Other: "#94a3b8"
 };
 var stops = [];
 var cursor = 0;
 cats.forEach(function (c) {
  var pct = c.percentage != null ? c.percentage : (c.count * 100 / total);
  var end = cursor + pct;
  stops.push((colors[c.category] || "#94a3b8") + " " + cursor + "% " + end + "%");
  cursor = end;
 });
 return '<div class="donut" style="background:conic-gradient(' + stops.join(",") + ')">' +
  '<div class="donut-hole"><strong>' + total + '</strong><span>items</span></div></div>';
}

async function render(page) {
 var d;
 try {
  d = await window.Api.get("/api/products/stats/dashboard");
 } catch (e) {
  page.innerHTML = '<div class="dash-head"><div><span class="eyebrow">Workspace overview</span><h2>Dashboard</h2></div></div>' +
   A().errorBox(A().errMsg(e), true);
  var b = page.querySelector("[data-retry]");
  if (b) b.addEventListener("click", function () { A().render(); });
  return;
 }

 var active = d.active_products || d.recent_products || [];
 var overdue = d.overdue_products || [];
 var upcoming = d.upcoming_reminders || [];

 var statDefs = [
  ["Total products", d.total, "all", "M4 7h16M4 12h16M4 17h10"],
  ["Safe", d.safe, "safe", "M20 6 9 17l-5-5"],
  ["Expiring soon", d.expiring_soon, "soon", "M12 8v4l3 2"],
  ["Expired", d.expired, "exp", "M12 9v4m0 4h.01"],
  ["Needs check", d.verification_required, "ver", "M12 3 2 21h20L12 3Z"]
 ];
 var cards = statDefs.map(function (c) {
  return '<div class="stat stat-card ' + c[2] + '">' +
   '<div class="stat-icon"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="' + c[3] + '"/></svg></div>' +
   '<div class="stat-value">' + c[1] + '</div>' +
   '<div class="stat-label">' + c[0] + '</div>' +
  '</div>';
 }).join("");

 var activeHtml = active.length ? active.slice(0, 8).map(activeItem).join("") :
  '<li class="empty-row">No active products saved yet.</li>';

 var upcomingHtml = upcoming.length ? upcoming.slice(0, 6).map(upcomingItem).join("") :
  '<li class="empty-row">Nothing expiring in the next 30 days.</li>';

 var overdueHtml = overdue.length ? overdue.slice(0, 6).map(overdueItem).join("") :
  '<li class="empty-row">No overdue products. Nice work.</li>';

 var cats = d.category_breakdown || [];
 var catTotal = cats.reduce(function (m, c) { return m + (c.count || 0); }, 0);
 var catLegend = cats.length ? cats.map(function (c) {
  var pct = c.percentage != null ? c.percentage : (catTotal ? c.count * 100 / catTotal : 0);
  return '<div class="legend-row"><span class="legend-dot ' + esc(c.category.toLowerCase()) + '"></span>' +
   '<span>' + esc(c.category) + '</span><strong>' + c.count + '</strong><span class="muted tiny">' + pct + '%</span></div>';
 }).join("") : '<p class="muted small">No data yet.</p>';

 var trends = d.expiry_trends || [];
 var tmax = trends.reduce(function (m, t) { return Math.max(m, t.count); }, 0);
 var trendHtml = trends.length ? trends.slice(-8).map(function (t) { return bar(t.month, t.count, tmax); }).join("")
  : '<p class="muted small">No dated products yet.</p>';

 var greeting = "Your shelf, at a glance";
 var attention = (d.expiring_soon || 0) + (d.expired || 0);

 page.innerHTML =
  '<div class="dash-head">' +
   '<div>' +
    '<span class="eyebrow">Workspace overview</span>' +
    '<h2>' + greeting + '</h2>' +
    '<p class="muted">' + (attention ? attention + ' item(s) need attention.' : 'Everything looks calm today.') + ' Verify labels before use.</p>' +
   '</div>' +
   '<div class="row gap">' +
    '<button class="btn" data-go="reports" type="button">View reports</button>' +
    '<button class="btn primary" data-go="scan" type="button">' +
     '<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M3 8V5a2 2 0 0 1 2-2h3M16 3h3a2 2 0 0 1 2 2v3M21 16v3a2 2 0 0 1-2 2h-3M8 21H5a2 2 0 0 1-2-2v-3"/><path d="M8 12h8"/></svg>' +
     'Scan product</button>' +
   '</div>' +
  '</div>' +

  '<div class="stats dash-stats" style="margin-bottom: 1.25rem;">' + cards + '</div>' +

  renderSafetyHealthCards({
   total: d.total,
   unverified: d.verification_required,
   soon: d.expiring_soon,
   expired: d.expired,
   avgTrust: d.avg_trust_score
  }) +

  '<div class="dash-grid">' +
   '<section class="card dash-panel wide">' +
    '<div class="panel-head"><div><h3>Active inventory</h3><p class="muted small">Closest expiry first</p></div>' +
     '<a href="#/scan" class="small muted">Manage in Scan</a></div>' +
    '<ul class="inventory-list">' + activeHtml + '</ul>' +
   '</section>' +

   '<section class="card dash-panel narrow">' +
    '<div class="panel-head"><div><h3>Category mix</h3><p class="muted small">All saved records</p></div></div>' +
    '<div class="donut-wrap">' + donut(cats, catTotal) + '</div>' +
    '<div class="legend">' + catLegend + '</div>' +
   '</section>' +

   '<section class="card dash-panel half">' +
    '<div class="panel-head"><div><h3>Expiring soon</h3><p class="muted small">Next 30 days</p></div>' +
     '<span class="pill soon">' + upcoming.length + '</span></div>' +
    '<ul class="inventory-list compact">' + upcomingHtml + '</ul>' +
   '</section>' +

   '<section class="card dash-panel half">' +
    '<div class="panel-head"><div><h3>Overdue</h3><p class="muted small">Past expiry date</p></div>' +
     '<span class="pill exp">' + overdue.length + '</span></div>' +
    '<ul class="inventory-list compact">' + overdueHtml + '</ul>' +
   '</section>' +

   '<section class="card dash-panel">' +
    '<div class="panel-head"><div><h3>Expiry timeline</h3><p class="muted small">Products by expiry month</p></div></div>' +
    '<div class="bars">' + trendHtml + '</div>' +
   '</section>' +
  '</div>';

 page.querySelectorAll("[data-go]").forEach(function (btn) {
  btn.addEventListener("click", function () { A().navigate(btn.getAttribute("data-go")); });
 });
}
window.Pages = window.Pages || {};
window.Pages.dashboard = render;
})();
