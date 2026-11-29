/* app.js - shell: login-first gate, hash router, shared helpers, bell, logout. */
(function () {
"use strict";
var page = null;
var booted = false;
var currentRoute = "";
var ROUTES = ["dashboard", "products", "scan", "notifications", "reports", "settings", "profile"];
function $(id) { return document.getElementById(id); }
function esc(s) {
 return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
  return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
 });
}
function fmtDate(v) {
 if (!v) return "\u2014";
 var d = new Date(String(v).length <= 10 ? String(v) + "T00:00:00" : v);
 return isNaN(d) ? esc(v) : d.toLocaleDateString("en-IN", { timeZone: "Asia/Kolkata", day: "2-digit", month: "short", year: "numeric" });
}
function fmtDT(v) {
 if (!v) return "\u2014";
 var d = new Date(v);
 return isNaN(d) ? esc(v) : d.toLocaleString("en-IN", { timeZone: "Asia/Kolkata" });
}
function daysLeft(exp) {
 if (!exp) return null;
 var e = new Date(String(exp).length <= 10 ? String(exp) + "T00:00:00" : exp);
 if (isNaN(e)) return null;
 try {
  var nowParts = new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Kolkata", year: "numeric", month: "2-digit", day: "2-digit" }).format(new Date());
  var t = new Date(nowParts + "T00:00:00");
  return Math.round((e.getTime() - t.getTime()) / 86400000);
 } catch (_) {
  var d = new Date(); d.setHours(0, 0, 0, 0);
  return Math.round((e.getTime() - d.getTime()) / 86400000);
 }
}
function badge(st) {
 var m = { SAFE: ["safe", "SAFE"], EXPIRING_SOON: ["soon", "EXPIRING SOON"], EXPIRED: ["exp", "EXPIRED"], VERIFICATION_REQUIRED: ["ver", "NEEDS CHECK"] };
 var x = m[st] || ["ver", esc(st || "\u2014")];
 return '<span class="badge-status ' + x[0] + '">' + x[1] + "</span>";
}
function scoreChip(score) {
 if (score == null) return '<span class="muted">\u2014</span>';
 var cls = score >= 80 ? "safe" : (score >= 50 ? "soon" : "exp");
 return '<span class="score-chip ' + cls + '">' + score + "/100</span>";
}
function toast(msg, kind) {
 var root = $("toast-root");
 if (!root) { try { alert(msg); } catch (_) {} return; }
 var el = document.createElement("div");
 el.className = "toast " + (kind || "info");
 el.textContent = msg;
 root.appendChild(el);
 while (root.children.length > 4) root.removeChild(root.firstChild);
 setTimeout(function () { el.classList.add("out"); setTimeout(function () { el.remove(); }, 320); }, 3800);
}
var modalResolve = null;
function confirmDlg(title, body, okLabel) {
 $("modal-title").textContent = title || "Confirm";
 $("modal-body").textContent = body || "";
 $("modal-confirm").textContent = okLabel || "Confirm";
 $("modal-root").classList.remove("hidden");
 return new Promise(function (resolve) { modalResolve = resolve; });
}
function closeModal(val) {
 $("modal-root").classList.add("hidden");
 if (modalResolve) { var r = modalResolve; modalResolve = null; r(val); }
}
function loading(msg) {
 page.innerHTML = '<div class="loading-state"><div class="spinner" aria-hidden="true"></div><p>' + esc(msg || "Loading\u2026") + "</p></div>";
}
function emptyBox(msg) { return '<div class="empty">' + esc(msg) + "</div>"; }
function errorBox(msg, retry) {
 return '<div class="alert error" role="alert">' + esc(msg) + (retry ? ' <button class="btn small" type="button" data-retry>Retry</button>' : "") + "</div>";
}
function errMsg(e) {
 if (!e) return "Something went wrong.";
 if (e.sessionExpired) return "Your session has expired. Please sign in again.";
 return e.message || "Request failed.";
}
function currentRouteName() {
 var h = (location.hash || "").replace(/^#\/?/, "").split("?")[0].split("/")[0];
 return ROUTES.indexOf(h) >= 0 ? h : "dashboard";
}
function showAuth() {
 document.getElementById("auth-view").classList.remove("hidden");
 document.getElementById("app-view").classList.add("hidden");
}
function showApp() {
 document.getElementById("auth-view").classList.add("hidden");
 document.getElementById("app-view").classList.remove("hidden");
 applyPrefs();
 refreshBell();
}
function navigate(route) {
 if (ROUTES.indexOf(route) < 0) route = "dashboard";
 if ((location.hash || "") !== "#/" + route) location.hash = "#/" + route;
 else render();
}
async function applyPrefs() {
 var prefs = null;
 try { prefs = await window.Api.get("/api/settings"); } catch (_) { return; }
 var doc = document.documentElement;
 var theme = prefs.theme || "light";
 if (theme === "auto") theme = (window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches) ? "dark" : "light";
 doc.setAttribute("data-theme", theme);
 try { localStorage.setItem("es_theme", theme); } catch (_) {}
 if (prefs.high_contrast) doc.setAttribute("data-contrast", "high"); else doc.removeAttribute("data-contrast");
 if (prefs.large_text) doc.setAttribute("data-large-text", "1"); else doc.removeAttribute("data-large-text");
 if (prefs.reduce_motion) doc.setAttribute("data-reduce-motion", "1"); else doc.removeAttribute("data-reduce-motion");
 document.body.classList.toggle("simple-mode", !!prefs.simple_mode);
}
async function checkBrowserNotifications() {
 if (!("Notification" in window) || Notification.permission !== "granted") return;
 try {
  var r = await window.Api.get("/api/notifications?unread_only=true&page_size=10");
  var items = (r && r.items) || [];
  items.forEach(function (n) {
   var key = "es_bnotif_" + n.id;
   if (!sessionStorage.getItem(key)) {
    sessionStorage.setItem(key, "1");
    try {
     var notif = new Notification(n.title, {
      body: n.body,
      icon: "assets/apple-touch-icon.png",
      tag: n.dedupe_key || ("notif-" + n.id)
     });
     notif.onclick = function () {
      window.focus();
      navigate("notifications");
     };
    } catch (_) {}
   }
  });
 } catch (_) {}
}

async function refreshBell() {
 var badge = document.getElementById("bell-count");
 if (!badge) return;
 try {
  var r = await window.Api.get("/api/notifications/unread-count");
  var n = (r && r.unread) || 0;
  badge.textContent = n > 99 ? "99+" : String(n);
  badge.classList.toggle("hidden", n <= 0);
  if (n > 0) checkBrowserNotifications();
 } catch (_) { badge.classList.add("hidden"); }
}
function markNav(route) {
 document.querySelectorAll(".nav-link[data-route]").forEach(function (a) {
  var on = a.getAttribute("data-route") === route;
  a.classList.toggle("active", on);
  if (on) a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current");
 });
}
function closeSidebar() {
 document.getElementById("sidebar").classList.remove("open");
 document.getElementById("sidebar-backdrop").classList.add("hidden");
 document.getElementById("menu-toggle").setAttribute("aria-expanded", "false");
}
async function render() {
 // Handle password recovery link (from Supabase Auth or local reset token)
 if (location.hash.includes("reset-password") || location.hash.includes("type=recovery")) {
  showAuth();
  var matchToken = location.hash.match(/[?&]token=([^&]+)/);
  var token = matchToken ? decodeURIComponent(matchToken[1]) : "";
  var authCard = document.querySelector(".auth-card");
  if (window.Auth && typeof window.Auth.showSetNewPasswordPanel === "function") {
   window.Auth.showSetNewPasswordPanel(authCard, token);
  }
  return;
 }

 var route = currentRouteName();
 currentRoute = route;
 markNav(route);
 closeSidebar();
 loading("Loading\u2026");
 try {
  var me = await window.Auth.fetchMe();
  if (!me) { showAuth(); return; }
  showApp();
  var label = document.getElementById("topbar-user");
  if (label) label.textContent = me.full_name ? me.full_name + " \u00b7 " + me.email : me.email;
  var avatar = document.getElementById("user-avatar");
  if (avatar) {
   var source = (me.full_name || me.email || "ES").trim();
   var parts = source.split(/\s+/);
   avatar.textContent = (parts.length > 1 ? parts[0][0] + parts[parts.length - 1][0] : source.slice(0, 2)).toUpperCase();
  }
 } catch (_) { showAuth(); return; }
 var fn = (window.Pages || {})[route];
 if (typeof fn !== "function") {
  page.innerHTML = errorBox("Page '" + route + "' is not available.", false);
  return;
 }
 try { await fn(page); }
 catch (e) {
  if (e && e.sessionExpired) { showAuth(); toast("Session expired \u2014 please sign in again.", "error"); return; }
  page.innerHTML = "<h2>" + esc(route.charAt(0).toUpperCase() + route.slice(1)) + "</h2>" + errorBox(errMsg(e), true);
  var b = page.querySelector("[data-retry]");
  if (b) b.addEventListener("click", function () { render(); });
 }
 try { page.focus({ preventScroll: true }); } catch (_) {}
 if (window.Camera && route !== "scan" && window.Camera.active()) { try { window.Camera.stop(); } catch (_) {} }
}
function boot() {
 if (booted) return;
 booted = true;
 // Apply cached theme synchronously before any API call to avoid flash of wrong theme
 try {
  var cachedTheme = localStorage.getItem("es_theme");
  if (cachedTheme) document.documentElement.setAttribute("data-theme", cachedTheme);
 } catch (_) {}
 page = document.getElementById("page");
 document.getElementById("modal-cancel").addEventListener("click", function () { closeModal(false); });
 document.getElementById("modal-confirm").addEventListener("click", function () { closeModal(true); });
 document.getElementById("menu-toggle").addEventListener("click", function () {
  var sb = document.getElementById("sidebar");
  var open = sb.classList.toggle("open");
  document.getElementById("sidebar-backdrop").classList.toggle("hidden", !open);
  this.setAttribute("aria-expanded", String(open));
 });
 document.getElementById("sidebar-backdrop").addEventListener("click", closeSidebar);
 document.getElementById("logout-btn").addEventListener("click", function () { window.Auth.logout(); });
 document.getElementById("bell-btn").addEventListener("click", function () { navigate("notifications"); });
 window.Auth.bindAuthForms();
 window.addEventListener("hashchange", render);
 setInterval(refreshBell, 60000);
 render();
}
window.App = {
 esc: esc, fmtDate: fmtDate, fmtDT: fmtDT, daysLeft: daysLeft, badge: badge,
 scoreChip: scoreChip, toast: toast, confirmDlg: confirmDlg, loading: loading,
 emptyBox: emptyBox, errorBox: errorBox, errMsg: errMsg, navigate: navigate,
 showAuth: showAuth, showApp: showApp, render: render, refreshBell: refreshBell, checkBrowserNotifications: checkBrowserNotifications,
 applyPrefs: applyPrefs, currentRoute: function () { return currentRoute; }
};
document.addEventListener("DOMContentLoaded", boot);
})();
