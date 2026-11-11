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
      var emailConfigured = false;
      try {
        var channels = await window.Api.get("/api/settings/notification-channels");
        emailConfigured = !!(channels && channels.email && channels.email.configured);
      } catch (_) { emailConfigured = false; }

      var initials = getInitials(me);
      var memberDate = me.created_at
        ? new Date(me.created_at).toLocaleDateString(undefined, { year: "numeric", month: "long", day: "numeric" })
        : "Unknown";

      box.innerHTML =
        '<div class="profile-grid">' +
          '<!-- Card 1: Account Information (Top-Left) -->' +
          '<div class="card" style="display: flex; flex-direction: column;">' +
            '<div class="row between" style="align-items: center; margin-bottom: .85rem;">' +
              '<div>' +
                '<h3 style="margin: 0; font-size: 1.15rem; font-weight: 700;">Account Information</h3>' +
                '<p class="muted small" style="margin: .15rem 0 0;">Primary identity and account details</p>' +
              '</div>' +
              '<span class="badge-status ' + (me.is_admin ? "exp" : "safe") + '">' + (me.is_admin ? "Administrator" : "Standard User") + '</span>' +
            '</div>' +
            '<div class="card soft" style="margin-bottom: 1rem;">' +
              '<div style="display: flex; align-items: center; gap: 1rem;">' +
                '<div style="flex: 0 0 52px; height: 52px; width: 52px; border-radius: var(--radius); background: var(--primary-soft); display: flex; align-items: center; justify-content: center; font-weight: 800; color: var(--primary); font-size: 1.25rem; border: 1px solid var(--border);">' +
                  esc(initials) +
                '</div>' +
                '<div style="flex: 1; min-width: 0;">' +
                  '<strong style="font-size: 1.12rem; display: block;" class="truncate">' + esc(me.full_name || "Account User") + '</strong>' +
                  '<span class="muted small truncate" style="display: block;">' + esc(me.email) + '</span>' +
                '</div>' +
              '</div>' +
            '</div>' +
            '<dl class="kv" style="margin-bottom: 0;">' +
              '<dt>User ID</dt><dd>#' + me.id + '</dd>' +
              '<dt>Email Status</dt><dd style="display: flex; align-items: center; gap: .5rem; flex-wrap: wrap;">' +
                esc(me.email) + ' ' +
                '<span class="badge-status ' + (me.email_verified ? "safe" : "ver") + '">' + (me.email_verified ? "✓ Verified" : "Unverified") + '</span>' +
              '</dd>' +
              '<dt>Member Since</dt><dd>' + memberDate + '</dd>' +
            '</dl>' +
          '</div>' +

          '<!-- Card 2: Change Password (Top-Right) -->' +
          '<div class="card" style="display: flex; flex-direction: column;">' +
            '<div class="row between" style="align-items: center; margin-bottom: .85rem;">' +
              '<div>' +
                '<h3 style="margin: 0; font-size: 1.15rem; font-weight: 700;">Change Password</h3>' +
                '<p class="muted small" style="margin: .15rem 0 0;">Must be at least 8 characters</p>' +
              '</div>' +
              '<span class="badge-status info">SECURITY</span>' +
            '</div>' +
            '<form data-pwform style="display: flex; flex-direction: column; flex: 1; gap: .75rem;">' +
              '<div>' +
                '<label for="pw-curr">Current Password *</label>' +
                '<input id="pw-curr" type="password" required autocomplete="current-password" placeholder="Enter current password">' +
              '</div>' +
              '<div>' +
                '<label for="pw-new">New Password *</label>' +
                '<input id="pw-new" type="password" required minlength="8" autocomplete="new-password" placeholder="At least 8 characters">' +
              '</div>' +
              '<div>' +
                '<label for="pw-conf">Confirm New Password *</label>' +
                '<input id="pw-conf" type="password" required minlength="8" autocomplete="new-password" placeholder="Re-enter new password">' +
              '</div>' +
              '<p data-pwerr class="form-error" role="alert" hidden></p>' +
              '<div class="profile-actions" style="margin-top: auto; padding-top: .75rem;">' +
                '<button class="btn primary block" type="submit" data-pwsubmit>Update Password</button>' +
              '</div>' +
            '</form>' +
          '</div>' +

          '<!-- Card 3: Edit Personal Information (Bottom-Left) -->' +
          '<div class="card" style="display: flex; flex-direction: column;">' +
            '<div class="row between" style="align-items: center; margin-bottom: .85rem;">' +
              '<div>' +
                '<h3 style="margin: 0; font-size: 1.15rem; font-weight: 700;">Edit Personal Information</h3>' +
                '<p class="muted small" style="margin: .15rem 0 0;">Update display name on reports and labels</p>' +
              '</div>' +
              '<span class="badge-status safe">PROFILE</span>' +
            '</div>' +
            '<form data-pform style="display: flex; flex-direction: column; flex: 1; gap: .75rem;">' +
              '<div>' +
                '<label for="p-name">Full Name</label>' +
                '<input id="p-name" type="text" maxlength="120" value="' + esc(me.full_name || "") + '" placeholder="Jane Doe">' +
              '</div>' +
              '<p data-perr class="form-error" role="alert" hidden></p>' +
              '<div class="profile-actions" style="margin-top: auto; padding-top: .75rem;">' +
                '<button class="btn primary block" type="submit" data-psubmit>Save Profile</button>' +
              '</div>' +
            '</form>' +
          '</div>' +

          '<!-- Card 4: Session Management (Bottom-Right) -->' +
          '<div class="card" style="display: flex; flex-direction: column;">' +
            '<div class="row between" style="align-items: center; margin-bottom: .85rem;">' +
              '<div>' +
                '<h3 style="margin: 0; font-size: 1.15rem; font-weight: 700;">Session Management</h3>' +
                '<p class="muted small" style="margin: .15rem 0 0;">Active authentication session</p>' +
              '</div>' +
              '<span class="badge-status muted">ACTIVE SESSION</span>' +
            '</div>' +
            '<div style="display: flex; flex-direction: column; flex: 1; justify-content: space-between;">' +
              '<p class="muted small" style="margin: .25rem 0 1rem; line-height: 1.5;">' +
                'Sign out of your active session on this device. Cookies and active session tokens will be securely cleared.' +
              '</p>' +
              '<div class="profile-actions" style="margin-top: auto; padding-top: .75rem;">' +
                '<button class="btn danger block" type="button" data-logout-btn>' +
                  '<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" style="margin-right: 6px;"><path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4"/><path d="m16 17 5-5-5-5M21 12H9"/></svg>' +
                  'Sign Out' +
                '</button>' +
              '</div>' +
            '</div>' +
          '</div>' +
        '</div>' +
        '<!-- Card 5: Email OTP Verification -->' +
        '<div class="card" style="margin-top: 1.25rem;">' +
          '<div class="row between" style="margin-bottom: .35rem;">' +
            '<h3 style="margin: 0;">Email Verification</h3>' +
            '<span class="badge-status ' + (emailConfigured ? (me.email_verified ? 'safe' : 'soon') : 'muted') + '">' +
              (emailConfigured ? (me.email_verified ? 'VERIFIED' : 'ACTION REQUIRED') : 'NOT CONFIGURED') +
            '</span>' +
          '</div>' +
          '<p class="muted small" style="margin: 0 0 .85rem;">A verified email address ensures you receive automated expiry alerts and account security notices.</p>' +
          (!emailConfigured ?
          '<div class="card soft" style="border-left: 4px solid var(--accent, #f59e0b); margin-bottom: 1rem; padding: .85rem 1rem;">' +
            '<div style="font-weight: 700; color: var(--text); font-size: .95rem; margin-bottom: .25rem;">SMTP Email Delivery Not Configured</div>' +
            '<p class="muted small" style="margin: 0; line-height: 1.5;">' +
              'Email alerts and OTP verification require valid SMTP provider settings in <code>.env</code> ' +
              '(e.g., <code>SMTP_HOST</code>, <code>SMTP_PORT</code>, <code>SMTP_USERNAME</code>, <code>SMTP_PASSWORD</code>). ' +
              'Real email verification ensures notifications reach your registered inbox.' +
            '</p>' +
          '</div>' : '') +
          '<div class="stack" style="gap: .75rem;">' +
            '<div>' +
              '<label for="p-email">Registered Email Address</label>' +
              '<div style="display: flex; gap: .5rem;">' +
                '<input id="p-email" type="email" value="' + esc(me.email) + '" disabled style="flex: 1; background: var(--bg-soft);">' +
                '<button class="btn" type="button" data-send-otp-btn>' + (me.email_verified ? "Re-verify Email" : "Send Verification Code") + '</button>' +
              '</div>' +
            '</div>' +
            '<div data-otp-group class="' + (me.email_verified ? 'hidden' : '') + '" style="margin-top: .2rem;">' +
              '<label for="p-otp" class="small">Enter 6-digit Verification Code</label>' +
              '<div style="display: flex; gap: .5rem;">' +
                '<input id="p-otp" type="text" maxlength="6" inputmode="numeric" placeholder="123456" style="flex: 1; letter-spacing: 3px; font-weight: 700;">' +
                '<button class="btn primary" type="button" data-verify-otp-btn>Verify Code</button>' +
              '</div>' +
            '</div>' +
            '<p data-email-otp-err class="form-error" role="alert" hidden></p>' +
            '<p data-email-otp-success class="form-success muted small" style="color: var(--success);" role="alert" hidden></p>' +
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
      var otpInput = box.querySelector("#p-otp");
      var emailErr = box.querySelector("[data-email-otp-err]");
      var emailSuccess = box.querySelector("[data-email-otp-success]");
      var otpCooldownTimer = null;

      function startCooldown(seconds) {
        if (!sendOtpBtn) return;
        if (otpCooldownTimer) clearInterval(otpCooldownTimer);
        var remaining = seconds;
        sendOtpBtn.disabled = true;
        sendOtpBtn.textContent = "Resend in " + remaining + "s";
        otpCooldownTimer = setInterval(function () {
          remaining -= 1;
          if (remaining <= 0) {
            clearInterval(otpCooldownTimer);
            otpCooldownTimer = null;
            sendOtpBtn.disabled = false;
            sendOtpBtn.textContent = me.email_verified ? "Re-verify Email" : "Resend Code";
          } else {
            sendOtpBtn.textContent = "Resend in " + remaining + "s";
          }
        }, 1000);
      }

      if (otpInput && verifyOtpBtn) {
        otpInput.addEventListener("keydown", function (e) {
          if (e.key === "Enter") {
            e.preventDefault();
            if (!verifyOtpBtn.disabled) verifyOtpBtn.click();
          }
        });
      }

      if (sendOtpBtn) {
        sendOtpBtn.addEventListener("click", async function () {
          emailErr.hidden = true;
          emailSuccess.hidden = true;
          sendOtpBtn.disabled = true;
          sendOtpBtn.textContent = "Sending...";
          try {
            var res = await window.Api.post("/api/auth/email/send-otp", {});
            var successMsg = "✓ " + (res.message || "Verification code sent! Check your email inbox for the 6-digit code.");
            emailSuccess.textContent = successMsg;
            emailSuccess.hidden = false;
            if (otpGroup) {
              otpGroup.classList.remove("hidden");
              if (otpInput) {
                otpInput.value = "";
                otpInput.focus();
              }
            }
            startCooldown(res.cooldown_seconds || 60);
          } catch (err) {
            emailErr.textContent = A().errMsg(err);
            emailErr.hidden = false;
            sendOtpBtn.disabled = false;
            sendOtpBtn.textContent = me.email_verified ? "Re-verify Email" : "Send Verification Code";
          }
        });
      }

      if (verifyOtpBtn) {
        verifyOtpBtn.addEventListener("click", async function () {
          emailErr.hidden = true;
          emailSuccess.hidden = true;
          var otpVal = (box.querySelector("#p-otp").value || "").trim();
          if (!otpVal || otpVal.length < 4) {
            emailErr.textContent = "Please enter the 6-digit verification code.";
            emailErr.hidden = false;
            return;
          }
          verifyOtpBtn.disabled = true;
          verifyOtpBtn.textContent = "Verifying...";
          try {
            var updatedUser = await window.Api.post("/api/auth/email/verify-otp", { otp: otpVal });
            window.Auth.setUser(updatedUser);
            A().toast("Email verified successfully!", "success");
            loadProfile(host);
          } catch (err) {
            emailErr.textContent = A().errMsg(err);
            emailErr.hidden = false;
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
      '<div class="dash-head">' +
        '<div>' +
          '<span class="eyebrow">Account Settings</span>' +
          '<h2>User Profile &amp; Security</h2>' +
          '<p class="muted">Manage your personal profile, credentials, and active authentication session.</p>' +
        '</div>' +
      '</div>' +
      '<div data-profile-box></div>';

    await loadProfile(page);
  }

  window.Pages = window.Pages || {};
  window.Pages.profile = render;
})();
