/**
 * auth.js — Supabase Auth is the ONLY authentication system.
 *
 * Flow:
 *  1. On boot, fetchMe() calls /api/config to get Supabase URL + anon key,
 *   initialises supabase.createClient(), then checks for an existing session.
 *  2. Login: supabase.auth.signInWithPassword() → captures access_token in memory.
 *  3. Register: supabase.auth.signUp() → handles email confirmation if enabled.
 *  4. Password reset: supabase.auth.resetPasswordForEmail() (forgot-password flow).
 *  5. Password update (while logged in): supabase.auth.updateUser({password}).
 *  6. Logout: supabase.auth.signOut() + clear cookies via /api/auth/logout.
 *  7. Session restore: supabase.auth.onAuthStateChange() fires on every page load.
 *
 * Security:
 *  - Access tokens are held in memory only (never localStorage directly).
 *  - Supabase JS SDK uses its own secure storage internally (localStorage is used
 *   by the SDK for session persistence; that is the SDK's designed behaviour).
 *  - Backend routes validate tokens cryptographically via JWKS — no client-supplied
 *   user ID is trusted.
 */
(function () {
 "use strict";

 let currentUser = null;
 let supabaseClient = null;
 let activeAccessToken = "";
 let supabaseInitialized = false;
 let supabaseInitError = "";
 let initialAuthCardHtml = "";

 /** Returns the current in-memory Supabase access token. Called by api.js. */
 function getAccessToken() {
  return activeAccessToken;
 }

 /**
  * Initialise (or return cached) Supabase client.
  * Config is fetched from the backend /api/config endpoint so the anon key
  * is never hardcoded in frontend source.
  */
 async function initSupabase() {
  if (supabaseClient) return supabaseClient;
  if (supabaseInitialized) return null; // already tried and failed

  supabaseInitialized = true;

  if (!window.supabase || typeof window.supabase.createClient !== "function") {
   supabaseInitError = "Supabase JS SDK not loaded. Check network access to cdn.jsdelivr.net.";
   console.error("[auth] " + supabaseInitError);
   return null;
  }

  try {
   // Use a plain fetch here (not Api.get) to avoid a circular dependency on Auth
   const resp = await fetch(window.Api.apiUrl("/api/config"), { credentials: "include" });
   if (!resp.ok) throw new Error("Failed to fetch /api/config (HTTP " + resp.status + ")");
   const cfg = await resp.json();

   const supabaseUrl = cfg.supabase_url || "";
   const supabaseKey = cfg.supabase_anon_key || "";

   if (!supabaseUrl || !supabaseKey) {
    supabaseInitError =
     "Supabase credentials are not configured on the server. " +
     "Set SUPABASE_ANON_KEY in .env and restart the backend.";
    console.error("[auth] " + supabaseInitError);
    return null;
   }

   supabaseClient = window.supabase.createClient(supabaseUrl, supabaseKey, {
    auth: {
     persistSession: true,
     autoRefreshToken: true,
     detectSessionInUrl: true,
    },
   });

   // Keep activeAccessToken in sync whenever the session changes
   supabaseClient.auth.onAuthStateChange((event, session) => {
    activeAccessToken = session ? session.access_token : "";
    if (event === "PASSWORD_RECOVERY") {
     const authCard = document.querySelector(".auth-card");
     if (authCard) showSetNewPasswordPanel(authCard);
    }
   });


   return supabaseClient;
  } catch (err) {
   supabaseInitError = err.message || "Failed to initialise Supabase client.";
   console.error("[auth]", supabaseInitError, err);
   supabaseClient = null;
   return null;
  }
 }

 /**
  * Translate Supabase error messages into user-friendly strings.
  * Never exposes internal server details.
  */
 function humanizeSupabaseError(error) {
  if (!error) return "An unknown error occurred.";
  const msg = (error.message || "").toLowerCase();
  if (msg.includes("invalid login credentials") || msg.includes("invalid credentials")) {
   return "Incorrect email or password. Please try again.";
  }
  if (msg.includes("email not confirmed") || msg.includes("email_not_confirmed")) {
   return "Please confirm your email before signing in. Check your inbox for a confirmation link.";
  }
  if (msg.includes("user already registered") || msg.includes("already been registered")) {
   return "An account with this email already exists. Sign in instead, or use 'Forgot password?' to reset it.";
  }
  if (msg.includes("password should be at least") || msg.includes("weak password")) {
   return "Password is too weak. Use at least 8 characters with a mix of letters and numbers.";
  }
  if (msg.includes("rate limit") || msg.includes("too many requests")) {
   return "Too many attempts. Please wait a moment before trying again.";
  }
  if (msg.includes("network") || msg.includes("fetch")) {
   return "Network error. Check your internet connection and try again.";
  }
  // Fall through to raw message (Supabase errors are generally user-safe)
  return error.message || "Authentication failed. Please try again.";
 }

 /**
  * Fetch the current authenticated user by calling /api/auth/me with the
  * active Supabase Bearer token. Called on every page load/hash change.
  */
 async function fetchMe() {
  // If the API is not configured, we cannot reach the backend — return null
  // instead of silently failing or throwing a confusing network error.
  if (!window.Api.isConfigured()) {
   currentUser = null;
   return null;
  }

  const sb = await initSupabase();
  if (sb) {
   try {
    const { data: { session }, error } = await sb.auth.getSession();
    if (!error && session && session.access_token) {
     activeAccessToken = session.access_token;
     try {
      const me = await window.Api.get("/api/auth/me");
      currentUser = me;
      return me;
     } catch (apiErr) {
      if (apiErr.configError) {
       currentUser = null;
       return null;
      }
      if (apiErr.status === 401) {
       activeAccessToken = "";
       try { await sb.auth.signOut(); } catch (_) {}
       currentUser = null;
      }
     }
    }
   } catch (err) {
    activeAccessToken = "";
   }
  }

  // Fallback: check active backend session cookie
  try {
   const me = await window.Api.get("/api/auth/me");
   if (me && me.id) {
    currentUser = me;
    return me;
   }
  } catch (_) {}

  currentUser = null;
  return null;
 }

 function getUser() { return currentUser; }
 function setUser(u) { currentUser = u; }

 function validEmail(v) {
  return /^[^\s@]+@[^\s@]+\.[^\s@]{2,}$/.test(String(v || "").trim());
 }

 
 function showEmailVerificationPanel(container, email) {
  if (!container) container = document.querySelector(".auth-card");
  if (!container) return;

  const escEmail = String(email || "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");

  container.innerHTML =
    '<div class="brand" style="margin-bottom: 1.25rem;">' +
      '<img src="assets/logo-wordmark.svg" class="logo-wordmark logo-wordmark-lg" width="230" height="47" alt="ExpirySense AI">' +
      '<h2 style="margin: 0.75rem 0 0.25rem; font-size: 1.35rem; font-weight: 700; color: var(--text);">Email Verification</h2>' +
      '<p class="muted small" style="margin: 0; line-height: 1.5;">' +
        'A 6-digit verification code was sent to<br><strong style="color: var(--text); font-weight: 600;">' + escEmail + '</strong>' +
      '</p>' +
    '</div>' +
    '<form id="verify-otp-form" class="stack" novalidate style="gap: 1rem;">' +
      '<div>' +
        '<label for="verify-otp-code" style="font-weight: 600; display: block; margin-bottom: 0.35rem;">Enter 6-Digit Verification Code</label>' +
        '<input id="verify-otp-code" type="text" inputmode="numeric" maxlength="6" autocomplete="one-time-code" required ' +
               'placeholder="123456" style="letter-spacing: 6px; font-size: 1.35rem; font-weight: 700; text-align: center; height: 3.25rem;">' +
      '</div>' +
      '<p id="verify-otp-err" class="form-error" role="alert" hidden></p>' +
      '<p id="verify-otp-msg" class="form-success muted small center" style="color: var(--success, #10b981);" role="alert" hidden></p>' +
      '<button type="submit" class="btn primary block" id="verify-otp-submit" style="font-size: 1rem; padding: 0.75rem;">Verify &amp; Sign In</button>' +
      '<div style="display: flex; gap: 0.5rem; margin-top: 0.25rem;">' +
        '<button type="button" class="btn block" id="verify-otp-resend" style="flex: 1;">Resend Code</button>' +
        '<button type="button" class="btn block" id="verify-back-btn" style="flex: 1;">← Sign In</button>' +
      '</div>' +
    '</form>' +
    '<p class="muted tiny center" style="margin-top: 1.25rem;">Verification codes expire after 10 minutes. Check your spam folder if not received.</p>';

  const form = container.querySelector("#verify-otp-form");
  const codeInput = container.querySelector("#verify-otp-code");
  const submitBtn = container.querySelector("#verify-otp-submit");
  const resendBtn = container.querySelector("#verify-otp-resend");
  const backBtn = container.querySelector("#verify-back-btn");
  const errMsg = container.querySelector("#verify-otp-err");
  const successMsg = container.querySelector("#verify-otp-msg");

  if (codeInput) {
    codeInput.focus();
    codeInput.addEventListener("input", () => {
      codeInput.value = codeInput.value.replace(/\D/g, "").slice(0, 6);
    });
  }

  let resendTimer = null;
  function startResendCooldown(seconds) {
    if (resendTimer) clearInterval(resendTimer);
    let rem = seconds || 60;
    resendBtn.disabled = true;
    resendBtn.textContent = "Resend in " + rem + "s";
    resendTimer = setInterval(() => {
      rem -= 1;
      if (rem <= 0) {
        clearInterval(resendTimer);
        resendTimer = null;
        resendBtn.disabled = false;
        resendBtn.textContent = "Resend Code";
      } else {
        resendBtn.textContent = "Resend in " + rem + "s";
      }
    }, 1000);
  }

  startResendCooldown(60);

  backBtn.addEventListener("click", () => {
    if (resendTimer) clearInterval(resendTimer);
    bindAuthForms._rebind(container);
  });

  resendBtn.addEventListener("click", async () => {
    errMsg.hidden = true;
    successMsg.hidden = true;
    resendBtn.disabled = true;
    resendBtn.textContent = "Sending…";

    try {
      const res = await window.Api.post("/api/auth/email/resend-otp", { email });
      successMsg.textContent = "✓ " + (res.message || "Verification code sent to your email.");
      successMsg.hidden = false;
      startResendCooldown(res.cooldown_seconds || 60);
      if (codeInput) {
        codeInput.value = "";
        codeInput.focus();
      }
    } catch (err) {
      errMsg.textContent = err.message || "Failed to resend verification code.";
      errMsg.hidden = false;
      resendBtn.disabled = false;
      resendBtn.textContent = "Resend Code";
    }
  });

  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    errMsg.hidden = true;
    successMsg.hidden = true;
    const otp = (codeInput ? codeInput.value : "").trim();
    if (!otp || otp.length < 4) {
      errMsg.textContent = "Please enter the 6-digit verification code.";
      errMsg.hidden = false;
      return;
    }

    submitBtn.disabled = true;
    submitBtn.textContent = "Verifying…";

    try {
      const res = await window.Api.post("/api/auth/email/verify-otp", {
        email: email,
        otp: otp,
      });

      if (res && res.user) {
        if (resendTimer) clearInterval(resendTimer);
        currentUser = res.user;
        activeAccessToken = "";
        window.App.toast("✓ Email verified successfully! Welcome.", "success");
        window.App.showApp();
        window.App.navigate("dashboard");
        return;
      }
    } catch (err) {
      errMsg.textContent = err.message || "Verification failed. Please check the code and try again.";
      errMsg.hidden = false;
      if (codeInput) codeInput.select();
    } finally {
      submitBtn.disabled = false;
      submitBtn.textContent = "Verify & Sign In";
    }
  });
 }

 function showResetPanel(container) {
  container.innerHTML =
   '<h3>Reset your password</h3>' +
   '<p class="muted small">Enter your email and we\'ll send a reset link.</p>' +
   '<form id="reset-form" class="stack" novalidate>' +
    '<label for="reset-email">Email</label>' +
    '<input id="reset-email" name="email" type="email" autocomplete="email" required placeholder="you@example.com">' +
    '<p id="reset-msg" class="form-error" role="alert" hidden></p>' +
    '<button type="submit" class="btn primary block" id="reset-submit">Send reset link</button>' +
    '<button type="button" class="btn block" id="reset-back" style="margin-top:.5rem">← Back to sign in</button>' +
   '</form>';

  const form = container.querySelector("#reset-form");
  const msg = container.querySelector("#reset-msg");
  const backBtn = container.querySelector("#reset-back");

  backBtn.addEventListener("click", () => {
   const authCard = document.querySelector(".auth-card");
   if (authCard) bindAuthForms._rebind(authCard);
  });

  form.addEventListener("submit", async (e) => {
   e.preventDefault();
   msg.hidden = true;
   const email = container.querySelector("#reset-email").value.trim().toLowerCase();
   if (!validEmail(email)) {
    msg.textContent = "Enter a valid email address.";
    msg.hidden = false;
    return;
   }
   const btn = container.querySelector("#reset-submit");
   btn.disabled = true;
   btn.textContent = "Sending…";
   try {
    let sent = false;
    const sb = await initSupabase();
    if (sb) {
     try {
      const { error } = await sb.auth.resetPasswordForEmail(email, {
       redirectTo: window.location.origin + window.location.pathname + "#/reset-password",
      });
      if (!error) sent = true;
     } catch (_) {}
    }
    if (!sent) {
     await window.Api.post("/api/auth/forgot-password", { email });
     sent = true;
    }
    msg.textContent = "✓ If an account with that email exists, a password reset link has been sent. Check your inbox and spam folder.";
    msg.style.color = "var(--success, green)";
    msg.hidden = false;
   } catch (err) {
    msg.textContent = err.message || "Failed to send reset link.";
    msg.style.color = "";
    msg.hidden = false;
   } finally {
    btn.disabled = false;
    btn.textContent = "Send reset link";
   }
  });
 }

 function showSetNewPasswordPanel(container, token) {
  if (!container) container = document.querySelector(".auth-card");
  if (!container) return;
  container.innerHTML =
   '<h3>Set New Password</h3>' +
   '<p class="muted small">Enter and confirm your new password (minimum 8 characters with numbers or uppercase).</p>' +
   '<form id="new-password-form" class="stack" novalidate>' +
    '<label for="new-pw">New Password</label>' +
    '<input id="new-pw" name="new_password" type="password" autocomplete="new-password" required minlength="8" placeholder="At least 8 characters">' +
    '<label for="conf-pw">Confirm New Password</label>' +
    '<input id="conf-pw" name="confirm_password" type="password" autocomplete="new-password" required minlength="8" placeholder="Re-enter new password">' +
    '<p id="new-pw-msg" class="form-error" role="alert" hidden></p>' +
    '<button type="submit" class="btn primary block" id="new-pw-submit">Update Password</button>' +
    '<button type="button" class="btn block" id="new-pw-back" style="margin-top:.5rem">← Back to sign in</button>' +
   '</form>';

  const form = container.querySelector("#new-password-form");
  const msg = container.querySelector("#new-pw-msg");
  const backBtn = container.querySelector("#new-pw-back");

  backBtn.addEventListener("click", () => {
   if (window.location.hash.includes("reset-password")) {
    window.location.hash = "";
   }
   const authCard = document.querySelector(".auth-card");
   if (authCard) bindAuthForms._rebind(authCard);
  });

  form.addEventListener("submit", async (e) => {
   e.preventDefault();
   msg.hidden = true;
   const p1 = container.querySelector("#new-pw").value;
   const p2 = container.querySelector("#conf-pw").value;

   if (!p1 || p1.length < 8) {
    msg.textContent = "Password must be at least 8 characters.";
    msg.hidden = false;
    return;
   }
   if (p1.toLowerCase() === p1 && !/\d/.test(p1)) {
    msg.textContent = "Password must contain at least one number or uppercase letter.";
    msg.hidden = false;
    return;
   }
   if (p1 !== p2) {
    msg.textContent = "Passwords do not match.";
    msg.hidden = false;
    return;
   }

   const btn = container.querySelector("#new-pw-submit");
   btn.disabled = true;
   btn.textContent = "Updating password…";

   try {
    let updated = false;
    const sb = await initSupabase();
    if (sb) {
     try {
      const { data: { session } } = await sb.auth.getSession();
      if (session) {
       const { error } = await sb.auth.updateUser({ password: p1 });
       if (error) throw new Error(humanizeSupabaseError(error));
       updated = true;
      }
     } catch (_) {}
    }

    if (!updated && token) {
     await window.Api.post("/api/auth/reset-password", {
      token: token,
      new_password: p1,
      confirm_password: p2,
     });
     updated = true;
    }

    if (updated) {
     msg.textContent = "✓ Password updated successfully! Redirecting to sign in…";
     msg.style.color = "var(--success, green)";
     msg.hidden = false;
     setTimeout(() => {
      if (window.location.hash.includes("reset-password")) {
       window.location.hash = "";
      }
      const authCard = document.querySelector(".auth-card");
      if (authCard) bindAuthForms._rebind(authCard);
      if (window.App) window.App.toast("Password reset successful. Please sign in.", "success");
     }, 1500);
    } else {
     throw new Error("No active password recovery session or token found. Please request a new reset link.");
    }
   } catch (err) {
    msg.textContent = err.message || "Failed to update password.";
    msg.style.color = "";
    msg.hidden = false;
   } finally {
    btn.disabled = false;
    btn.textContent = "Update Password";
   }
  });
 }


 /** Update password via Supabase (works when user has a valid session). */
 async function updatePassword(newPassword) {
  const sb = await initSupabase();
  if (!sb) throw new Error(supabaseInitError || "Supabase not initialised.");
  const { error } = await sb.auth.updateUser({ password: newPassword });
  if (error) throw new Error(humanizeSupabaseError(error));
 }

 function bindAuthForms() {
  const authCard = document.querySelector(".auth-card");
  if (!authCard) return;
  bindAuthForms._rebind(authCard);
 }

 bindAuthForms._rebind = function (container) {
  const existing = document.querySelector(".auth-card");
  if (existing && existing !== container) container = existing;

  if (!initialAuthCardHtml && container.querySelector("#login-form")) {
    initialAuthCardHtml = container.innerHTML;
  } else if (initialAuthCardHtml && !container.querySelector("#login-form")) {
    container.innerHTML = initialAuthCardHtml;
  }

  const tabLogin  = container.querySelector("#tab-login");
  const tabRegister = container.querySelector("#tab-register");
  const loginForm  = container.querySelector("#login-form");
  const registerForm = container.querySelector("#register-form");
  const loginErr  = container.querySelector("#login-error");
  const regErr   = container.querySelector("#register-error");
  if (!tabLogin || !loginForm) return;

  function showTab(which) {
   const login = which === "login";
   tabLogin.classList.toggle("active", login);
   tabRegister.classList.toggle("active", !login);
   tabLogin.setAttribute("aria-selected", String(login));
   tabRegister.setAttribute("aria-selected", String(!login));
   loginForm.classList.toggle("hidden", !login);
   registerForm.classList.toggle("hidden", login);
  }

  tabLogin.addEventListener("click", () => showTab("login"));
  tabRegister.addEventListener("click", () => showTab("register"));

  function fail(el, msg) {
   el.textContent = msg;
   el.hidden = !msg;
  }

  // ── Login with automatic reconnection ──
  loginForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    fail(loginErr, "");
    const email  = loginForm.querySelector("#login-email").value.trim().toLowerCase();
    const password = loginForm.querySelector("#login-password").value;
    if (!validEmail(email)) return fail(loginErr, "Enter a valid email address.");
    if (!password) return fail(loginErr, "Enter your password.");

    const btn = loginForm.querySelector("#login-submit");
    btn.disabled = true;
    btn.textContent = "Signing in…";

    let loggedIn = false;
    const maxAttempts = 3;

    for (let attempt = 1; attempt <= maxAttempts; attempt++) {
      try {
        const sb = await initSupabase();
        if (sb) {
          const { data, error } = await sb.auth.signInWithPassword({ email, password });
          if (!error && data && data.session) {
            activeAccessToken = data.session.access_token;
            currentUser = await window.Api.get("/api/auth/me");
            loggedIn = true;
            break;
          }
        }

        const res = await window.Api.post("/api/auth/login", { email, password });
        if (res && res.user) {
          currentUser = res.user;
          activeAccessToken = "";
          loggedIn = true;
          break;
        }
      } catch (err) {
        if (err.status === 403 || (err.message && err.message.toLowerCase().includes("not verified"))) {
          btn.disabled = false;
          btn.textContent = "Sign in";
          showEmailVerificationPanel(container, email);
          return;
        }
        if (err.status === 401) {
          fail(loginErr, "Incorrect email or password. Please try again.");
          break;
        }
        if (attempt < maxAttempts && (err.status === 0 || err.status === 503 || (err.message && err.message.includes("connect")))) {
          btn.textContent = "Connecting to server…";
          await new Promise((r) => setTimeout(r, 1000));
          continue;
        }
        fail(loginErr, err.status === 401 ? "Incorrect email or password. Please try again." : (err.message || "Sign in failed. Please try again."));
        break;
      }
    }

    if (loggedIn) {
      fail(loginErr, "");
      window.App.toast("Signed in.", "success");
      window.App.showApp();
      window.App.navigate("dashboard");
    }

    btn.disabled = false;
    btn.textContent = "Sign in";
  });

    // Forgot password link
  const forgotLink = loginForm.querySelector("#forgot-password-link");
  if (forgotLink) {
   forgotLink.addEventListener("click", (e) => {
    e.preventDefault();
    showResetPanel(container);
   });
  }

  // ── Register ──
  registerForm.addEventListener("submit", async (e) => {
   e.preventDefault();
   fail(regErr, "");
   const fullName = registerForm.querySelector("#reg-name").value.trim();
   const email  = registerForm.querySelector("#reg-email").value.trim().toLowerCase();
   const p1    = registerForm.querySelector("#reg-password").value;
   const p2    = registerForm.querySelector("#reg-password2").value;

   if (fullName && fullName.length > 120) return fail(regErr, "Name is too long (max 120 characters).");
   if (!validEmail(email)) return fail(regErr, "Enter a valid email address.");
   if (p1.length < 8) return fail(regErr, "Password must be at least 8 characters.");
   if (/^\s*$/.test(p1)) return fail(regErr, "Password cannot be only whitespace.");
   if (p1.toLowerCase() === p1 && !/\d/.test(p1)) {
    return fail(regErr, "Password must contain at least one number or uppercase letter.");
   }
   if (p1 !== p2) return fail(regErr, "Passwords do not match.");

   const btn = registerForm.querySelector("#register-submit");
   btn.disabled = true;
   btn.textContent = "Creating account…";

   try {
    const res = await window.Api.post("/api/auth/register", {
     email,
     password: p1,
     full_name: fullName,
    });
    if (res && res.user) {
     if (res.requires_verification || !res.user.email_verified) {
      showEmailVerificationPanel(container, email);
      window.App.toast("Verification code sent to your email. Enter the 6-digit code to complete registration.", "info");
      return;
     }
     currentUser = res.user;
     activeAccessToken = "";
     try {
      const sb = await initSupabase();
      if (sb) {
       await sb.auth.signUp({
        email,
        password: p1,
        options: { data: { full_name: fullName } },
       });
      }
     } catch (_) {}
     window.App.toast(res.message || "Account created successfully.", "success");
     window.App.showApp();
     window.App.navigate("dashboard");
     return;
    }
   } catch (err) {
    fail(regErr, err.message || "Registration failed. Please try again.");
   } finally {
    btn.disabled = false;
    btn.textContent = "Create account";
   }
  });
 };

 async function logout() {
  try {
   if (supabaseClient) {
    await supabaseClient.auth.signOut();
   }
  } catch (_) {}
  try {
   // Clear any legacy cookies via backend
   await fetch(window.Api.apiUrl("/api/auth/logout"), {
    method: "POST",
    credentials: "include",
   });
  } catch (_) {}
  activeAccessToken = "";
  currentUser = null;
  window.App.showAuth();
  window.App.toast("Logged out.", "info");
 }

 window.Auth = {
  fetchMe,
  getUser,
  setUser,
  logout,
  bindAuthForms,
  getAccessToken,
  showSetNewPasswordPanel,
  updatePassword,  // used by profile.js
  initSupabase,   // exposed for debugging
  getInitError: () => supabaseInitError,
 };
})();

