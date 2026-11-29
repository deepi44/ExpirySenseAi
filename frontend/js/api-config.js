/**
 * api-config.js — Centralized API base URL configuration for ExpirySense AI.
 *
 * Single source of truth used by every frontend page and service. Resolves the
 * backend origin in priority order:
 *
 *  1. window.__EXPIRYSENSE_API_BASE__  (runtime override set by hosting platform)
 *  2. <script data-api-base="..."> (build/deploy-time attribute on the script tag)
 *  3. Same-origin            (frontend served by the backend itself on :8000)
 *  4. http://127.0.0.1:8000       (explicit local development default)
 *  5. Production on a real domain    -> THROWS a clear configuration error
 *                       (never silently sends to localhost)
 *
 * Never puts secrets in client-side bundles. Production deployments MUST supply
 * the real backend origin via #1 or #2.
 */
(function () {
 "use strict";

 var LOCAL_BACKEND = "http://127.0.0.1:8000";

 function _isLocalhost(host) {
  return host === "localhost" || host === "127.0.0.1" || host === "::1";
 }

 function _stripTrailingSlash(url) {
  return String(url || "").trim().replace(/\/+$/, "");
 }

 function _validateConfiguredOrigin(rawUrl, env) {
  var cleaned = _stripTrailingSlash(rawUrl);
  if (!cleaned) return "";

  var parsed;
  try {
   parsed = new URL(cleaned);
  } catch (_) {
   throw new Error(
    "ExpirySense AI configuration error: Invalid API base URL \"" + cleaned + "\". " +
    "Provide a valid origin such as https://api.example.com."
   );
  }

  if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
   throw new Error(
    "ExpirySense AI configuration error: API base URL must use HTTPS in production."
   );
  }

  if (!env.isLocalhost) {
   if (_isLocalhost(parsed.hostname) || parsed.hostname === "0.0.0.0") {
    throw new Error(
     "ExpirySense AI configuration error: Localhost API URLs are not allowed in production."
    );
   }
   if (parsed.protocol !== "https:") {
    throw new Error(
     "ExpirySense AI configuration error: Production API base URL must use HTTPS (got " + parsed.protocol + "//)."
    );
   }
  }

  return _stripTrailingSlash(parsed.origin + parsed.pathname);
 }

 function detectEnvironment() {
  var proto = window.location.protocol || "http:";
  var host = window.location.hostname || "127.0.0.1";
  var port = window.location.port || "";
  return {
   proto: proto,
   host: host,
   port: port,
   isLocalhost: _isLocalhost(host),
   isSameOriginPort8000: port === "8000",
   origin: proto + "//" + host + (port ? ":" + port : ""),
  };
 }

 /**
  * Resolve the API base URL. Throws a descriptive ConfigurationError when the
  * production backend URL is missing/invalid so the UI can show a clear message
  * instead of sending requests to the visitor's localhost.
  */
 function resolveApiBase() {
  var env = detectEnvironment();

  // 1. Runtime override (set by hosting platform / CI before scripts load)
  if (typeof window.__EXPIRYSENSE_API_BASE__ === "string" && window.__EXPIRYSENSE_API_BASE__.trim()) {
   return _validateConfiguredOrigin(window.__EXPIRYSENSE_API_BASE__, env);
  }

  // 2. Build/deploy-time attribute on the api-config script tag
  var scriptEl = document.querySelector("script[data-api-base]");
  var attrBase = scriptEl ? (scriptEl.getAttribute("data-api-base") || "").trim() : "";
  if (attrBase) {
   return _validateConfiguredOrigin(attrBase, env);
  }

  // 3. Same-origin: frontend served by the backend itself (port 8000)
  if (env.isSameOriginPort8000) {
   return env.origin;
  }

  // 4. Local development on a non-8000 port (e.g. live server on 5500)
  if (env.isLocalhost) {
   return LOCAL_BACKEND;
  }

  // 5. Production on a real domain: refuse to guess. No silent localhost fallback.
  throw new Error(
   "ExpirySense AI configuration error: API base URL is not configured. " +
   "Set window.__EXPIRYSENSE_API_BASE__ to your production backend origin " +
   "(e.g. https://api.expiry-sense.example.com) or add data-api-base to the " +
   "api-config script tag. Requests will not be sent to an unconfigured origin." );
 }

 /**
  * Cached resolution. The first call resolves; subsequent calls return the same
  * value. If resolution throws, the error is cached and re-thrown.
  */
 var _cached = null;
 var _cachedError = null;

 function getApiBase() {
  if (_cachedError) throw _cachedError;
  if (_cached !== null) return _cached;
  try {
   _cached = resolveApiBase();
   return _cached;
  } catch (err) {
   _cachedError = err;
   throw err;
  }
 }

 window.ApiConfig = {
  LOCAL_BACKEND: LOCAL_BACKEND,
  detectEnvironment: detectEnvironment,
  resolveApiBase: resolveApiBase,
  getApiBase: getApiBase,
  isConfigured: function () {
   try {
    getApiBase();
    return true;
   } catch (_) {
    return false;
   }
  },
  configError: function () {
   return _cachedError;
  },
 };
})();
