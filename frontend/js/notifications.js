/* notifications.js — Real notifications list, unread counters, reminder scheduling status, and email test. */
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

    box.innerHTML =
      '<div class="card soft" style="margin-bottom: 1rem;">' +
        '<div class="row between">' +
          '<strong>⚙️ Automated Reminder Engine Status</strong>' +
          '<span class="badge-status ' + (isRunning ? 'safe' : 'soon') + '">' + (isRunning ? 'ACTIVE (INTERVAL: ' + (sched.interval_minutes || 15) + 'M)' : 'DISABLED') + '</span>' +
        '</div>' +
        '<div class="grid cols-3" style="gap: .7rem; margin-top: .6rem;">' +
          '<div>' +
            '<span class="tiny muted uppercase">Scheduler Runs</span><br>' +
            '<strong>' + (sched.runs || 0) + ' runs (' + (sched.created_notifications || 0) + ' sent)</strong>' +
          '</div>' +
          '<div>' +
            '<span class="tiny muted uppercase">Email Delivery</span><br>' +
            '<strong>' + (email.configured ? 'Configured (' + esc(email.host || "") + ')' : 'Not configured (Local in-app only)') + '</strong>' +
          '</div>' +
          '<div>' +
            '<span class="tiny muted uppercase">Active Reminder Thresholds</span><br>' +
            '<strong>' + ((st.user_reminder_days || []).join(", ") || "30, 15, 7, 3, 1") + ' days</strong>' +
          '</div>' +
        '</div>' +
        '<div class="row gap" style="margin-top: .8rem;">' +
          '<button class="btn small" type="button" data-run-now>⚡ Check & Trigger Reminders Now</button>' +
          '<button class="btn small" type="button" data-test-email>✉️ Test SMTP Email</button>' +
          '<button class="btn small" type="button" data-enable-browser-notif>🔔 Enable Browser Push</button>' +
        '</div>' +
      '</div>';

    var btnRun = box.querySelector("[data-run-now]");
    var btnEmail = box.querySelector("[data-test-email]");
    var btnBrowser = box.querySelector("[data-enable-browser-notif]");

    btnRun.addEventListener("click", async function () {
      btnRun.disabled = true;
      btnRun.textContent = "Checking products…";
      try {
        var res = await window.Api.post("/api/notifications/reminders/run", {});
        var ct = (res.result && res.result.created) || 0;
        A().toast("Reminder check finished: " + ct + " new notification(s) created.", "success");
        A().refreshBell();
        reload(box.closest(".page"));
      } catch (err) {
        A().toast(A().errMsg(err), "error");
      } finally {
        btnRun.disabled = false;
        btnRun.textContent = "⚡ Check & Trigger Reminders Now";
      }
    });

    btnEmail.addEventListener("click", async function () {
      btnEmail.disabled = true;
      btnEmail.textContent = "Sending test email…";
      try {
        var res = await window.Api.post("/api/notifications/email/test", {});
        if (res.sent) {
          A().toast("Test email dispatched successfully!", "success");
          reload(box.closest(".page"));
        } else {
          A().toast(res.message || "Email is not configured.", "info");
        }
      } catch (err) {
        var d = err.data && err.data.detail;
        var msg = typeof d === "object" ? (d.message + " " + (d.hint || "")) : A().errMsg(err);
        A().toast(msg, "error");
      } finally {
        btnEmail.disabled = false;
        btnEmail.textContent = "✉️ Test SMTP Email";
      }
    });

    btnBrowser.addEventListener("click", async function () {
      if (!("Notification" in window)) {
        A().toast("This browser does not support desktop notifications.", "info");
        return;
      }
      try {
        var perm = await Notification.requestPermission();
        if (perm === "granted") {
          await window.Api.post("/api/settings/notifications/browser", {});
          new Notification("ExpirySense AI", { body: "Browser notifications are now active!" });
          A().toast("Browser notifications enabled!", "success");
        } else {
          A().toast("Notification permission was " + perm + ".", "info");
        }
      } catch (err) {
        A().toast(A().errMsg(err), "error");
      }
    });
  }

  async function render(page) {
    page.innerHTML =
      '<h2>🔔 Notifications & Expiry Alerts</h2>' +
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
            '<button class="btn small" id="n-refresh" type="button">🔄 Refresh</button>' +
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
