/* settings.js - user preferences, reminder channels and data export.
  Only user-facing options are shown: no developer diagnostics, no accessibility
  switches that merely duplicate browser settings. */
(function () {
 "use strict";

  var CATS = ["Medicine", "Food", "Cosmetics", "Other"];
  var TIMEZONES = [
   "UTC", "Asia/Kolkata", "Asia/Dubai", "Asia/Singapore", "Asia/Tokyo",
   "Europe/London", "Europe/Berlin", "Europe/Paris", "Africa/Nairobi",
   "America/New_York", "America/Chicago", "America/Denver",
   "America/Los_Angeles", "America/Sao_Paulo", "Australia/Sydney"
  ];

  function detectedTimezone() {
   try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
   } catch (e) {
    return "UTC";
   }
  }

 function A() { return window.App; }
 function esc(s) { return A().esc(s); }
 function badge(ok, text, kind) {
  return '<span class="badge-status ' + (ok ? (kind || "safe") : "soon") + '">' + esc(text) + '</span>';
 }

 async function loadSettings(host) {
  var formBox = host.querySelector("[data-settings-form]");
  if (!formBox) return;
  formBox.innerHTML = '<div class="loading-state"><div class="spinner"></div><p>Loading settings\u2026</p></div>';

  try {
   var results = await Promise.all([
    window.Api.get("/api/settings"),
    window.Api.get("/api/settings/notification-channels")
   ]);
   var s = results[0];
   var channels = results[1];
   var email = channels.email || {};
   var sms = channels.sms || {};
   var detected = detectedTimezone();
   var currentTz = (s.timezone && s.timezone !== "UTC") ? s.timezone : detected;
   var tzOptions = TIMEZONES.slice();
   if (tzOptions.indexOf(currentTz) === -1) tzOptions.unshift(currentTz);

   formBox.innerHTML =
    '<form class="stack" style="gap: 1.2rem;" data-sform>' +
     '<div class="card">' +
      '<h3>Expiry & Reminder Timing</h3>' +
      '<p class="muted small">Choose when products count as expiring soon and when reminders are due.</p>' +
      '<div class="grid cols-2" style="margin-top: .8rem;">' +
       '<div>' +
        '<label for="st-soon">"Expiring Soon" window (days) *</label>' +
        '<input id="st-soon" type="number" min="1" max="180" required value="' + (s.expiry_soon_days || 30) + '">' +
        '<span class="tiny muted">Products expiring within this window are shown as EXPIRING SOON.</span>' +
       '</div>' +
       '<div>' +
        '<label for="st-days">Reminder offsets (days before expiry) *</label>' +
        '<input id="st-days" type="text" required value="' + esc((s.reminder_days || []).join(", ") || "30, 15, 7, 3, 1") + '" placeholder="30, 15, 7, 3, 1">' +
        '<span class="tiny muted">Comma-separated. Only the nearest due offset fires per check.</span>' +
       '</div>' +
      '</div>' +
      '<div class="grid cols-2" style="margin-top: .8rem;">' +
       '<div>' +
        '<label for="st-cat">Default category for new products</label>' +
        '<select id="st-cat">' +
         (function () {
          var list = CATS.slice();
          if (s.default_category && list.indexOf(s.default_category) < 0) {
           list.unshift(s.default_category);
          }
          return list.map(function (c) {
           return '<option value="' + c + '"' + (s.default_category === c ? ' selected' : '') + '>' + c + '</option>';
          }).join("");
         })() +
        '</select>' +
       '</div>' +
       '<div>' +
        '<label for="st-arch">Auto-archive policy (days after expiry)</label>' +
        '<input id="st-arch" type="number" min="1" max="365" value="' + (s.archive_policy_days || 30) + '">' +
        '<span class="tiny muted">Expired products older than this may be archived by maintenance.</span>' +
       '</div>' +
      '</div>' +
      '<div class="grid cols-2" style="margin-top: .8rem;">' +
       '<div>' +
        '<label for="st-tz">Timezone</label>' +
        '<input id="st-tz" type="text" list="st-tz-list" value="' + esc(currentTz) + '" placeholder="Asia/Kolkata">' +
        '<datalist id="st-tz-list">' +
         tzOptions.map(function (tz) {
          return '<option value="' + esc(tz) + '"></option>';
         }).join("") +
        '</datalist>' +
        '<span class="tiny muted">Expiry status and reminders use this local calendar day. Browser suggests ' + esc(detected) + '.</span>' +
       '</div>' +
      '</div>' +
     '</div>' +

     '<div class="card">' +
      '<h3>Notification Channels</h3>' +
      '<p class="muted small">In-app reminders always work and need no external account. External channels appear only when this server has a working provider configured.</p>' +
      '<div class="stack" style="margin-top: .8rem; gap: .7rem;">' +
       '<label class="check"><input id="st-inapp" type="checkbox" ' + (s.inapp_notifications ? 'checked' : '') + '> In-app notification bell and notification feed</label>' +
       (email.configured
        ? '<label class="check"><input id="st-email" type="checkbox" ' + (s.email_reminders_enabled ? 'checked' : '') + '> Email reminders</label>' +
         '<div class="card soft" style="padding: .7rem; margin-left: 1.5rem;">' +
          '<div class="row between"><strong class="small">Email delivery</strong>' + badge(true, "CONFIGURED") + '</div>' +
          '<p class="tiny muted" style="margin: .3rem 0 0;">Recipient: ' + esc(email.recipient || "account email") + '<br>SMTP accepts messages from this server; final delivery still depends on the mail provider.</p>' +
          '<div class="row" style="margin-top: .5rem;"><button class="btn small" type="button" data-test-email>Send test email</button></div>' +
         '</div>' : '<div class="form-note">Email delivery is not configured on this server. In-app reminders remain fully active. Configure SMTP settings to enable email delivery.</div>') +
       (sms.configured
        ? '<label class="check"><input id="st-sms" type="checkbox" ' + (s.sms_reminders_enabled ? 'checked' : '') + '> SMS expiry alerts</label>' +
         '<div class="card soft" style="padding: .7rem; margin-left: 1.5rem;">' +
          '<div class="row between"><strong class="small">SMS delivery</strong>' + badge(true, "CONFIGURED") + '</div>' +
          '<p class="tiny muted" style="margin: .3rem 0 0;">Verified phone: ' +
           (sms.verified ? esc(sms.recipient || "yes") : "not verified") + '<br>' + esc(sms.note || "") + '</p>' +
         '</div>' : '<div class="form-note">SMS delivery is not configured. This deployment supports in-app alerts only. Configure SMS provider settings to enable SMS delivery.</div>') +
       '<label class="check"><input id="st-browser" type="checkbox" ' + (s.browser_notifications ? 'checked' : '') + '> Browser notifications while this tab is open (permission required)</label>' +
      '</div>' +
      '<p class="tiny muted" style="margin-top: .6rem;">No external delivery is reported as successful unless the provider accepted the message. In-app notifications are stored persistently.</p>' +
     '</div>' +

     '<div class="card">' +
      '<h3>Appearance</h3>' +
      '<p class="muted small">Pick a colour theme. Your choice is remembered on this device and in your account.</p>' +
      '<div class="grid cols-2" style="margin-top: .8rem; align-items: end;">' +
       '<div>' +
        '<label for="st-theme">Theme</label>' +
        '<select id="st-theme">' +
         '<option value="light"' + (s.theme === "light" || s.theme === "auto" ? ' selected' : '') + '>Light</option>' +
         '<option value="dark"' + (s.theme === "dark" ? ' selected' : '') + '>Dark</option>' +
        '</select>' +
       '</div>' +
       '<div><button class="btn small" type="button" data-reset-theme>Reset theme to light</button></div>' +
      '</div>' +
     '</div>' +

     '<p data-st-err class="form-error" role="alert" hidden></p>' +
     '<div class="row between">' +
      '<button class="btn primary" type="submit" data-submitsave>Save preferences</button>' +
      '<button class="btn" type="button" data-export-data>Export my data (JSON)</button>' +
     '</div>' +
    '</form>';

   var sForm = formBox.querySelector("[data-sform]");
   var errEl = formBox.querySelector("[data-st-err]");
   var btnSubmit = formBox.querySelector("[data-submitsave]");
   var btnExport = formBox.querySelector("[data-export-data]");

   sForm.addEventListener("submit", async function (e) {
    e.preventDefault();
    errEl.hidden = true;

    var parsedOffsets = formBox.querySelector("#st-days").value.split(",").map(function (x) {
     return parseInt(x.trim(), 10);
    }).filter(function (x) { return !isNaN(x) && x > 0 && x <= 3650; });
    var soon = parseInt(formBox.querySelector("#st-soon").value, 10);
    var archive = parseInt(formBox.querySelector("#st-arch").value, 10);
    if (!parsedOffsets.length) {
     errEl.textContent = "Please enter at least one reminder offset in days.";
     errEl.hidden = false;
     return;
    }
    if (!soon || soon < 1 || soon > 180) {
     errEl.textContent = "The expiring-soon window must be between 1 and 180 days.";
     errEl.hidden = false;
     return;
    }
    if (!archive || archive < 1 || archive > 365) {
     errEl.textContent = "The archive policy must be between 1 and 365 days.";
     errEl.hidden = false;
     return;
    }

    var emailEl = formBox.querySelector("#st-email");
    var smsEl = formBox.querySelector("#st-sms");
    var tz = (formBox.querySelector("#st-tz").value || "").trim();
    if (!tz) {
     errEl.textContent = "Please enter your timezone (for example Asia/Kolkata).";
     errEl.hidden = false;
     return;
    }
    var payload = {
     expiry_soon_days: soon,
     reminder_days: parsedOffsets,
     timezone: tz,
     default_category: formBox.querySelector("#st-cat").value,
     archive_policy_days: archive,
     email_reminders_enabled: emailEl ? emailEl.checked : false,
     sms_reminders_enabled: smsEl ? smsEl.checked : false,
     browser_notifications: formBox.querySelector("#st-browser").checked,
     inapp_notifications: formBox.querySelector("#st-inapp").checked,
     theme: formBox.querySelector("#st-theme").value
    };

    btnSubmit.disabled = true;
    btnSubmit.textContent = "Saving\u2026";
    try {
     await window.Api.patch("/api/settings", payload);
     A().toast("Settings saved.", "success");
     await A().applyPrefs();
     loadSettings(host);
    } catch (err) {
     errEl.textContent = A().errMsg(err);
     errEl.hidden = false;
    } finally {
     btnSubmit.disabled = false;
     btnSubmit.textContent = "Save preferences";
    }
   });

   formBox.querySelector("[data-reset-theme]").addEventListener("click", async function () {
    if (!await A().confirmDlg("Reset theme", "Switch back to the light theme? Other settings stay unchanged.", "Reset")) return;
    try {
     await window.Api.patch("/api/settings", { theme: "light" });
     await A().applyPrefs();
     A().toast("Theme reset to light.", "success");
     loadSettings(host);
    } catch (err) {
     A().toast(A().errMsg(err), "error");
    }
   });

   var testBtn = formBox.querySelector("[data-test-email]");
   if (testBtn) {
    testBtn.addEventListener("click", async function () {
     testBtn.disabled = true;
     testBtn.textContent = "Sending\u2026";
     try {
      var r = await window.Api.post("/api/notifications/email/test", {});
      A().toast(r.sent ? "Test email accepted by the SMTP server." : (r.message || "Test email failed."),
           r.sent ? "success" : "error");
      loadSettings(host);
     } catch (err) {
      A().toast(A().errMsg(err), "error");
     } finally {
      testBtn.disabled = false;
      testBtn.textContent = "Send test email";
     }
    });
   }

   btnExport.addEventListener("click", async function () {
    btnExport.disabled = true;
    try {
     await window.Api.download("/api/settings/export", "expirysense-export.json");
     A().toast("Your data was downloaded.", "success");
    } catch (err) {
     A().toast(A().errMsg(err), "error");
    } finally { btnExport.disabled = false; }
   });
  } catch (err) {
   formBox.innerHTML = A().errorBox(A().errMsg(err), true);
   var retry = formBox.querySelector("[data-retry]");
   if (retry) retry.addEventListener("click", function () { loadSettings(host); });
  }
 }

 async function render(page) {
  page.innerHTML =
   '<h2>Settings</h2>' +
   '<p class="muted">Reminder timing, notification channels, theme and data export.</p>' +
   '<div data-settings-form style="margin-top: 1rem;"></div>';
  await loadSettings(page);
 }

 window.Pages = window.Pages || {};
 window.Pages.settings = render;
})();
