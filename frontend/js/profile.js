/* profile.js — User profile details, account metadata, full name updates, and secure password changes. */
(function () {
  "use strict";

  function A() { return window.App; }
  function esc(s) { return A().esc(s); }

  function getInitials(user) {
    var source = ((user && user.full_name) || (user && user.email) || "ES").trim();
    var parts = source.split(/\s+/);
    return (parts.length > 1 ? parts[0][0] + parts[parts.length - 1][0] : source.slice(0, 2)).toUpperCase();
  }

  async function loadProfile(host) {
    var box = host.querySelector("[data-profile-box]");
    if (!box) return;
    box.innerHTML = '<div class="loading-state"><div class="spinner"></div><p>Loading profile details...</p></div>';

    try {
      var me = await window.Auth.fetchMe();
      if (!me) {
        A().showAuth();
        return;
      }
      var smsConfigured = false;
      try {
        var channels = await window.Api.get("/api/settings/notification-channels");
        smsConfigured = !!(channels && channels.sms && channels.sms.configured);
      } catch (_) { smsConfigured = false; }

      var initials = getInitials(me);
      var memberDate = me.created_at
        ? new Date(me.created_at).toLocaleDateString(undefined, { year: "numeric", month: "long", day: "numeric" })
        : "Unknown";

      box.innerHTML =
        '<div class="grid cols-2" style="gap: 1.2rem;">' +
          '<div class="card stack" style="gap: 1rem;">' +
            '<h3>Account Information</h3>' +
            '<div class="card soft stack" style="padding: 1rem; gap: .8rem;">' +
              '<div style="display: flex; align-items: center; gap: 1rem;">' +
                '<div style="flex: 0 0 54px; height: 54px; width: 54px; border-radius: var(--radius); background: var(--primary-soft); display: flex; align-items: center; justify-content: center; font-weight: 800; color: var(--primary); font-size: 1.2rem;">' +
                  esc(initials) +
                '</div>' +
                '<div style="flex: 1; min-width: 0;">' +
                  '<strong style="font-size: 1.15rem; display: block;" class="truncate">' + esc(me.full_name || "Account User") + '</strong>' +
                  '<span class="muted small truncate" style="display: block;">' + esc(me.email) + '</span>' +
                  '<span class="badge-status safe" style="margin-top: .35rem; display: inline-flex;">' + (me.is_admin ? "Administrator" : "Standard User") + '</span>' +
                '</div>' +
              '</div>' +
              '<dl class="kv" style="margin-top: .4rem;">' +
                '<dt>User ID</dt><dd>#' + me.id + '</dd>' +
                '<dt>Phone</dt><dd style="display: flex; align-items: center; gap: .5rem;">' +
                  (me.phone ? esc(me.phone) : '<span class="muted">Not configured</span>') + ' ' +
                  '<span class="badge-status ' + (me.phone_verified ? "safe" : "ver") + '">' + (me.phone_verified ? "✓ Verified" : "Unverified") + '</span>' +
                '</dd>' +
                '<dt>Member Since</dt><dd>' + memberDate + '</dd>' +
                '<dt>Session Security</dt><dd>HttpOnly Cookie + CSRF Double Submit</dd>' +
              '</dl>' +
            '</div>' +

            '<form data-pform class="stack">' +
              '<h4>Edit Personal Information</h4>' +
              '<label for="p-name">Full Name</label>' +
              '<input id="p-name" type="text" maxlength="120" value="' + esc(me.full_name || "") + '" placeholder="Jane Doe">' +
              '<p data-perr class="form-error" role="alert" hidden></p>' +
              '<button class="btn primary" type="submit" data-psubmit>Save Profile</button>' +
            '</form>' +

            '<div class="card soft stack" style="margin-top: .5rem; padding: 1rem; gap: .6rem;">' +
              '<h4>Phone & SMS Verification</h4>' +
              '<p class="muted tiny">A verified phone number is required to receive automated SMS alerts.</p>' +
              '<div style="display: flex; gap: .5rem;">' +
                '<input id="p-phone" type="tel" value="' + esc(me.phone || "") + '" placeholder="+91 98765 43210" style="flex: 1;">' +
                '<button class="btn" type="button" data-send-otp-btn>' + (me.phone_verified ? "Update & Re-verify" : "Send OTP") + '</button>' +
              '</div>' +
              '<div data-otp-group class="hidden" style="margin-top: .4rem;">' +
                '<label for="p-otp" class="tiny">Enter 6-digit Code</label>' +
                '<div style="display: flex; gap: .5rem;">' +
                  '<input id="p-otp" type="text" maxlength="6" placeholder="123456" style="flex: 1; letter-spacing: 2px;">' +
                  '<button class="btn primary" type="button" data-verify-otp-btn>Verify Code</button>' +
                '</div>' +
              '</div>' +
              '<p data-phone-err class="form-error" role="alert" hidden></p>' +
              '<p data-phone-success class="form-success muted small" style="color: var(--success);" role="alert" hidden></p>' +
            '</div>' +
          '</div>' +

          '<div class="card stack" style="gap: 1rem;">' +
            '<h3>Change Password</h3>' +
            '<p class="muted small">Update your account password. Must be at least 8 characters.</p>' +
            '<form data-pwform class="stack">' +
              '<label for="pw-curr">Current Password *</label>' +
              '<input id="pw-curr" type="password" required autocomplete="current-password" placeholder="Enter current password">' +
              '<label for="pw-new">New Password *</label>' +
              '<input id="pw-new" type="password" required minlength="8" autocomplete="new-password" placeholder="At least 8 characters">' +
              '<label for="pw-conf">Confirm New Password *</label>' +
              '<input id="pw-conf" type="password" required minlength="8" autocomplete="new-password" placeholder="Re-enter new password">' +
              '<p data-pwerr class="form-error" role="alert" hidden></p>' +
              '<button class="btn primary" type="submit" data-pwsubmit>Update Password</button>' +
            '</form>' +

            '<div style="border-top: 1px solid var(--border); padding-top: 1rem; margin-top: .5rem;">' +
              '<h4>Session Management</h4>' +
              '<p class="muted small">Sign out of your active session on this device.</p>' +
              '<button class="btn danger" type="button" data-logout-btn>Sign Out</button>' +
            '</div>' +
          '</div>' +
        '</div>';

      var pForm = box.querySelector("[data-pform]");
      var pErr = box.querySelector("[data-perr]");
      var pSubmit = box.querySelector("[data-psubmit]");

      var pwForm = box.querySelector("[data-pwform]");
      var pwErr = box.querySelector("[data-pwerr]");
      var pwSubmit = box.querySelector("[data-pwsubmit]");

      var sendOtpBtn = box.querySelector("[data-send-otp-btn]");
      var verifyOtpBtn = box.querySelector("[data-verify-otp-btn]");
      var otpGroup = box.querySelector("[data-otp-group]");
      var phoneErr = box.querySelector("[data-phone-err]");
      var phoneSuccess = box.querySelector("[data-phone-success]");

      if (!smsConfigured && sendOtpBtn) {
        var smsCard = sendOtpBtn.closest(".card");
        if (smsCard) smsCard.remove();
      }

      if (sendOtpBtn) {
        sendOtpBtn.addEventListener("click", async function () {
          phoneErr.hidden = true;
          phoneSuccess.hidden = true;
          var phoneVal = (box.querySelector("#p-phone").value || "").trim();
          if (!phoneVal) {
            phoneErr.textContent = "Please enter a phone number.";
            phoneErr.hidden = false;
            return;
          }
          sendOtpBtn.disabled = true;
          sendOtpBtn.textContent = "Sending...";
          try {
            var res = await window.Api.post("/api/auth/phone/send-otp", { phone: phoneVal });
            phoneSuccess.textContent = "✓ " + (res.message || "OTP sent! Check your phone for the 6-digit code.");
            phoneSuccess.hidden = false;
            if (otpGroup) otpGroup.classList.remove("hidden");
          } catch (err) {
            phoneErr.textContent = A().errMsg(err);
            phoneErr.hidden = false;
          } finally {
            sendOtpBtn.disabled = false;
            sendOtpBtn.textContent = me.phone_verified ? "Update & Re-verify" : "Send OTP";
          }
        });
      }

      if (verifyOtpBtn) {
        verifyOtpBtn.addEventListener("click", async function () {
          phoneErr.hidden = true;
          phoneSuccess.hidden = true;
          var otpVal = (box.querySelector("#p-otp").value || "").trim();
          if (!otpVal || otpVal.length < 4) {
            phoneErr.textContent = "Please enter the verification code received.";
            phoneErr.hidden = false;
            return;
          }
          verifyOtpBtn.disabled = true;
          verifyOtpBtn.textContent = "Verifying...";
          try {
            var updatedUser = await window.Api.post("/api/auth/phone/verify-otp", { otp: otpVal });
            window.Auth.setUser(updatedUser);
            A().toast("Phone number verified successfully!", "success");
            loadProfile(host);
          } catch (err) {
            phoneErr.textContent = A().errMsg(err);
            phoneErr.hidden = false;
          } finally {
            verifyOtpBtn.disabled = false;
            verifyOtpBtn.textContent = "Verify Code";
          }
        });
      }

      pForm.addEventListener("submit", async function (e) {
        e.preventDefault();
        pErr.hidden = true;
        var newName = box.querySelector("#p-name").value.trim();
        pSubmit.disabled = true;
        pSubmit.textContent = "Updating...";
        try {
          var updated = await window.Api.patch("/api/auth/profile", { full_name: newName });
          window.Auth.setUser(updated);
          A().toast("Profile updated successfully!", "success");
          var topUser = document.getElementById("topbar-user");
          if (topUser) topUser.textContent = updated.full_name ? updated.full_name + " · " + updated.email : updated.email;
          loadProfile(host);
        } catch (err) {
          pErr.textContent = A().errMsg(err);
          pErr.hidden = false;
        } finally {
          pSubmit.disabled = false;
          pSubmit.textContent = "Save Profile";
        }
      });

      if (pwForm) {
        pwForm.addEventListener("submit", async function (e) {
          e.preventDefault();
          pwErr.hidden = true;
          var currPw = box.querySelector("#pw-curr").value;
          var newPw = box.querySelector("#pw-new").value;
          var confPw = box.querySelector("#pw-conf").value;

          if (newPw !== confPw) {
            pwErr.textContent = "New passwords do not match.";
            pwErr.hidden = false;
            return;
          }
          if (newPw.length < 8) {
            pwErr.textContent = "New password must be at least 8 characters long.";
            pwErr.hidden = false;
            return;
          }

          pwSubmit.disabled = true;
          pwSubmit.textContent = "Updating password...";
          try {
            var res = await window.Api.patch("/api/auth/password", {
              current_password: currPw,
              new_password: newPw
            });
            A().toast(res.message || "Password changed successfully!", "success");
            pwForm.reset();
          } catch (err) {
            pwErr.textContent = A().errMsg(err);
            pwErr.hidden = false;
          } finally {
            pwSubmit.disabled = false;
            pwSubmit.textContent = "Update Password";
          }
        });
      }

      var logoutBtn = box.querySelector("[data-logout-btn]");
      if (logoutBtn) {
        logoutBtn.addEventListener("click", function () {
          window.Auth.logout();
        });
      }

    } catch (err) {
      box.innerHTML = A().errorBox(A().errMsg(err), true);
      var rBtn = box.querySelector("[data-retry]");
      if (rBtn) rBtn.addEventListener("click", function () { loadProfile(host); });
    }
  }

  async function render(page) {
    page.innerHTML =
      '<h2>User Profile & Security</h2>' +
      '<p class="muted">Manage your account profile, credentials, and active authentication session.</p>' +
      '<div data-profile-box style="margin-top: 1rem;"></div>';

    await loadProfile(page);
  }

  window.Pages = window.Pages || {};
  window.Pages.profile = render;
})();
