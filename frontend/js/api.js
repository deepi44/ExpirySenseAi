/**
 * API client — single source of truth for backend communication.
 * Handles: centralized base URL (via ApiConfig), session cookies, CSRF header,
 * timeouts, structured error reporting, health/readiness checks, and limited
 * retries only for safe/idempotent GET requests.
 */
(function () {
 "use strict";

 const DEFAULT_TIMEOUT_MS = 60000; // 60s for standard requests
 const UPLOAD_TIMEOUT_MS = 180000; // 180s (3 min) for CPU-based multi-image OCR pipelines
 const MAX_GET_RETRIES = 1;    // one retry for safe GET requests only

 let activeCsrfToken = "";

 function setCsrfToken(tok) {
  if (tok) activeCsrfToken = tok;
 }

 /** Resolve the API base URL via the centralized config. Throws a clear
  * configuration error in production when the backend URL is missing. */
 function base() {
  return window.ApiConfig.getApiBase();
 }

 /** Resolve a "/api/..." path against the backend origin. */
 function url(path) {
  if (/^https?:\/\//i.test(path)) return path;
  if (!path.startsWith("/")) return base() + "/" + path;
  return base() + path;
 }

 class ApiError extends Error {
  constructor(message, status, data, opts = {}) {
   super(message);
   this.name = "ApiError";
   this.status = status;     // 0 = network/parse failure
   this.data = data;       // parsed body if JSON
   this.configError = !!opts.configError; // true when backend URL is misconfigured
   this.sessionExpired = !!opts.sessionExpired;
  }
 }

 function getCookie(name) {
  const m = document.cookie.match(
   new RegExp("(?:^|; )" + name.replace(/[.*+?^${}()|[\]\\]/g, "\\$&") + "=([^;]*)")
  );
  return m ? decodeURIComponent(m[1]) : "";
 }

 async function ensureCsrf() {
  if (activeCsrfToken) return activeCsrfToken;
  let token = getCookie("expirysense_csrf");
  if (token) {
   activeCsrfToken = token;
   return token;
  }
  try {
   const res = await fetch(url("/api/csrf"), { credentials: "include" });
   if (res.ok) {
    const body = await res.json();
    token = body.csrf_token || "";
    if (token) activeCsrfToken = token;
   }
  } catch (_) { token = ""; }
  return token;
 }

 function humanizeStatus(status, data) {
  const detail = data && data.detail;
  let msg = "";
  if (typeof detail === "string") msg = detail;
  else if (Array.isArray(detail)) msg = detail.map((d) => d.msg || JSON.stringify(d)).join(" ");
  else if (detail && typeof detail === "object") msg = detail.message || JSON.stringify(detail);
  switch (status) {
   case 0: return "Cannot reach the backend. Verify the server is running and the API URL is configured correctly.";
   case 400: return msg || "Bad request (HTTP 400).";
   case 401: return msg || "Incorrect email or password.";
   case 403: return msg || "Forbidden (permission or CSRF check failed, HTTP 403).";
   case 404: return msg || "Not found (HTTP 404).";
   case 409: return msg || "Conflict — an account or product with these details already exists (HTTP 409).";
   case 413: return msg || "Upload too large (HTTP 413).";
   case 415: return msg || "Unsupported file type (HTTP 415).";
   case 422: return msg || "Validation failed. Please check your inputs (HTTP 422).";
   case 429: return msg || "Too many requests. Please slow down (HTTP 429).";
   case 500: return msg || "Internal server error. Check backend logs (HTTP 500).";
   case 503: return msg || "Backend service unavailable (HTTP 503).";
   default: return msg || ("Request failed (HTTP " + status + ").");
  }
 }

 /** Track in-flight non-idempotent requests to prevent simultaneous
  * logout/login loops from triggering repeated session errors. */
 var _inFlight = new Map();

 async function request(method, path, opts = {}) {
  const { body, formData, timeout = DEFAULT_TIMEOUT_MS, headers = {}, raw = false, retries = MAX_GET_RETRIES } = opts;
  const isIdempotent = method === "GET" || method === "HEAD";

  // Configuration error: surface immediately instead of hitting localhost.
  let targetUrl;
  try {
   targetUrl = url(path);
  } catch (configErr) {
   throw new ApiError(
    configErr.message || "API base URL is not configured.",
    0,
    null,
    { configError: true }
   );
  }

  const attempt = async (attemptNum) => {
   const controller = new AbortController();
   const timer = setTimeout(() => controller.abort(), timeout);

   const init = {
    method,
    credentials: "include",
    signal: controller.signal,
    headers: Object.assign({}, headers),
   };

   // Attach Supabase Bearer token if session is active
   let sbToken = "";
   if (window.Auth && typeof window.Auth.getAccessToken === "function") {
    sbToken = window.Auth.getAccessToken();
   }
   if (sbToken) {
    init.headers["Authorization"] = "Bearer " + sbToken;
   } else if (method !== "GET" && method !== "HEAD") {
    const csrf = await ensureCsrf();
    if (csrf) init.headers["X-CSRF-Token"] = csrf;
   }

   if (formData) {
    init.body = formData; // browser sets multipart boundary
   } else if (body !== undefined) {
    init.headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(body);
   }

   let res;
   try {
    res = await fetch(targetUrl, init);
   } catch (err) {
    clearTimeout(timer);
    if (err.name === "AbortError") {
     throw new ApiError(
      "The request timed out after " + Math.round(timeout / 1000) + "s. The server may still be processing.",
      0,
      null
     );
    }
    throw new ApiError(
     "Could not connect to server at " + targetUrl + ". Please try again in a moment.",
     0,
     null
    );
   }
   clearTimeout(timer);

   if (raw) return res;

   const ct = res.headers.get("content-type") || "";
   let data = null;
   if (ct.includes("application/json")) {
    try { data = await res.json(); } catch (_) { data = null; }
   } else {
    const text = await res.text();
    data = text || null;
   }

   if (!res.ok) {
    if (res.status === 403 && data && typeof data.detail === "string" && data.detail.indexOf("CSRF") >= 0) {
     activeCsrfToken = "";
    }
    const err = new ApiError(humanizeStatus(res.status, data), res.status, data);
    if (res.status === 401 && !path.includes("/auth/login") && !path.includes("/auth/register")) {
     err.sessionExpired = true;
    }
    throw err;
   }
   return data;
  };

  // Retry only safe/idempotent GET requests on transient network failures.
  try {
   return await attempt(0);
  } catch (err) {
   if (isIdempotent && retries > 0 && (err.status === 0 || err.status === 503)) {
    // brief backoff before retry
    await new Promise((r) => setTimeout(r, 500));
    return attempt(1);
   }
   throw err;
  }
 }

 /** Upload with real XHR progress events (fetch cannot report upload progress). */
 async function uploadWithProgress(path, formData, onProgress) {
  let targetUrl;
  try { targetUrl = url(path); }
  catch (configErr) {
   throw new ApiError(configErr.message || "API base URL is not configured.", 0, null, { configError: true });
  }
  let authToken = "";
  try {
   if (window.Auth && typeof window.Auth.getAccessToken === "function") {
    authToken = window.Auth.getAccessToken();
   }
  } catch (_) { authToken = ""; }
  const csrf = authToken ? "" : await ensureCsrf();

  return new Promise(function (resolve, reject) {
   const xhr = new XMLHttpRequest();
   xhr.open("POST", targetUrl, true);
   xhr.withCredentials = true;
   xhr.timeout = UPLOAD_TIMEOUT_MS;
   if (authToken) xhr.setRequestHeader("Authorization", "Bearer " + authToken);
   else if (csrf) xhr.setRequestHeader("X-CSRF-Token", csrf);

   xhr.upload.onprogress = function (evt) {
    if (evt.lengthComputable && typeof onProgress === "function") {
     onProgress(Math.round((evt.loaded / evt.total) * 100));
    }
   };
   xhr.onload = function () {
    let data = null;
    try { data = xhr.responseText ? JSON.parse(xhr.responseText) : null; } catch (_) { data = xhr.responseText || null; }
    if (xhr.status >= 200 && xhr.status < 300) { resolve(data); return; }
    const err = new ApiError(humanizeStatus(xhr.status, data), xhr.status, data);
    if (xhr.status === 401) err.sessionExpired = true;
    reject(err);
   };
   xhr.onerror = function () {
    reject(new ApiError("Network error: could not reach backend at " + targetUrl + ".", 0, null));
   };
   xhr.ontimeout = function () {
    reject(new ApiError("The upload timed out after " + Math.round(UPLOAD_TIMEOUT_MS / 1000) + "s. The server may still be processing.", 0, null));
   };
   xhr.send(formData);
  });
 }

 /** Authenticated binary download (CSV/JSON exports cannot rely on plain links). */
 async function download(path, filename) {
  const res = await request("GET", path, { raw: true, timeout: UPLOAD_TIMEOUT_MS, retries: 0 });
  if (!res.ok) {
   let data = null;
   try { data = await res.json(); } catch (_) { data = null; }
   throw new ApiError(humanizeStatus(res.status, data), res.status, data);
  }
  const blob = await res.blob();
  const objectUrl = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = objectUrl;
  a.download = filename || "expirysense-export";
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(function () { URL.revokeObjectURL(objectUrl); }, 1500);
 }

 /** Backend health check. Returns true when the backend is reachable and healthy. */
 async function health() {
  try {
   const r = await request("GET", "/api/health", { timeout: 8000, retries: 0 });
   return r && r.status === "ok";
  } catch (_) {
   return false;
  }
 }

 /** Backend readiness check (OCR engine, DB). */
 async function ready() {
  try {
   const r = await request("GET", "/api/health/ready", { timeout: 8000, retries: 0 });
   return r && r.ok !== false && r.status !== "error";
  } catch (_) {
   return false;
  }
 }

 const api = {
  ApiError,
  apiBase: base,
  apiUrl: url,
  getCookie,
  setCsrfToken,
  health: health,
  ready: ready,
  isConfigured: function () {
   return window.ApiConfig ? window.ApiConfig.isConfigured() : false;
  },
  configError: function () {
   return window.ApiConfig ? window.ApiConfig.configError() : null;
  },
  get: (path, opts) => request("GET", path, opts),
  post: (path, body, opts) => request("POST", path, Object.assign({ body }, opts)),
  patch: (path, body, opts) => request("PATCH", path, Object.assign({ body }, opts)),
  del: (path, opts) => request("DELETE", path, opts),
  upload: (path, formData, opts) => request("POST", path, Object.assign({ formData, timeout: UPLOAD_TIMEOUT_MS }, opts)),
  uploadWithProgress: uploadWithProgress,
  download: download,
  /** Image URL for <img src>. Accepts an id or a server-issued signed path. */
  imageUrl: (image) => {
   if (!image) return "";
   if (typeof image === "string") {
    if (image.startsWith("http://") || image.startsWith("https://") || image.startsWith("data:") || image.startsWith("blob:")) {
     return image;
    }
    if (image.indexOf("/api/") === 0) return url(image);
   }
   return url("/api/scans/images/" + image);
  },
  /** Fetch an image as object URL (for canvas/evidence overlays). */
  async blobUrl(image) {
   if (!image) return "";
   if (typeof image === "string" && (image.startsWith("blob:") || image.startsWith("data:"))) {
    return image;
   }
   let targetUrl;
   if (typeof image === "string" && (image.startsWith("http://") || image.startsWith("https://"))) {
    targetUrl = image;
   } else {
    const target = (typeof image === "string" && image.indexOf("/api/") === 0)
     ? image
     : "/api/scans/images/" + image;
    targetUrl = url(target);
   }
   const res = await fetch(targetUrl, { credentials: "include" });
   if (!res.ok) throw new ApiError("Could not load image", res.status, null);
   const blob = await res.blob();
   return URL.createObjectURL(blob);
  },
 };

 window.Api = api;
 window.ApiError = ApiError;
})();
