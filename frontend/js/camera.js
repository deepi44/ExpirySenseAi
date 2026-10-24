/**
 * camera.js — working capture flow on top of navigator.mediaDevices.getUserMedia.
 * Start / switch / capture / retake / use-photo / remove / close, max 3 photos.
 * Every error path surfaces a real message + fallback to Browse Photos.
 */
(function () {
  "use strict";

  const MAX = 3;
  let stream = null;
  let facingMode = "environment"; // rear camera preferred on phones
  let videoEl = null;
  let onPhoto = null; // callback(blob, objectUrl)

  function supported() {
    return !!(navigator.mediaDevices && navigator.mediaDevices.getUserMedia);
  }

  function isSecure() {
    return window.isSecureContext === true;
  }

  function active() { return !!stream; }

  async function start(video, facing, onPhotoCb) {
    videoEl = video;
    onPhoto = onPhotoCb || null;
    if (facing) facingMode = facing;
    stop(); // close any previous stream first

    if (!supported()) {
      throw new Error("This browser does not support camera access. Use Browse Photos instead.");
    }
    if (!isSecure() && !["localhost", "127.0.0.1"].includes(location.hostname)) {
      throw new Error("Camera requires a secure context (HTTPS or localhost). Use Browse Photos instead.");
    }
    const constraints = {
      audio: false,
      video: {
        facingMode: { ideal: facingMode },
        width: { ideal: 1280 },
        height: { ideal: 720 },
      },
    };
    try {
      stream = await navigator.mediaDevices.getUserMedia(constraints);
    } catch (err) {
      stream = null;
      throw friendlyError(err);
    }
    videoEl.srcObject = stream;
    videoEl.setAttribute("playsinline", "true");
    videoEl.muted = true;
    try {
      await videoEl.play();
    } catch (err) {
      stop();
      throw new Error("Video preview failed to start (" + (err && err.name ? err.name : "playback error") + "). Use Browse Photos instead.");
    }
    return true;
  }

  function friendlyError(err) {
    const name = (err && err.name) || "";
    if (name === "NotAllowedError" || name === "SecurityError") {
      return new Error("Camera permission was denied. Allow camera access in the browser prompt, or use Browse Photos.");
    }
    if (name === "NotFoundError" || name === "OverconstrainedError") {
      return new Error("No camera was found on this device. Use Browse Photos instead.");
    }
    if (name === "NotReadableError" || name === "TrackStartError" || name === "AbortError") {
      return new Error("The camera is already in use by another app. Close it and retry, or use Browse Photos.");
    }
    if (name === "NotSupportedError") {
      return new Error("Camera is not supported here (insecure context or old browser). Use Browse Photos.");
    }
    return new Error("Could not start the camera (" + (name || "unknown error") + "). Use Browse Photos instead.");
  }

  async function switchFacing() {
    facingMode = facingMode === "environment" ? "user" : "environment";
    if (!active() || !videoEl) return facingMode;
    const cb = onPhoto;
    await start(videoEl, facingMode, cb);
    return facingMode;
  }

  function capture() {
    if (!stream || !videoEl || videoEl.readyState < 2 || videoEl.videoWidth === 0) {
      throw new Error("No live camera frame is available yet — wait a moment and retry.");
    }
    const canvas = document.createElement("canvas");
    canvas.width = videoEl.videoWidth;
    canvas.height = videoEl.videoHeight;
    const ctx = canvas.getContext("2d");
    ctx.drawImage(videoEl, 0, 0, canvas.width, canvas.height);
    return new Promise((resolve, reject) => {
      canvas.toBlob((blob) => {
        if (!blob || blob.size === 0) {
          reject(new Error("Capture produced an empty image. Retry."));
          return;
        }
        const url = URL.createObjectURL(blob);
        resolve({ blob, url, width: canvas.width, height: canvas.height });
      }, "image/jpeg", 0.92);
    });
  }

  function stop() {
    if (stream) {
      try {
        stream.getTracks().forEach((t) => { try { t.stop(); } catch (_) {} });
      } catch (_) {}
      stream = null;
    }
    if (videoEl) {
      try { videoEl.pause(); } catch (_) {}
      videoEl.srcObject = null;
    }
  }

  window.Camera = {
    MAX, supported, active, start, stop, capture, switchFacing,
    get facingMode() { return facingMode; },
  };

  window.addEventListener("pagehide", stop);
  window.addEventListener("beforeunload", stop);
})();
