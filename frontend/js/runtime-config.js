/**
 * runtime-config.js — Runtime API base URL hook for split-origin hosting (e.g. GitHub Pages).
 *
 * Loaded before api-config.js and api.js.
 * During CI/CD deployment, if EXPIRYSENSE_API_BASE is configured in repository
 * variables, this file sets window.__EXPIRYSENSE_API_BASE__ to that HTTPS origin.
 * Never hardcodes localhost or a placeholder backend URL.
 */
window.__EXPIRYSENSE_API_BASE__ = window.__EXPIRYSENSE_API_BASE__ || "";
