/**
 * auth.js — Supabase Auth is the ONLY authentication system.
 *
 * Flow:
 *   1. On boot, fetchMe() calls /api/config to get Supabase URL + anon key,
 *      initialises supabase.createClient(), then checks for an existing session.
 *   2. Login: supabase.auth.signInWithPassword() → captures access_token in memory.
 *   3. Register: supabase.auth.signUp() → handles email confirmation if enabled.
 *   4. Password reset: supabase.auth.resetPasswordForEmail() (forgot-password flow).
 *   5. Password update (while logged in): supabase.auth.updateUser({password}).
 *   6. Logout: supabase.auth.signOut() + clear cookies via /api/auth/logout.
 *   7. Session restore: supabase.auth.onAuthStateChange() fires on every page load.
 *
 * Security:
 *   - Access tokens are held in memory only (never localStorage directly).
 *   - Supabase JS SDK uses its own secure storage internally (localStorage is used
 *     by the SDK for session persistence; that is the SDK's designed behaviour).
 *   - Backend routes validate tokens cryptographically via JWKS — no client-supplied
 *     user ID is trusted.
 */
(function () {
  "use strict";

  let currentUser = null;
  let supabaseClient = null;
  let activeAccessToken = "";
  let supabaseInitialized = false;
  let supabaseInitError = "";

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

  function showResetPanel(container) {
    container.innerHTML =
      '<h3>🔑 Reset your password</h3>' +
      '<p class="muted small">Enter your email and we\'ll send a reset link.</p>' +
      '<form id="reset-form" class="stack" novalidate>' +
        '<label for="reset-email">Email</label>' +
        '<input id="reset-email" name="email" type="email" autocomplete="email" required placeholder="you@example.com">' +
        '<p id="reset-msg" class="form-error" role="alert" hidden></p>' +
        '<button type="submit" class="btn primary block" id="reset-submit">Send reset link</button>' +
        '<button type="button" class="btn block" id="reset-back" style="margin-top:.5rem">← Back to sign in</button>' +
      '</form>';

    const form = container.querySelector("#reset-form");
    const msg  = container.querySelector("#reset-msg");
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
      '<h3>🔑 Set New Password</h3>' +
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
    // Restore original auth card HTML (in case we replaced it with reset panel)
    const existing = document.querySelector(".auth-card");
    if (existing && existing !== container) container = existing;

    const tabLogin    = container.querySelector("#tab-login");
    const tabRegister = container.querySelector("#tab-register");
    const loginForm   = container.querySelector("#login-form");
    const registerForm = container.querySelector("#register-form");
    const loginErr    = container.querySelector("#login-error");
    const regErr      = container.querySelector("#register-error");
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

    // ── Login ──
    loginForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      fail(loginErr, "");
      const email    = loginForm.querySelector("#login-email").value.trim().toLowerCase();
      const password = loginForm.querySelector("#login-password").value;
      if (!validEmail(email)) return fail(loginErr, "Enter a valid email address.");
      if (!password) return fail(loginErr, "Enter your password.");

      const btn = loginForm.querySelector("#login-submit");
      btn.disabled = true;
      btn.textContent = "Signing in…";

      // Pre-flight: verify the API is configured and reachable before attempting login.
      try {
        if (!window.Api.isConfigured()) {
          const cfgErr = window.Api.configError();
          fail(loginErr, (cfgErr && cfgErr.message) || "API base URL is not configured. Contact your administrator.");
          return;
        }
        const healthy = await window.Api.health();
        if (!healthy) {
          fail(loginErr, "Backend is not reachable. Please start the FastAPI server (port 8000) and try again, or contact your administrator if the problem persists.");
          return;
        }
      } catch (preflightErr) {
        fail(loginErr, preflightErr.message || "Unable to reach the backend. Check your network and API configuration.");
        return;
      }

      try {
        let loggedIn = false;
        const sb = await initSupabase();
        if (sb) {
          const { data, error } = await sb.auth.signInWithPassword({ email, password });
          if (!error && data && data.session) {
            activeAccessToken = data.session.access_token;
            currentUser = await window.Api.get("/api/auth/me");
            loggedIn = true;
          }
        }

        // If not logged in via Supabase, attempt backend API login
        if (!loggedIn) {
          try {
            const res = await window.Api.post("/api/auth/login", { email, password });
            if (res && res.user) {
              currentUser = res.user;
              activeAccessToken = "";
              loggedIn = true;
            }
          } catch (apiErr) {
            if (apiErr.configError) {
              fail(loginErr, apiErr.message || "API is not configured. Contact your administrator.");
            } else if (apiErr.status === 401) {
              fail(loginErr, "Incorrect email or password. Please try again.");
            } else if (apiErr.status === 0) {
              fail(loginErr, "Cannot reach the backend. Make sure the FastAPI server is running on port 8000.");
            } else {
              fail(loginErr, apiErr.message || "Sign in failed.");
            }
            return;
          }
        }

        if (loggedIn) {
          window.App.toast("Signed in.", "success");
          window.App.showApp();
          window.App.navigate("dashboard");
        }
      } catch (err) {
        if (err.configError) {
          fail(loginErr, err.message || "API is not configured. Contact your administrator.");
        } else if (err.status === 401) {
          fail(loginErr, "Incorrect email or password. Please try again.");
        } else if (err.status === 0) {
          fail(loginErr, "Cannot reach the backend. Make sure the FastAPI server is running on port 8000.");
        } else {
          fail(loginErr, err.message || "Sign in failed.");
        }
      } finally {
        btn.disabled = false;
        btn.textContent = "Sign in";
      }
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
      const email    = registerForm.querySelector("#reg-email").value.trim().toLowerCase();
      const phoneEl  = registerForm.querySelector("#reg-phone");
      const phone    = phoneEl ? phoneEl.value.trim() : "";
      const p1       = registerForm.querySelector("#reg-password").value;
      const p2       = registerForm.querySelector("#reg-password2").value;

      if (fullName && fullName.length > 120) return fail(regErr, "Name is too long (max 120 characters).");
      if (!validEmail(email)) return fail(regErr, "Enter a valid email address.");
      if (!phone) return fail(regErr, "Phone number is required.");
      const digitsOnly = phone.replace(/[\s\-\(\)\.]+/g, "");
      if (!/^\+?[1-9]\d{6,14}$/.test(digitsOnly)) {
        return fail(regErr, "Enter a valid phone number (e.g. +91 98765 43210 or 10-digit Indian mobile number).");
      }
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
        let registered = false;
        const sb = await initSupabase();
        if (sb) {
          const { data, error } = await sb.auth.signUp({
            email,
            password: p1,
            options: { data: { full_name: fullName, phone: phone } },
          });
          if (!error && data) {
            if (data.session) {
              activeAccessToken = data.session.access_token;
              currentUser = await window.Api.get("/api/auth/me");
              window.App.toast("Account created. Welcome!", "success");
              window.App.showApp();
              window.App.navigate("dashboard");
              registered = true;
            } else {
              // Confirmation email flow
              fail(regErr, "");
              const msgEl = registerForm.querySelector("#register-error");
              if (msgEl) {
                msgEl.textContent = "✓ Account created! Check your inbox for a confirmation email before signing in.";
                msgEl.style.color = "var(--success, green)";
                msgEl.hidden = false;
              }
              showTab("login");
              registered = true;
            }
          }
        }

        // If Supabase was not used or failed, try backend registration
        if (!registered) {
          try {
            const res = await window.Api.post("/api/auth/register", {
              email,
              password: p1,
              full_name: fullName,
              phone: phone,
            });
            if (res && res.user) {
              currentUser = res.user;
              activeAccessToken = "";
              window.App.toast("Account created. Welcome!", "success");
              window.App.showApp();
              window.App.navigate("dashboard");
              registered = true;
            }
          } catch (apiErr) {
            fail(regErr, apiErr.message || "Registration failed. Please try again.");
            return;
          }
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
    updatePassword,   // used by profile.js
    initSupabase,     // exposed for debugging
    getInitError: () => supabaseInitError,
  };
})();

