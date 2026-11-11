/* notifications.js — Real notifications list, unread counters, and automated reminder scheduling status. */
(function () {
 "use strict";

 var st = { unreadOnly: false, page: 1, pageSize: 25 };

 function A() { return window.App; }
 function esc(s) { return A().esc(s); }

 async function reload(host) {
  var listBox = host.querySelector("[data-notif-list]");
  var statusBox = host.querySelector("[data-scheduler-status]");
  if (!listBox) return;

  listBox.innerHTML = '<div class="loading-state"><div class="spinner"></div><p>Loading notifications…</p></div>';

  // Fetch notifications and status concurrently
  try {
   var q = new URLSearchParams({
    unread_only: String(st.unreadOnly),
    page: String(st.page),
    page_size: String(st.pageSize)
   });
   var [data, remStatus] = await Promise.all([
    window.Api.get("/api/notifications?" + q.toString()),
    window.Api.get("/api/notifications/reminders/status").catch(function () { return null; })
   ]);

   renderStatusCard(statusBox, remStatus);

   var items = data.items || [];
   if (!items.length) {
    listBox.innerHTML = A().emptyBox(st.unreadOnly ? "No unread notifications." : "No notifications in your history yet.");
    return;
   }

   var html = '<div class="stack" style="gap: .7rem;">';
   items.forEach(function (n) {
    var levelClass = n.level === "error" || n.level === "danger" ? "exp" : (n.level === "warn" || n.level === "warning" ? "soon" : "safe");
    html +=
     '<div class="card" style="border-left: 4px solid var(--' + (n.level === "error" ? 'danger' : (n.level === "warning" ? 'warning' : 'primary')) + '); padding: .8rem 1rem;' + (n.is_read ? 'opacity: 0.8;' : '') + '" data-id="' + n.id + '">' +
      '<div class="row between">' +
       '<div class="row gap">' +
        '<span class="badge-status ' + levelClass + '">' + esc(n.kind || "alert") + '</span>' +
        '<strong>' + esc(n.title) + '</strong>' +
       '</div>' +
       '<span class="muted tiny">' + A().fmtDT(n.created_at) + '</span>' +
      '</div>' +
      '<p style="margin: .4rem 0 .5rem; font-size: .92rem;">' + esc(n.body) + '</p>' +
      '<div class="row between">' +
       (n.product_id ? '<a href="#/scan" class="small">View in Scan page</a>' : '<span></span>') +
       (!n.is_read ? '<button class="btn small" type="button" data-markread="' + n.id + '">Mark as read</button>' : '<span class="muted tiny">✓ Read</span>') +
      '</div>' +
     '</div>';
   });
   html += '</div>';

   if (data.total > st.pageSize) {
    var totalPages = Math.ceil(data.total / st.pageSize);
    html +=
     '<div class="row center" style="margin-top: 1rem;">' +
      '<button class="btn small" data-prev ' + (st.page <= 1 ? 'disabled' : '') + '>← Previous</button>' +
      '<span class="small muted">Page ' + st.page + ' of ' + totalPages + '</span>' +
      '<button class="btn small" data-next ' + (st.page >= totalPages ? 'disabled' : '') + '>Next →</button>' +
     '</div>';
   }

   listBox.innerHTML = html;

   // Event bindings
   listBox.querySelectorAll("[data-markread]").forEach(function (btn) {
    btn.addEventListener("click", async function () {
     var id = btn.getAttribute("data-markread");
     try {
      await window.Api.post("/api/notifications/" + id + "/read", {});
      A().refreshBell();
      reload(host);
     } catch (err) {
      A().toast(A().errMsg(err), "error");
     }
    });
   });

   var prevBtn = listBox.querySelector("[data-prev]");
   var nextBtn = listBox.querySelector("[data-next]");
   if (prevBtn) prevBtn.addEventListener("click", function () { st.page = Math.max(1, st.page - 1); reload(host); });
   if (nextBtn) nextBtn.addEventListener("click", function () { st.page = st.page + 1; reload(host); });

  } catch (err) {
   listBox.innerHTML = A().errorBox(A().errMsg(err), true);
   var rBtn = listBox.querySelector("[data-retry]");
   if (rBtn) rBtn.addEventListener("click", function () { reload(host); });
  }
 }

 function renderStatusCard(box, st) {
  if (!box) return;
  if (!st) {
   box.innerHTML = "";
   return;
  }

  var sched = st.scheduler || {};
  var email = st.email || {};
  var isRunning = sched.running && sched.enabled;

  var hasNotifApi = ("Notification" in window);
  var notifPerm = hasNotifApi ? Notification.permission : "unsupported";
  var browserBtnText = "Enable browser alerts";
  var browserBtnCls = "btn small";
  if (notifPerm === "granted") {
    browserBtnText = "✓ Browser alerts active";
    browserBtnCls = "btn small safe";
  } else if (notifPerm === "denied") {
    browserBtnText = "⚠️ Browser alerts blocked";
    browserBtnCls = "btn small muted";
  }

  box.innerHTML =
   '<div class="card soft" style="margin-bottom: 1rem;">' +
    '<div class="row between">' +
     '<strong>Automated Reminder Engine Status</strong>' +
     '<span class="badge-status ' + (isRunning ? 'safe' : 'soon') + '">' + (isRunning ? 'ACTIVE (INTERVAL: ' + (sched.interval_minutes || 15) + 'M)' : 'DISABLED') + '</span>' +
    '</div>' +
    '<div class="summary-stats-grid" style="margin: .85rem 0;">' +
     '<div class="summary-stat-box info">' +
      '<span class="stat-label">Scheduler Runs</span>' +
      '<strong class="stat-num" style="font-size: 1.25rem;">' + (sched.runs || 0) + ' <span style="font-size: .85rem; font-weight: normal; color: var(--muted);">(' + (sched.created_notifications || 0) + ' sent)</span></strong>' +
     '</div>' +
     '<div class="summary-stat-box safe">' +
      '<span class="stat-label">Real User Email Alerts</span>' +
      '<strong class="stat-num" style="font-size: 1.1rem; color: var(--text);">' + (email.configured ? 'Configured & Active' : 'SMTP Missing (In-App Only)') + '</strong>' +
     '</div>' +
     '<div class="summary-stat-box warning">' +
      '<span class="stat-label">Reminder Thresholds</span>' +
      '<strong class="stat-num" style="font-size: 1.1rem; color: var(--text);">' + ((st.user_reminder_days || []).join(", ") || "30, 7, 3, 1, 0") + ' days</strong>' +
     '</div>' +
    '</div>' +
    '<div class="row gap" style="margin-top: .8rem; flex-wrap: wrap;">' +
     '<button class="btn small primary" type="button" data-run-now>⚡ Check reminders now</button>' +
     '<button class="' + browserBtnCls + '" type="button" data-enable-browser-notif>' + browserBtnText + '</button>' +
    '</div>' +
   '</div>';

  var btnRun = box.querySelector("[data-run-now]");
    var btnBrowser = box.querySelector("[data-enable-browser-notif]");

    btnRun.addEventListener("click", async function () {
     btnRun.disabled = true;
     btnRun.textContent = "Checking products…";
     try {
      var res = await window.Api.post("/api/notifications/reminders/run", {});
      var ct = (res.result && res.result.created) || 0;
      A().toast("Reminder check completed: " + ct + " alert(s) processed.", "success");
      A().refreshBell();
      reload(box.closest(".page"));
     } catch (err) {
      A().toast(A().errMsg(err), "error");
     } finally {
      btnRun.disabled = false;
      btnRun.textContent = "⚡ Check reminders now";
     }
    });

    btnBrowser.addEventListener("click", async function () {
     if (!("Notification" in window)) {
      A().toast("This browser does not support desktop notifications.", "info");
      return;
     }
     if (Notification.permission === "granted") {
      A().toast("Browser notifications are already enabled and active for this site.", "success");
      new Notification("ExpirySense AI", { body: "Browser notifications are active!" });
      return;
     }
     if (Notification.permission === "denied") {
      A().toast("Notifications are blocked in your browser settings. To allow alerts, click the lock/settings icon in your browser address bar and enable Notifications.", "error");
      return;
     }
     try {
      var perm = await Notification.requestPermission();
      if (perm === "granted") {
       await window.Api.post("/api/settings/notifications/browser", {});
       new Notification("ExpirySense AI", { body: "Browser notifications are now active!" });
       A().toast("Browser notifications enabled!", "success");
       reload(box.closest(".page"));
      } else {
       A().toast("Notification permission was " + perm + ". Alerts remain available in-app.", "info");
       reload(box.closest(".page"));
      }
     } catch (err) {
      A().toast(A().errMsg(err), "error");
     }
    });
 }

 async function render(page) {
  page.innerHTML =
   '<h2>Notifications & Expiry Alerts</h2>' +
   '<p class="muted">Automated reminder feed for products approaching or past their verified expiry dates.</p>' +
   '<div data-scheduler-status></div>' +
   '<div class="card filters" style="margin-bottom: 1rem;">' +
    '<div class="row between">' +
     '<div class="row gap">' +
      '<label class="check">' +
       '<input type="checkbox" id="n-unread" ' + (st.unreadOnly ? 'checked' : '') + '> Show unread only' +
      '</label>' +
     '</div>' +
     '<div class="row gap">' +
      '<button class="btn small" id="n-markall" type="button">✓ Mark all as read</button>' +
      '<button class="btn small" id="n-refresh" type="button"> Refresh</button>' +
     '</div>' +
    '</div>' +
   '</div>' +
   '<div data-notif-list></div>';

  var unreadCheck = page.querySelector("#n-unread");
  var markAllBtn = page.querySelector("#n-markall");
  var refreshBtn = page.querySelector("#n-refresh");

  unreadCheck.addEventListener("change", function (e) {
   st.unreadOnly = e.target.checked;
   st.page = 1;
   reload(page);
  });

  markAllBtn.addEventListener("click", async function () {
   try {
    await window.Api.post("/api/notifications/read-all", {});
    A().toast("All notifications marked as read.", "success");
    A().refreshBell();
    reload(page);
   } catch (err) {
    A().toast(A().errMsg(err), "error");
   }
  });

  refreshBtn.addEventListener("click", function () {
   reload(page);
  });

  await reload(page);
 }

 window.Pages = window.Pages || {};
 window.Pages.notifications = render;
})();
