/* dashboard.js - real aggregated data, empty + error states. */
(function () {
"use strict";

function A() { return window.App; }
function esc(s) { return A().esc(s); }

function categoryIcon(category) {
  if (category === "Medicine") return "💊";
  if (category === "Cosmetic" || category === "Cosmetics") return "💄";
  if (category === "Food") return "🥗";
  return "📦";
}

function thumbById(imageId, name, category) {
  if (imageId) {
    return '<img src="' + window.Api.imageUrl(imageId) + '" alt="' + esc(name) + '" loading="lazy" ' +
      'style="width:44px;height:44px;object-fit:cover;border-radius:8px;flex:0 0 auto;">';
  }
  return '<span style="width:44px;height:44px;display:inline-flex;align-items:center;justify-content:center;' +
    'border-radius:8px;background:rgba(127,127,127,.12);flex:0 0 auto;">' + categoryIcon(category) + '</span>';
}

function thumbForProduct(p) {
  var imageId = p && p.images && p.images.length ? p.images[0].id : null;
  return thumbById(imageId, p && p.name, p && p.category);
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
  var suffix = pct == null ? "" : " (" + pct + "%)";
  return '<div class="bar-row"><span>' + esc(label) + '</span>' +
    '<div class="bar-track"><div class="bar-fill" style="width:' + w + '%"></div></div>' +
    "<strong>" + count + suffix + "</strong></div>";
}

function activeItem(p) {
  var days = p.days_remaining != null ? p.days_remaining : A().daysLeft(p.expiry_date);
  return '<li class="row" style="gap:.6rem;padding:.5rem 0;align-items:center;">' +
    thumbForProduct(p) +
    '<div style="flex:1;min-width:0;">' +
      '<div class="row between" style="gap:.4rem;">' +
        '<strong style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">' + esc(p.name) + '</strong>' +
        statusBadge(p.status, days) +
      '</div>' +
      '<span class="muted tiny">' + esc(p.category) + (p.brand ? ' · ' + esc(p.brand) : '') +
        ' · Expiry: ' + A().fmtDate(p.expiry_date) + ' (' + daysText(p.expiry_date, days) + ')' +
        ' · Trust: ' + A().scoreChip(p.trust_score) + '</span>' +
    '</div>' +
  '</li>';
}

function upcomingItem(u) {
  var days = u.days_left;
  return '<li class="row" style="gap:.6rem;padding:.5rem 0;align-items:center;">' +
    thumbById(u.image_id, u.name, u.category) +
    '<div style="flex:1;min-width:0;">' +
      '<div class="row between" style="gap:.4rem;">' +
        '<strong style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">' + esc(u.name) + '</strong>' +
        statusBadge(u.status, days) +
      '</div>' +
      '<span class="muted tiny">' + A().fmtDate(u.expiry_date) + ' · ' + daysText(u.expiry_date, days) +
        ' · ' + (u.reminder_enabled ? 'Reminders on' : 'Reminders off') + '</span>' +
    '</div>' +
  '</li>';
}

function overdueItem(p) {
  var days = p.days_remaining != null ? p.days_remaining : A().daysLeft(p.expiry_date);
  return '<li class="row" style="gap:.6rem;padding:.5rem 0;align-items:center;">' +
    thumbForProduct(p) +
    '<div style="flex:1;min-width:0;">' +
      '<div class="row between" style="gap:.4rem;">' +
        '<strong style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">' + esc(p.name) + '</strong>' +
        A().badge("EXPIRED") +
      '</div>' +
      '<span class="muted tiny">' + esc(p.category) + ' · Expiry: ' + A().fmtDate(p.expiry_date) +
        ' · ' + daysText(p.expiry_date, days) + ' · Trust: ' + A().scoreChip(p.trust_score) + '</span>' +
    '</div>' +
  '</li>';
}

async function render(page) {
  var d;
  try {
    d = await window.Api.get("/api/products/stats/dashboard");
  } catch (e) {
    page.innerHTML = '<h2>Dashboard</h2>' + A().errorBox(A().errMsg(e), true);
    var b = page.querySelector("[data-retry]");
    if (b) b.addEventListener("click", function () { A().render(); });
    return;
  }

  var active = d.active_products || d.recent_products || [];
  var overdue = d.overdue_products || [];
  var upcoming = d.upcoming_reminders || [];

  var cards = [
    ["Total products", d.total, ""], ["Safe", d.safe, "safe"],
    ["Expiring soon", d.expiring_soon, "soon"], ["Expired", d.expired, "exp"],
    ["Needs verification", d.verification_required, "ver"],
  ].map(function (c) {
    return '<div class="stat ' + c[2] + '"><div class="stat-value">' + c[1] + '</div><div class="stat-label">' + c[0] + "</div></div>";
  }).join("");

  var activeHtml = active.length ? active.map(activeItem).join("") :
    '<li class="muted center" style="padding: 1rem 0;">' +
      (overdue.length ? "No active products — all saved products are expired."
                      : "No active products saved yet.") + '</li>';

  var upcomingHtml = upcoming.length ? upcoming.map(upcomingItem).join("") :
    '<li class="muted" style="padding: .5rem 0;">Nothing expiring in the next 30 days.</li>';

  var overdueHtml = overdue.length ? overdue.map(overdueItem).join("") :
    '<li class="muted" style="padding: .5rem 0;">No overdue products.</li>';

  // 3 newest scans strictly enforced
  var rawScans = (d.recent_scans || []).slice(0, 3);
  var recentScansHtml = rawScans.length ? rawScans.map(function (s) {
    var outcomePill = s.outcome === "saved" ? '<span class="pill SAFE" style="font-size: .68rem;">Saved</span>' :
      (s.outcome === "discarded" ? '<span class="pill neutral" style="font-size: .68rem;">Discarded</span>' :
      '<span class="pill neutral" style="font-size: .68rem;">Pending</span>');
    return '<li class="row between" style="padding: .5rem 0; cursor: pointer;" data-scan-id="' + s.id + '">' +
      '<div>' +
        '<strong><a href="#/scan" style="text-decoration: none; color: inherit;">' + esc(s.product_name) + '</a></strong> ' +
        A().badge(s.status) + ' ' + outcomePill + '<br>' +
        '<span class="muted tiny">Scan #' + s.id + ' · ' + A().fmtDT(s.created_at) + (s.expiry_date ? ' · Expiry: ' + A().fmtDate(s.expiry_date) : '') + '</span>' +
      '</div>' +
      '<div>' + A().scoreChip(s.trust_score) + '</div>' +
    '</li>';
  }).join("") : '<li class="muted center" style="padding: 1rem 0;">No scans recorded yet. Use the camera or upload a photo to start scanning.</li>';

  var activity = (d.recent_activity || []).map(function (a) {
    return "<li><span class=\"muted small\">" + A().fmtDT(a.created_at) + "</span> " + esc(a.action) +
      (a.detail ? " — " + esc(a.detail) : "") + "</li>";
  }).join("") || '<li class="muted">No activity yet.</li>';

  var cats = d.category_breakdown || [];
  var catTotal = cats.reduce(function (m, c) { return m + (c.count || 0); }, 0);
  var cmax = cats.reduce(function (m, c) { return Math.max(m, c.count || 0); }, 0);
  var catHtml = cats.length ? cats.map(function (c) {
    var pct = c.percentage != null ? c.percentage
      : (catTotal ? Math.round((c.count * 1000) / catTotal) / 10 : 0);
    return bar(c.category, c.count, cmax, pct);
  }).join("") : '<p class="muted">No data yet.</p>';

  var trends = d.expiry_trends || [];
  var tmax = trends.reduce(function (m, t) { return Math.max(m, t.count); }, 0);
  var trendHtml = trends.length ? trends.map(function (t) { return bar(t.month, t.count, tmax); }).join("")
    : '<p class="muted">No dated products yet.</p>';

  page.innerHTML =
    "<h2>Dashboard</h2>" +
    '<div class="stats">' + cards + "</div>" +
    '<div class="grid-2">' +
      '<section class="card">' +
        '<h3>Quick actions</h3>' +
        '<div class="row" style="margin-bottom: 1rem;">' +
          '<button class="btn primary" data-go="scan" type="button">📷 Scan Product</button>' +
          '<button class="btn" data-go="reports" type="button">📈 Reports</button>' +
          '<button class="btn" data-go="notifications" type="button">🔔 Alerts</button>' +
        '</div>' +
        '<div class="row between" style="margin-top: .8rem;">' +
          '<h3>Recent Scans (Newest 3)</h3>' +
          '<a href="#/scan" class="small muted">Open Scan page →</a>' +
        '</div>' +
        '<ul class="list" style="margin-top: .4rem;">' + recentScansHtml + '</ul>' +
      '</section>' +
      '<section class="card">' +
        '<h3>Active Products <span class="muted small">(' + active.length + ')</span></h3>' +
        '<ul class="list">' + activeHtml + '</ul>' +
        '<h3 style="margin-top: 1.2rem;">Upcoming reminders <span class="muted small">(' + upcoming.length + ')</span></h3>' +
        '<ul class="list">' + upcomingHtml + '</ul>' +
      '</section>' +
      '<section class="card">' +
        '<h3>Overdue / Expired <span class="muted small">(' + overdue.length + ')</span></h3>' +
        '<ul class="list">' + overdueHtml + '</ul>' +
      '</section>' +
      '<section class="card"><h3>Category breakdown</h3><div class="bars">' + catHtml + '</div></section>' +
      '<section class="card"><h3>Expiry trends</h3><div class="bars">' + trendHtml + '</div></section>' +
      '<section class="card"><h3>Recent activity</h3><ul class="list">' + activity + '</ul></section>' +
    '</div>';

  page.querySelectorAll("[data-scan-id]").forEach(function (el) {
    el.addEventListener("click", function () { A().navigate("scan"); });
  });
  page.querySelectorAll("[data-go]").forEach(function (btn) {
    btn.addEventListener("click", function () { A().navigate(btn.getAttribute("data-go")); });
  });
}
window.Pages = window.Pages || {};
window.Pages.dashboard = render;
})();
