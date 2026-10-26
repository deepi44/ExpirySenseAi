/* scanner.js — Complete Scan pipeline: photo upload (1-3) / live camera, OCR analysis,
  Trust Score breakdown, Expiry Evidence Map overlay, user review/save, and saved
  products displayed directly on the Scan page (no separate Products page). */
(function () {
 "use strict";

 var MAX_FILES = 3;
 var ACCEPT = ["image/jpeg", "image/png", "image/webp"];
 var CATS = ["Medicine", "Food", "Cosmetics", "Other"];
 var AUTOSAVE_TRUST_THRESHOLD = 50;

 function categoryOptions(selected) {
  var list = CATS.slice();
  // Keep a legacy value visible only when an existing product already uses it;
  // the API maps it to the canonical category on save.
  if (selected && list.indexOf(selected) < 0) list.push(selected);
  return list;
 }

 var state = {
  files: [],
  analysis: null,
  scanId: 0,
  imageIds: [],
  imageUrls: [],
  busy: false,
  simple: false,
  selectedCandidateIdx: null,
  saving: false,
  autoSaved: false,
  products: [],
  productsLoaded: false,
  manualAddVisible: false
 };

 function A() { return window.App; }
 function esc(s) { return A().esc(s); }

 function resetState() {
  if (window.Camera && window.Camera.active()) {
   try { window.Camera.stop(); } catch (_) {}
  }
  state.files = [];
  state.analysis = null;
  state.scanId = 0;
  state.imageIds = [];
  state.imageUrls = [];
  state.busy = false;
  state.selectedCandidateIdx = null;
  state.saving = false;
  state.autoSaved = false;
  state.productsLoaded = false;
 }

 function fileProblem(f) {
  if (ACCEPT.indexOf(f.type) < 0) {
   return "Unsupported file type (" + (f.type || "unknown") + "). Please use JPEG, PNG, or WebP.";
  }
  if (f.size > 8 * 1024 * 1024) {
   return f.name + " exceeds the 8 MB maximum size.";
  }
  return "";
 }

 function addFiles(list, host) {
  var errs = [];
  for (var i = 0; i < list.length; i++) {
   if (state.files.length >= MAX_FILES) {
    errs.push("Maximum " + MAX_FILES + " photos allowed per scan.");
    break;
   }
   var f = list[i];
   var p = fileProblem(f);
   if (p) { errs.push(p); continue; }
   state.files.push(f);
  }
  state.analysis = null;
  state.scanId = 0;
  state.imageIds = [];
  state.imageUrls = [];
  state.autoSaved = false;
  renderPreviews(host);
  paintResult(host);
  return errs;
 }

 function renderPreviews(host) {
  var wrap = host.querySelector("[data-previews]");
  var countEl = host.querySelector("[data-count]");
  var analyzeBtn = host.querySelector("[data-analyze]");
  var clearBtn = host.querySelector("[data-clear]");

  if (!wrap) return;
  wrap.innerHTML = "";

  if (!state.files.length) {
   wrap.innerHTML = '<p class="muted small center" style="grid-column: 1/-1; padding: 1rem;">No photos selected yet. Use the camera or browse files above.</p>';
  }

  state.files.forEach(function (f, idx) {
   var url = URL.createObjectURL(f);
   var card = document.createElement("div");
   card.className = "preview-card";
   card.innerHTML =
    '<button class="remove-btn" type="button" title="Remove photo" aria-label="Remove photo ' + (idx + 1) + '">&times;</button>' +
    '<img alt="Product photo ' + (idx + 1) + '" src="' + url + '">' +
    '<div class="preview-meta">' +
     '<strong>Photo ' + (idx + 1) + '</strong><br>' +
     '<span class="tiny muted">' + esc(f.name) + ' (' + Math.round(f.size / 1024) + ' KB)</span>' +
    '</div>';

   card.querySelector(".remove-btn").addEventListener("click", function () {
    URL.revokeObjectURL(url);
    state.files.splice(idx, 1);
    state.analysis = null;
    state.scanId = 0;
    state.imageIds = [];
    state.imageUrls = [];
    state.autoSaved = false;
    renderPreviews(host);
    paintResult(host);
   });
   wrap.appendChild(card);
  });

  if (countEl) countEl.textContent = state.files.length + " / " + MAX_FILES + " photos selected";
  if (analyzeBtn) {
   analyzeBtn.disabled = state.busy || state.files.length === 0;
   analyzeBtn.innerHTML = state.busy ? '<span class="spinner" style="width:18px;height:18px;border-width:2px;display:inline-block;vertical-align:middle;margin-right:6px;"></span> Processing OCR…' : 'Run verification scan (' + state.files.length + ')';
  }
  if (clearBtn) clearBtn.hidden = state.files.length === 0;
 }

 function scanProgressHtml(percent, stage) {
  var pct = Math.max(0, Math.min(100, Math.round(percent || 0)));
 var analyzing = pct >= 100;
 var steps = [
  ["upload", "Uploading photos", analyzing],
  ["ocr", "Reading text", false],
  ["dates", "Extracting dates", false],
  ["category", "Detecting category", false],
  ["save", "Saving scan record", stage === "finalize"]
 ];
 var stepHtml = steps.map(function (s) {
  var cls = s[2] ? "done" : ((s[0] === "ocr" || s[0] === "dates" || s[0] === "category") && analyzing ? "active" : "");
  return '<div class="scan-step ' + cls + '"><span class="scan-dot"></span>' + s[1] + '</div>';
 }).join("");
 return '<div class="card scan-progress">' +
  '<div class="row between"><strong>Verifying your product</strong><span class="muted small">' +
   (stage === "finalize" ? "Saving result" : (analyzing ? "Reading text and detecting category" : pct + "% uploaded")) + '</span></div>' +
  '<div class="progress-track"><div class="progress-fill" style="width:' + pct + '%"></div></div>' +
  '<div class="scan-steps">' + stepHtml + '</div>' +
  '<p class="muted small">Upload progress is exact. OCR and category analysis usually finish in a few seconds; large or blurry photos can take longer. Keep this tab open.</p>' +
 '</div>';
 }

  function jobProgressHtml(percent, stage) {
   var pct = Math.max(0, Math.min(100, Math.round(percent || 0)));
   var steps = [
    ["upload", "Photos saved", true],
    ["ocr", "Reading label text", pct >= 65],
    ["dates", "Extracting dates", pct >= 78],
    ["fields", "Product name and category", pct >= 90],
    ["save", "Saving scan record", pct >= 97]
   ];
   var activeAssigned = false;
   var stepHtml = steps.map(function (s) {
    var cls = s[2] ? "done" : "";
    if (!cls && !activeAssigned) { cls = "active"; activeAssigned = true; }
    return '<div class="scan-step ' + cls + '"><span class="scan-dot"></span>' + s[1] + '</div>';
   }).join("");
   return '<div class="card scan-progress">' +
    '<div class="row between"><strong>Verifying your product</strong><span class="muted small">' +
     esc(stage || "Queued") + '</span></div>' +
    '<div class="progress-track"><div class="progress-fill" style="width:' + Math.max(4, pct) + '%"></div></div>' +
    '<div class="scan-steps">' + stepHtml + '</div>' +
    '<p class="muted small">Your photos are saved. Analysis runs on the server, so it is safe to switch tabs. ' +
     'Progress shown here comes from the analysis worker.</p>' +
    '</div>';
  }

  function wait(ms) {
   return new Promise(function (resolve) { setTimeout(resolve, ms); });
  }

  async function waitForScanJob(jobId, resBox) {
   for (var attempt = 0; attempt < 1800; attempt++) {
    var job = await window.Api.get("/api/scans/jobs/" + jobId);
    if (job.status === "done" && job.result) return job.result;
    if (job.status === "failed") throw new Error(job.error || "The analysis failed on the server.");
    if (job.status === "cancelled") throw new Error("This scan was cancelled.");
    resBox.innerHTML = jobProgressHtml(job.progress, job.stage);
    await wait(900);
   }
   throw new Error("Analysis is taking longer than expected. The job is still stored on the server.");
  }

  function cameraPanel(host) {
  var box = host.querySelector("[data-camera]");
  if (!box) return;
  var supportedCam = window.Camera && window.Camera.supported();

  box.innerHTML =
   '<div class="row between">' +
    '<strong>Live Camera Scanner</strong>' +
    '<span class="muted small">High-resolution label capture</span>' +
   '</div>' +
   (supportedCam ? '' : '<p class="form-error">Camera API is not supported in this browser environment or requires HTTPS/localhost. Please use Browse Photos.</p>') +
   '<div class="camera-box">' +
    '<video data-video playsinline muted hidden></video>' +
    '<canvas data-shot class="hidden"></canvas>' +
   '</div>' +
   '<p data-camerr class="form-error" role="alert" hidden></p>' +
   '<div class="camera-controls">' +
    '<button class="btn primary" type="button" data-camstart ' + (supportedCam ? '' : 'disabled') + '>Open Camera</button>' +
    '<button class="btn" type="button" data-camswitch hidden> Switch Camera</button>' +
    '<button class="btn primary" type="button" data-capture hidden> Capture Photo</button>' +
    '<button class="btn" type="button" data-camclose hidden>✕ Close Camera</button>' +
    '<button class="btn" type="button" data-usephoto hidden>✓ Add Captured Photo</button>' +
    '<button class="btn" type="button" data-retake hidden>Retake</button>' +
   '</div>';

  var video = box.querySelector("[data-video]");
  var shot = box.querySelector("[data-shot]");
  var errEl = box.querySelector("[data-camerr]");
  var btnStart = box.querySelector("[data-camstart]");
  var btnSwitch = box.querySelector("[data-camswitch]");
  var btnCapture = box.querySelector("[data-capture]");
  var btnClose = box.querySelector("[data-camclose]");
  var btnUse = box.querySelector("[data-usephoto]");
  var btnRetake = box.querySelector("[data-retake]");

  var capturedBlob = null;

  function showErr(msg) {
   errEl.textContent = msg || "";
   errEl.hidden = !msg;
  }

  function setLiveMode(isLive) {
   video.hidden = !isLive;
   btnStart.hidden = isLive;
   btnSwitch.hidden = !isLive;
   btnCapture.hidden = !isLive;
   btnClose.hidden = !isLive;
   shot.classList.add("hidden");
   btnUse.hidden = true;
   btnRetake.hidden = true;
  }

  btnStart.addEventListener("click", async function () {
   showErr("");
   try {
    await window.Camera.start(video, window.Camera.facingMode);
    setLiveMode(true);
   } catch (err) {
    showErr(err.message || "Failed to start camera.");
    setLiveMode(false);
   }
  });

  btnClose.addEventListener("click", function () {
   window.Camera.stop();
   setLiveMode(false);
   showErr("");
  });

  btnSwitch.addEventListener("click", async function () {
   showErr("");
   try {
    await window.Camera.switchFacing();
   } catch (err) {
    showErr(err.message || "Could not switch camera.");
   }
  });

  btnCapture.addEventListener("click", async function () {
   showErr("");
   try {
    var cap = await window.Camera.capture();
    capturedBlob = cap.blob;
    shot.width = cap.width;
    shot.height = cap.height;
    var ctx = shot.getContext("2d");
    ctx.drawImage(video, 0, 0);
    shot.classList.remove("hidden");
    video.hidden = true;
    btnCapture.hidden = true;
    btnSwitch.hidden = true;
    btnUse.hidden = false;
    btnRetake.hidden = false;
   } catch (err) {
    showErr(err.message || "Failed to capture photo.");
   }
  });

  btnRetake.addEventListener("click", function () {
   capturedBlob = null;
   shot.classList.add("hidden");
   video.hidden = false;
   btnCapture.hidden = false;
   btnSwitch.hidden = false;
   btnUse.hidden = true;
   btnRetake.hidden = true;
  });

  btnUse.addEventListener("click", function () {
   if (!capturedBlob) return;
   if (state.files.length >= MAX_FILES) {
    showErr("Maximum " + MAX_FILES + " photos reached. Remove an existing photo first.");
    return;
   }
   var file = new File([capturedBlob], "capture-" + Date.now() + ".jpg", { type: "image/jpeg" });
   capturedBlob = null;
   shot.classList.add("hidden");
   btnUse.hidden = true;
   btnRetake.hidden = true;
   setLiveMode(true);
   state.files.push(file);
   state.analysis = null;
   state.scanId = 0;
   state.autoSaved = false;
   renderPreviews(host);
   paintResult(host);
   A().toast("Photo captured and added (" + state.files.length + "/" + MAX_FILES + ").", "success");
  });
 }

 function paintResult(host) {
  var box = host.querySelector("[data-result]");
  if (!box) return;
  var an = state.analysis;
  if (!an) {
   box.innerHTML =
    '<div class="empty-state" style="padding: 2.5rem 1rem;">' +
     '<div style="font-size: 2.8rem; margin-bottom: .4rem;"></div>' +
     '<strong>Ready to Analyze</strong>' +
     '<p class="muted small" style="max-width: 440px;">Select or take up to 3 clear product label photos, then click "Run verification scan". OpenCV quality filtering and EasyOCR recognition will extract dates and compute an explainable Trust Score.</p>' +
    '</div>';
   return;
  }

  var bannerClass = an.status || "VERIFICATION_REQUIRED";
  var statusLabels = {
   SAFE: "✓ SAFE — VERIFIED PRODUCT",
   EXPIRING_SOON: " EXPIRING SOON",
   EXPIRED: " EXPIRED PRODUCT",
   VERIFICATION_REQUIRED: " VERIFICATION REQUIRED" };
  var verdictLabel = statusLabels[an.status] || an.status;

  var analysisWarning = "";
  if (an.analysis_ok === false) {
   analysisWarning =
    '<div class="alert error" style="margin-top: .6rem; padding: .75rem 1rem;">' +
     '<strong>Analysis failed, photos kept.</strong> ' +
     esc(an.error || "The OCR pipeline could not finish.") +
     ' Retry the scan or enter the product details manually below.' +
    '</div>';
  }

  var verificationWarning = "";
  if (an.status === "VERIFICATION_REQUIRED") {
   verificationWarning =
    '<div class="alert warning" style="margin-top: .6rem; padding: .75rem 1rem;">' +
     '<strong> Human Verification Required:</strong> Reliable expiry evidence was incomplete or ambiguous. ' +
     'Please inspect the detected dates & evidence map below, select or correct the dates manually, then click "Confirm & Save Product".' +
    '</div>';
  }

  var ambiguityWarning = "";
  if (an.ambiguous) {
   ambiguityWarning =
    '<div class="alert warning" style="margin-top: .6rem; padding: .65rem .9rem;">' +
     ' <strong>Ambiguous Date Format:</strong> Date numbers could represent either Day/Month or Month/Day (e.g. 05/06). ' +
     'Please verify against your local country convention before saving.' +
    '</div>';
  }

  // Key Extracted Dates Summary Strip
  var datesSummary =
   '<div class="card soft" style="margin-top: .8rem; padding: .8rem 1rem;">' +
    '<div class="grid cols-3" style="gap: .8rem;">' +
     '<div>' +
      '<span class="tiny muted uppercase" style="font-weight: 700; letter-spacing: .04em;">Expiry Date</span><br>' +
      '<strong style="font-size: 1.15rem; color: ' + (an.expiry_date ? 'var(--text)' : 'var(--danger)') + ';">' +
       (an.expiry_date ? esc(an.expiry_date) : "Not Detected") +
      '</strong><br>' +
      '<span class="tiny muted">' + (an.derived_explanation ? esc(an.derived_explanation) : (an.expiry_date ? "Direct OCR label extraction" : "No expiry date parsed")) + '</span>' +
     '</div>' +
     '<div>' +
      '<span class="tiny muted uppercase" style="font-weight: 700; letter-spacing: .04em;">Manufacturing Date</span><br>' +
      '<strong style="font-size: 1.15rem;">' + (an.mfg_date ? esc(an.mfg_date) : "None") + '</strong><br>' +
      '<span class="tiny muted">' + (an.mfg_date ? "Found with MFG keyword / role" : "Optional field") + '</span>' +
     '</div>' +
     '<div>' +
      '<span class="tiny muted uppercase" style="font-weight: 700; letter-spacing: .04em;">Classification Role & Format</span><br>' +
      '<strong>' + esc(an.date_role || "Unspecified") + ' (' + esc(an.expiry_precision || "day") + ')</strong><br>' +
      '<span class="tiny muted">' + (an.expiry_date ? "Calendar validation passed" : "Validation pending") + '</span>' +
     '</div>' +
    '</div>' +
   '</div>';

  var fieldsSummary =
   '<div class="card soft" style="margin-top: .6rem; padding: .8rem 1rem;">' +
    '<div class="grid cols-3" style="gap: .8rem;">' +
     '<div>' +
      '<span class="tiny muted uppercase" style="font-weight: 700; letter-spacing: .04em;">Category</span><br>' +
      '<strong>' + esc(an.category || "Other") + '</strong><br>' +
      '<span class="tiny muted">' + (an.category_source === "default"
       ? "No reliable keyword evidence — choose manually" : (an.category_needs_confirmation
        ? "Ambiguous label evidence — please confirm" : Math.round((an.category_confidence || 0) * 100) + "% keyword confidence")) + '</span>' +
     '</div>' +
     '<div>' +
      '<span class="tiny muted uppercase" style="font-weight: 700; letter-spacing: .04em;">Brand</span><br>' +
      '<strong>' + esc(an.brand || "Not detected") + '</strong><br>' +
      '<span class="tiny muted">' + (an.brand ? "Explicit brand label found" : "Optional — add if printed") + '</span>' +
     '</div>' +
     '<div>' +
      '<span class="tiny muted uppercase" style="font-weight: 700; letter-spacing: .04em;">Batch / Lot</span><br>' +
      '<strong>' + esc(an.batch_number || "Not detected") + '</strong><br>' +
      '<span class="tiny muted">' + (an.batch_number ? "Found in OCR text" : "Optional") + '</span>' +
     '</div>' +
    '</div>' +
   '</div>';

  var canAutoSave = an.trust_score >= AUTOSAVE_TRUST_THRESHOLD &&
   an.status !== "VERIFICATION_REQUIRED" &&
   an.expiry_date &&
   !an.ambiguous &&
   !an.category_needs_confirmation &&
   an.analysis_ok !== false &&
   !state.autoSaved;

  var autoSaveNotice = canAutoSave ?
   '<div class="alert info" style="margin-top: .6rem; padding: .75rem 1rem;">' +
    '<strong> High-confidence scan detected.</strong> Product will be auto-saved in 3 seconds. ' +
    '<button class="btn small" type="button" data-cancel-autosave style="margin-left: 1rem;">Cancel & Edit</button>' +
   '</div>' : '';

  var html =
   '<div class="verdict-banner ' + esc(bannerClass) + '">' +
    '<div>' +
     '<div class="verdict-text">' + esc(verdictLabel) + '</div>' +
     '<p style="margin: .25rem 0 0; font-size: .92rem;">' + esc(an.explanation || "Verification evaluation completed.") + '</p>' +
    '</div>' +
    '<div class="trust-meter">' +
     '<div style="text-align: right;">' +
      '<div style="font-size: .75rem; text-transform: uppercase; letter-spacing: .05em; font-weight: 700;">Trust Score</div>' +
      '<div style="font-size: 1.6rem; font-weight: 800;">' + an.trust_score + '<span style="font-size: .9rem; font-weight: normal; color: var(--muted);">/100</span></div>' +
     '</div>' +
     '<div class="trust-track"><div class="trust-fill" style="width: ' + Math.max(4, Math.min(100, an.trust_score)) + '%;"></div></div>' +
    '</div>' +
   '</div>' +

   autoSaveNotice +

   '<p class="muted tiny" style="margin: .4rem 0 0; line-height: 1.4;">' +
    ' <strong>What this score measures:</strong> Extraction & evidence confidence based on image quality, text readability, and date-role classification. ' +
    'It does <em>not</em> represent a chemical or biological safety guarantee.' +
   '</p>' +

   analysisWarning +
   verificationWarning +
   ambiguityWarning +
   datesSummary +
   fieldsSummary +

   '<div class="row between" style="margin-top: .9rem;">' +
    '<div class="row gap">' +
     '<button class="btn small" type="button" data-toggleadv>' + (state.simple ? " Show Technical Breakdown" : " Simple Mode") + '</button>' +
    '</div>' +
    '<span class="muted small">Engine: ' + esc(an.ocr_engine || "EasyOCR") + ' · ' + (an.candidates ? an.candidates.length : 0) + ' candidate(s) found</span>' +
   '</div>' +

   '<div data-adv-zone' + (state.simple ? ' class="hidden"' : '') + ' style="margin-top: .9rem;"></div>' +
   '<div data-evidence-zone style="margin-top: .9rem;"></div>' +
   '<div data-save-zone style="margin-top: .9rem;"></div>';

  box.innerHTML = html;

  var cancelBtn = box.querySelector("[data-cancel-autosave]");
  if (cancelBtn) {
   cancelBtn.addEventListener("click", function () {
    // Cancel auto-save by triggering the normal save form
    renderSaveForm(box.querySelector("[data-save-zone]"), host, an);
   });
  }

  // Auto-save timer for high-confidence scans
  if (canAutoSave) {
   setTimeout(function () {
    if (state.autoSaved) return;
    autoSaveProduct(host, an);
   }, 3000);
  }

  box.querySelector("[data-toggleadv]").addEventListener("click", function () {
   state.simple = !state.simple;
   paintResult(host);
  });

  renderAdvanced(box.querySelector("[data-adv-zone]"), an);
  renderEvidenceMap(box.querySelector("[data-evidence-zone]"), an, host);
  renderSaveForm(box.querySelector("[data-save-zone]"), host, an);
 }

 function recommendedAction(component, isDeducted) {
  if (!isDeducted) return "Full credit awarded.";
  switch (component) {
   case "image_quality":
    return "Action: Retake in bright, even lighting without direct flash glare or motion blur.";
   case "role_classification":
    return "Action: Ensure the 'EXP', 'MFG', or 'USE BY' label prefix is clearly visible in the frame.";
   case "ocr_confidence":
    return "Action: Hold the camera steady and position lens directly facing the printed date stamp.";
   case "keyword_evidence":
    return "Action: Include the packaging header text showing explicit date keywords.";
   case "date_validity":
    return "Action: Check that printed year/month numbers are not smudged or cut off.";
   case "cross_image_agreement":
    return "Action: Capture 2 or 3 distinct photos showing the date from slightly different angles.";
   case "conflict_penalty":
    return "Action: Multiple conflicting dates found. Inspect physical label and select the correct date below.";
   default:
    return "Action: Check label and verify date format.";
  }
 }

 function renderAdvanced(container, an) {
  if (!container) return;
  var breakdown = an.score_breakdown || [];
  var stages = an.stages || [];
  var qualities = an.quality || [];

  var bHtml = breakdown.length ? breakdown.map(function (b) {
   var w = Math.round((Math.abs(b.contribution || 0) / Math.max(1, Math.abs(b.weight || 25))) * 100);
   var isNeg = (b.contribution || 0) < 0;
   var hasDeduction = b.weight > 0 && b.contribution < b.weight;
   var deductionPts = hasDeduction ? (b.weight - b.contribution) : 0;
   var actionText = recommendedAction(b.component, hasDeduction || isNeg);

   return '<div style="margin-bottom: .8rem; padding-bottom: .6rem; border-bottom: 1px dashed var(--border);">' +
    '<div class="row between small" style="margin-bottom: .2rem;">' +
     '<strong>' + esc(b.component.replace(/_/g, " ").toUpperCase()) + '</strong>' +
     '<span class="' + (isNeg ? 'stat-value exp' : 'stat-value safe') + '">' +
      (isNeg ? '' : '+') + b.contribution + ' pts / ' + b.weight + ' max' +
      (hasDeduction ? ' <span class="muted tiny">(-' + deductionPts + ' deduction)</span>' : '') +
     '</span>' +
    '</div>' +
    '<div class="bar-track" style="height: 8px;"><div class="bar-fill" style="width:' + Math.min(100, Math.max(0, w)) + '%; background:' + (isNeg ? 'var(--danger)' : 'var(--primary)') + '"></div></div>' +
    '<p class="tiny muted" style="margin: .25rem 0 .15rem;"><strong>Reason:</strong> ' + esc(b.reason || "") + '</p>' +
    (hasDeduction || isNeg ? '<p class="tiny" style="color: var(--warning); margin: 0;"> ' + esc(actionText) + '</p>' : '') +
   '</div>';
  }).join("") : '<p class="muted small">No breakdown items available.</p>';

  var qHtml = qualities.length ? '<div class="grid cols-3" style="gap: .6rem; margin-top: .5rem;">' +
   qualities.map(function (q, i) {
    var isSharp = (q.blur_score || 0) >= 100;
    var usable = (!q.issues || q.issues.length === 0);
    return '<div class="card soft" style="padding: .6rem;">' +
     '<strong>Image ' + (i + 1) + ' Quality</strong>' +
     '<p class="tiny muted" style="margin: .2rem 0;">' +
      'Laplacian blur: ' + Math.round(q.blur_score || 0) + ' (' + (isSharp ? 'sharp' : 'blurry') + ')<br>' +
      'Brightness: ' + Math.round(q.brightness || 0) + '/255<br>' +
      'Contrast: ' + Math.round(q.contrast || 0) + '<br>' +
      'Glare: ' + (q.glare_ratio != null ? Math.round(q.glare_ratio * 100) + '%' : '0%') +
     '</p>' +
     '<span class="badge-status ' + (usable ? 'safe' : 'soon') + '">' +
      (usable ? 'USABLE' : 'DEGRADED: ' + (q.issues || []).join(', ')) +
     '</span>' +
    '</div>';
   }).join("") + '</div>' : '';

  var rHtml = stages.length ? stages.map(function (st) {
   return '<details class="replay-step" data-status="' + esc(st.status || "ok") + '">' +
    '<summary>' +
     '<span class="step-dot"></span>' +
     '<span style="flex:1;">' + esc(st.title || st.key) + '</span>' +
     '<span class="tiny muted uppercase">' + esc(st.status || "ok") + '</span>' +
    '</summary>' +
    '<div class="step-body">' +
     '<p>' + esc(st.summary || "") + '</p>' +
     (st.data ? '<pre>' + esc(typeof st.data === "string" ? st.data : JSON.stringify(st.data, null, 2).slice(0, 4000)) + '</pre>' : '') +
    '</div>' +
   '</details>';
  }).join("") : '<p class="muted small">No pipeline stages reported.</p>';

  container.innerHTML =
   '<div class="card">' +
    '<h3>Trust Score Computation & Deduction Breakdown</h3>' +
    '<p class="muted small">Every point added or deducted is backed by verifiable OCR and image quality evidence:</p>' +
    '<div style="margin-top: .8rem;">' + bHtml + '</div>' +
    (qHtml ? '<h4 style="margin-top: 1rem;">Image Quality Diagnostics</h4>' + qHtml : '') +
    '<h4 style="margin-top: 1rem;">Verification Replay Log (' + stages.length + ' Stages)</h4>' +
    '<div style="margin-top: .5rem;">' + rHtml + '</div>' +
   '</div>';
 }

 function renderEvidenceMap(container, an, host) {
  if (!container) return;
  var candidates = an.candidates || [];
  var ocrLines = an.ocr_texts || [];
  var imageIds = (an.image_urls && an.image_urls.length)
   ? an.image_urls
   : ((an.image_ids && an.image_ids.length) ? an.image_ids : (state.imageUrls.length ? state.imageUrls : state.imageIds));

  if (!candidates.length && !ocrLines.length && !imageIds.length) {
   container.innerHTML = "";
   return;
  }

  var candListHtml = candidates.length ? candidates.map(function (c, i) {
   var isUsed = c.used || (an.expiry_date && c.parsed_date === an.expiry_date);
   var roleColor = c.role === "expiry" ? "safe" : (c.role === "mfg" ? "soon" : "ver");
   return '<div class="evidence-item ' + (isUsed ? 'used' : '') + '" data-cidx="' + i + '" data-role="' + esc(c.role || "unknown") + '">' +
    '<div class="row between">' +
     '<strong>' + esc(c.parsed_date || "Unparsed Date") + '</strong>' +
     '<span class="pill ' + roleColor + '">' + esc(c.role || "candidate") + '</span>' +
    '</div>' +
    '<div class="small" style="margin-top: .2rem;">Raw label text: <code>"' + esc(c.raw_text) + '"</code></div>' +
    '<div class="reason">Confidence: ' + Math.round((c.ocr_confidence || 0) * 100) + '% · ' + esc(c.reason || "") + '</div>' +
   '</div>';
  }).join("") : '<p class="muted small">No date candidates extracted by pattern matching.</p>';

  var imgOverlaysHtml = "";
  if (imageIds.length) {
   imgOverlaysHtml = '<div class="grid cols-2" style="gap: .8rem; margin-top: .8rem;">' +
    imageIds.map(function (imgId, idx) {
     return '<div class="card soft" style="padding: .6rem; text-align: center;">' +
      '<div style="font-weight: 700; margin-bottom: .4rem; text-align: left;" class="small">Source Photo ' + (idx + 1) + ' Evidence Map</div>' +
      '<div class="evidence-map" data-map-idx="' + idx + '" style="position: relative; display: inline-block; max-width: 100%; border: 1px solid var(--border); border-radius: 8px; overflow: hidden;">' +
       '<img src="' + window.Api.imageUrl(imgId) + '" alt="Scan source ' + (idx + 1) + '" style="max-height: 320px; width: 100%; object-fit: contain; display: block;" data-source-img="' + idx + '">' +
       '<div class="evidence-overlay" data-overlay-idx="' + idx + '" style="position: absolute; inset: 0;"></div>' +
      '</div>' +
     '</div>';
    }).join("") + '</div>';
  }

  container.innerHTML =
   '<div class="card">' +
    '<h3>Expiry Evidence Map & Detected Date Candidates</h3>' +
    '<p class="muted small">Real bounding boxes detected by EasyOCR on each photo. Click any box or candidate to select it for product saving:</p>' +
    imgOverlaysHtml +
    '<h4 style="margin-top: 1rem;">Candidate Extracted Dates (' + candidates.length + ')</h4>' +
    '<div class="evidence-list">' + candListHtml + '</div>' +
   '</div>';

  // Populate bounding boxes over images
  imageIds.forEach(function (imgId, idx) {
   var imgEl = container.querySelector('[data-source-img="' + idx + '"]');
   var overlayEl = container.querySelector('[data-overlay-idx="' + idx + '"]');
   if (!imgEl || !overlayEl) return;

   function drawBoxes() {
    var nw = imgEl.naturalWidth || imgEl.width || 800;
    var nh = imgEl.naturalHeight || imgEl.height || 600;
    overlayEl.innerHTML = "";

    candidates.forEach(function (cand, cidx) {
     if (cand.image_index !== idx || !cand.bbox || cand.bbox.length < 4) return;
     var pts = cand.bbox;
     var minX = Math.min(pts[0][0], pts[1][0], pts[2][0], pts[3][0]);
     var maxX = Math.max(pts[0][0], pts[1][0], pts[2][0], pts[3][0]);
     var minY = Math.min(pts[0][1], pts[1][1], pts[2][1], pts[3][1]);
     var maxY = Math.max(pts[0][1], pts[1][1], pts[2][1], pts[3][1]);

     var leftPct = (minX / nw) * 100;
     var topPct = (minY / nh) * 100;
     var widthPct = Math.max(2, ((maxX - minX) / nw) * 100);
     var heightPct = Math.max(2, ((maxY - minY) / nh) * 100);

     var bDiv = document.createElement("div");
     bDiv.className = "bbox" + (cand.used ? " used" : "");
     bDiv.setAttribute("data-role", cand.role || "unknown");
     bDiv.setAttribute("data-cand-idx", String(cidx));
     bDiv.style.left = leftPct + "%";
     bDiv.style.top = topPct + "%";
     bDiv.style.width = widthPct + "%";
     bDiv.style.height = heightPct + "%";
     bDiv.title = (cand.raw_text || "") + " (" + Math.round((cand.ocr_confidence || 0) * 100) + "%)";

     var label = document.createElement("span");
     label.className = "bbox-label";
     label.textContent = (cand.role || "DATE").toUpperCase() + ": " + (cand.parsed_date || cand.raw_text);
     bDiv.appendChild(label);

     bDiv.addEventListener("click", function () {
      selectCandidate(cidx, cand);
     });
     overlayEl.appendChild(bDiv);
    });
   }

   if (imgEl.complete && imgEl.naturalWidth) {
    drawBoxes();
   } else {
    imgEl.addEventListener("load", drawBoxes);
   }
  });

  function selectCandidate(cidx, cand) {
   container.querySelectorAll(".evidence-item").forEach(function (el) {
    el.classList.toggle("selected", el.getAttribute("data-cidx") === String(cidx));
   });
   container.querySelectorAll(".bbox").forEach(function (el) {
    el.classList.toggle("selected", el.getAttribute("data-cand-idx") === String(cidx));
   });

   if (cand && host) {
    var expInput = host.querySelector("#save-exp");
    var mfgInput = host.querySelector("#save-mfg");
    if (cand.role === "mfg" && mfgInput && cand.parsed_date) {
     mfgInput.value = cand.parsed_date;
    } else if (expInput && cand.parsed_date) {
     expInput.value = cand.parsed_date;
    }
   }
  }

  container.querySelectorAll(".evidence-item").forEach(function (item) {
   item.addEventListener("click", function () {
    var cidx = parseInt(item.getAttribute("data-cidx"), 10);
    selectCandidate(cidx, candidates[cidx]);
   });
  });
 }

 function renderSaveForm(container, host, an) {
  if (!container) return;

  var suggestedName = (an.product_name || "").trim();
  if (!suggestedName && an.ocr_texts && an.ocr_texts.length) {
   for (var i = 0; i < an.ocr_texts.length; i++) {
    var t = (an.ocr_texts[i].text || "").trim();
    if (t.length > 3 && !/\d{2,}/.test(t) && !/exp|mfg|best|date|batch|lot|use/i.test(t)) {
     suggestedName = t;
     break;
    }
   }
  }

  var canSave = true;

  container.innerHTML =
   '<form class="card stack" data-saveform>' +
    '<h3>' + (state.autoSaved ? 'Product Saved — Adjust or Update Details' : 'Verify and Save to Products') + '</h3>' +
    '<p class="muted small">Extracted name, category and batch are prefilled. Extraction confidence: <strong>' + (an.extraction_score || 0) + '/100</strong>. Correct any field before saving.</p>' +

    '<label for="save-name">Product Name *</label>' +
    '<input id="save-name" type="text" required maxlength="200" value="' + esc(suggestedName || "Scanned Product") + '" placeholder="e.g. Organic Almond Milk">' +

    '<div class="grid cols-2">' +
     '<div>' +
      '<label for="save-cat">Category *</label>' +
      '<select id="save-cat">' +
       categoryOptions(an.category || "Other").map(function (c) { return '<option value="' + c + '"' + (c === (an.category || "Other") ? ' selected' : '') + '>' + c + '</option>'; }).join("") +
      '</select>' +
     '</div>' +
     '<div>' +
      '<label for="save-brand">Brand / Manufacturer</label>' +
      '<input id="save-brand" type="text" maxlength="120" placeholder="Optional" value="' + esc(an.brand || "") + '">' +
     '</div>' +
    '</div>' +

    '<div class="grid cols-2">' +
     '<div>' +
      '<label for="save-exp">Expiry Date</label>' +
      '<input id="save-exp" type="date" value="' + esc(an.expiry_date || "") + '">' +
      (an.expiry_date
       ? (an.derived_explanation ? '<span class="tiny muted">' + esc(an.derived_explanation) + '</span>' : '')
       : '<span class="tiny muted">No expiry date detected. You can still save; it will be marked Needs verification and no alert will be scheduled until you add a date.</span>') +
     '</div>' +
     '<div>' +
      '<label for="save-mfg">Manufacturing Date</label>' +
      '<input id="save-mfg" type="date" value="' + esc(an.mfg_date || "") + '">' +
     '</div>' +
    '</div>' +

    '<label for="save-notes">Notes / Batch Info</label>' +
    '<textarea id="save-notes" rows="2" placeholder="Storage instructions, batch numbers, or verification notes"></textarea>' +
    (an.ambiguous ? '<label class="check"><input id="save-confirm-date" type="checkbox"> I verified the extracted expiry date on the label</label>' : '') +
    (an.category_needs_confirmation ? '<label class="check"><input id="save-confirm-category" type="checkbox"> I confirm the selected product category is correct</label>' : '') +

    '<label class="check">' +
     '<input id="save-rem" type="checkbox" checked> Enable Automated Expiry Reminders' +
    '</label>' +

    '<p data-save-err class="form-error" role="alert" hidden></p>' +

    '<div class="row" style="margin-top: .6rem;">' +
     '<button class="btn primary" type="submit" data-submitsave' + (canSave ? '' : ' disabled') + '>' + (state.autoSaved ? '✓ Update Saved Product' : '✓ Confirm & Save Product') + '</button>' +
     '<button class="btn" type="button" data-discardsave>Discard Scan</button>' +
    '</div>' +
   '</form>';

  var form = container.querySelector("[data-saveform]");
  var errEl = container.querySelector("[data-save-err]");
  var btnSubmit = container.querySelector("[data-submitsave]");
  var btnDiscard = container.querySelector("[data-discardsave]");

  btnDiscard.addEventListener("click", async function () {
   if (!state.scanId) {
    resetState();
    renderPreviews(host);
    paintResult(host);
    A().toast("Scan discarded.", "info");
    return;
   }
   try {
    await window.Api.post("/api/scans/" + state.scanId + "/discard", {});
    resetState();
    renderPreviews(host);
    paintResult(host);
    renderProducts(host);
    renderAlerts(host);
    A().toast("Scan discarded and recorded.", "info");
   } catch (err) {
    A().toast(A().errMsg(err), "error");
   }
  });

  form.addEventListener("submit", async function (e) {
   e.preventDefault();
   if (state.saving) return;
   errEl.hidden = true;
   var name = container.querySelector("#save-name").value.trim();
   var category = container.querySelector("#save-cat").value;
   var brand = container.querySelector("#save-brand").value.trim();
   var expDate = container.querySelector("#save-exp").value || null;
   var mfgDate = container.querySelector("#save-mfg").value || null;
   var notes = container.querySelector("#save-notes").value.trim();
   var rem = container.querySelector("#save-rem").checked;
   var confirmBox = container.querySelector("#save-confirm-date");
   var dateConfirmed = !!(confirmBox && confirmBox.checked);
   var catConfirmBox = container.querySelector("#save-confirm-category");
   var categoryConfirmed = !!(catConfirmBox && catConfirmBox.checked);
   var datesUnchanged = expDate === (an.expiry_date || null) && mfgDate === (an.mfg_date || null);
   var categoryUnchanged = category === (an.category || "Other");

   if (!name) {
    errEl.textContent = "Product name is required.";
    errEl.hidden = false;
    return;
   }
   if (!expDate) {
    // Allowed: the product is saved as Needs verification and no expiry
    // alert is scheduled until a date is confirmed.
    expDate = null;
   }
   if (mfgDate && mfgDate > expDate) {
    errEl.textContent = "Manufacturing date cannot be after the expiry date.";
    errEl.hidden = false;
    return;
   }
   if (an.ambiguous && datesUnchanged && !dateConfirmed) {
    errEl.textContent = "The extracted date is ambiguous. Verify it on the label and tick the confirmation box, or correct the date.";
    errEl.hidden = false;
    return;
   }
   if (an.category_needs_confirmation && categoryUnchanged && !categoryConfirmed) {
    errEl.textContent = "The category evidence is ambiguous. Choose the correct category or tick the confirmation box.";
    errEl.hidden = false;
    return;
   }

   state.saving = true;
   btnSubmit.disabled = true;
   btnSubmit.textContent = "Saving to database…";

   try {
    if (state.scanId) {
     var res = await window.Api.post("/api/scans/" + state.scanId + "/confirm", {
      name: name,
      category: category,
      brand: brand,
      batch_number: an.batch_number || "",
      expiry_date: expDate,
      mfg_date: mfgDate,
      notes: notes,
      reminder_enabled: rem,
      date_confirmed: dateConfirmed,
      category_confirmed: categoryConfirmed
     });
     state.autoSaved = true;
     A().toast(res.already_saved ? "This scan was already saved." : "Product saved successfully!", "success");
     resetState();
     A().refreshBell();
     renderProducts(host);
     renderAlerts(host);
     paintResult(host);
    } else {
     await window.Api.post("/api/products", {
      name: name,
      category: category,
      brand: brand,
      expiry_date: expDate,
      mfg_date: mfgDate,
      notes: notes,
      reminder_enabled: rem,
      trust_score: an.trust_score || 0,
      date_source: "user",
      date_role: "user" });
     A().toast("Product saved successfully!", "success");
     resetState();
     A().refreshBell();
     renderProducts(host);
     renderAlerts(host);
     paintResult(host);
    }
   } catch (err) {
    errEl.textContent = A().errMsg(err);
    errEl.hidden = false;
   } finally {
    state.saving = false;
    btnSubmit.disabled = false;
    btnSubmit.textContent = "Confirm & Save Product";
   }
  });
 }

 async function autoSaveProduct(host, an) {
  if (state.autoSaved || state.saving) return;
  state.autoSaved = true;

  var name = (an.product_name || "").trim() || "Scanned Product";
  var expDate = an.expiry_date;
  var mfgDate = an.mfg_date || null;

  try {
   state.saving = true;
   var res = await window.Api.post("/api/scans/" + state.scanId + "/confirm", {
    name: name,
    category: an.category || "Other",
    brand: (an.brand || "").trim(),
    batch_number: an.batch_number || "",
    expiry_date: expDate,
    mfg_date: mfgDate,
    notes: "Auto-saved from high-confidence scan.",
    reminder_enabled: true,
    date_confirmed: true,
    category_confirmed: true
   });
   A().toast(res.already_saved ? "Product already existed — linked to scan." : "Product auto-saved successfully!", "success");
   state.savedProductId = res.product_id;
   state.productsLoaded = false;
   A().refreshBell();
   renderProducts(host);
   renderAlerts(host);
   paintResult(host);
  } catch (err) {
   // Auto-save failed (e.g., ambiguous date). Fall through to manual save form.
   state.autoSaved = false;
   renderSaveForm(host.querySelector("[data-save-zone]"), host, an);
   A().toast("Auto-save not available — please confirm manually.", "info");
  } finally {
   state.saving = false;
  }
 }

 async function loadProducts() {
  if (state.productsLoaded) return;
  try {
   var r = await window.Api.get("/api/products?page_size=50&include_expired=true");
   state.products = r.items || [];
   state.productsLoaded = true;
  } catch (err) {
   state.products = [];
  }
 }

 function daysLabel(exp, days) {
  var d = (days == null) ? A().daysLeft(exp) : days;
  if (d == null) return "";
  if (d < 0) return "Expired " + Math.abs(d) + "d ago";
  if (d === 0) return "Expires today";
  return d + "d left";
 }

 function alertItemHtml(name, exp, extra, days) {
  return '<li class="row between" style="padding: .4rem 0; border-bottom: 1px solid var(--border);">' +
   '<span><strong>' + esc(name) + '</strong> <span class="muted tiny">' + esc(extra || "") + '</span></span>' +
   '<span class="small">' + esc(exp ? A().fmtDate(exp) : "\u2014") + ' · ' + esc(daysLabel(exp, days)) + '</span>' +
  '</li>';
 }

 async function renderAlerts(host) {
  var box = host.querySelector("[data-alerts]");
  if (!box) return;
  box.innerHTML = '<div class="loading-state" style="padding: 1rem;"><div class="spinner"></div><p>Loading expiry alerts…</p></div>';
  var d, expiredList;
  try {
   var results = await Promise.all([
    window.Api.get("/api/products/stats/dashboard"),
    window.Api.get("/api/products?status=EXPIRED&include_expired=true&page_size=5&sort=expiry_desc").catch(function () { return null; })
   ]);
   d = results[0];
   expiredList = (results[1] && results[1].items) || [];
  } catch (err) {
   box.innerHTML = A().errorBox("Could not load expiry alerts. " + A().errMsg(err), true);
   var retry = box.querySelector("[data-retry]");
   if (retry) retry.addEventListener("click", function () { renderAlerts(host); });
   return;
  }

  var upcoming = d.upcoming_reminders || [];
  var upcomingHtml = upcoming.length ? upcoming.map(function (u) {
   return alertItemHtml(u.name, u.expiry_date, u.category, u.days_left);
  }).join("") : '<li class="muted small" style="padding: .5rem 0;">No products expiring within the reminder window.</li>';

  var overdueHtml = expiredList.length ? expiredList.map(function (p) {
   return alertItemHtml(p.name, p.expiry_date, p.category, p.days_remaining);
  }).join("") : '<li class="muted small" style="padding: .5rem 0;">No overdue products.</li>';

  box.innerHTML =
   '<div class="card">' +
    '<div class="row between">' +
     '<div><h3 style="margin: 0;">Expiry Alerts &amp; Notification Summary</h3>' +
      '<p class="muted small" style="margin: .2rem 0 0;">Live summary of saved products, upcoming reminders and overdue items.</p></div>' +
     '<button class="btn small" type="button" data-alert-refresh> Refresh</button>' +
    '</div>' +
    '<div class="grid cols-3" style="gap: .7rem; margin-top: .8rem;">' +
     '<div class="card soft" style="padding: .7rem;"><span class="tiny muted uppercase">Expired / Overdue</span><br><strong style="font-size: 1.3rem; color: var(--danger);">' + (d.expired || 0) + '</strong></div>' +
     '<div class="card soft" style="padding: .7rem;"><span class="tiny muted uppercase">Expiring Soon</span><br><strong style="font-size: 1.3rem; color: var(--warning);">' + (d.expiring_soon || 0) + '</strong></div>' +
     '<div class="card soft" style="padding: .7rem;"><span class="tiny muted uppercase">Unread Alerts</span><br><strong style="font-size: 1.3rem;">' + (d.unread_notifications || 0) + '</strong></div>' +
    '</div>' +
    '<div class="grid cols-2" style="gap: 1rem; margin-top: 1rem;">' +
     '<div><h4 style="margin: 0 0 .3rem;">Upcoming Expiries</h4><ul class="list" style="list-style: none; padding: 0; margin: 0;">' + upcomingHtml + '</ul></div>' +
     '<div><h4 style="margin: 0 0 .3rem;">Overdue Products</h4><ul class="list" style="list-style: none; padding: 0; margin: 0;">' + overdueHtml + '</ul></div>' +
    '</div>' +
    '<div class="row gap" style="margin-top: .9rem;">' +
     '<button class="btn small primary" type="button" data-run-reminders> Check &amp; Trigger Reminders Now</button>' +
     '<button class="btn small" type="button" data-go-notifications>View All Notifications</button>' +
    '</div>' +
   '</div>';

  var refreshBtn = box.querySelector("[data-alert-refresh]");
  if (refreshBtn) refreshBtn.addEventListener("click", function () { renderAlerts(host); });

  var notifBtn = box.querySelector("[data-go-notifications]");
  if (notifBtn) notifBtn.addEventListener("click", function () { A().navigate("notifications"); });

  var runBtn = box.querySelector("[data-run-reminders]");
  if (runBtn) runBtn.addEventListener("click", async function () {
   runBtn.disabled = true;
   runBtn.textContent = "Checking products…";
   try {
    var res = await window.Api.post("/api/notifications/reminders/run", {});
    var created = (res.result && res.result.created) || 0;
    A().toast("Reminder check finished: " + created + " new alert(s).", "success");
    state.productsLoaded = false;
    A().refreshBell();
    await renderAlerts(host);
    renderProducts(host);
   } catch (err) {
    A().toast(A().errMsg(err), "error");
   } finally {
    runBtn.disabled = false;
    runBtn.textContent = " Check & Trigger Reminders Now";
   }
  });
 }

 function productCardHTML(p) {
  var days = p.days_remaining != null ? p.days_remaining : A().daysLeft(p.expiry_date);
  var dl = p.expiry_date ? (days == null ? "" : days < 0 ? " (Expired " + Math.abs(days) + "d ago)" : " (" + days + "d left)") : "";
  var imgHtml = "";
  if (p.images && p.images.length) {
   var firstImage = p.images[0];
   var imageSrc = firstImage.url || window.Api.imageUrl(firstImage.id);
   imgHtml = '<div class="pcard-img-wrap"><img src="' + esc(window.Api.imageUrl(imageSrc)) + '" alt="' + esc(p.name) + '" class="pcard-img" loading="lazy"></div>';
  } else {
   var icon = p.category === "Medicine" ? "Rx" : ((p.category === "Cosmetic" || p.category === "Cosmetics") ? "C" : (p.category === "Food" ? "F" : "O"));
   imgHtml = '<div class="pcard-img-wrap"><span class="pcard-img-placeholder">' + icon + '</span></div>';
  }

  var freshnessLabel = p.status === "EXPIRED" ? "Expired" :
   (p.status === "EXPIRING_SOON" ? (days === 0 ? "Expires today" : "Expiring soon") :
   (p.status === "SAFE" ? "Safe period" : "Needs confirmation"));
  var badgeHtml = (p.status === "EXPIRING_SOON" && days === 0)
   ? '<span class="badge-status soon">EXPIRES TODAY</span>' : A().badge(p.status);

  return '<article class="pcard" data-id="' + p.id + '">' +
   imgHtml +
   '<div class="row between"><strong class="pcard-title">' + esc(p.name) + '</strong>' + badgeHtml + '</div>' +
   '<p class="muted small">' + esc(p.category) + (p.brand ? " · " + esc(p.brand) : "") + "</p>" +
   '<div class="pcard-meta">' +
    '<span class="small">Expiry: <strong>' + A().fmtDate(p.expiry_date) + '</strong>' + esc(dl) + '</span><br>' +
    '<span class="tiny muted">MFG: ' + A().fmtDate(p.mfg_date) + ' · Condition: <strong>' + freshnessLabel + '</strong> · Trust: ' + A().scoreChip(p.trust_score) + '</span>' +
    (p.batch_number ? '<br><span class="tiny muted">Batch / Lot: ' + esc(p.batch_number) + '</span>' : '') +
   '</div>' +
   '<div class="row" style="margin-top: auto; padding-top: .4rem;">' +
    '<button class="btn small" data-edit type="button">Edit</button>' +
    '<button class="btn small" data-archive type="button">Archive</button>' +
    '<button class="btn small danger" data-del type="button">Delete</button>' +
   '</div>' +
  '</article>';
 }

 async function renderProducts(host) {
  var box = host.querySelector("[data-products-list]");
  if (!box) return;

  if (!state.productsLoaded) {
   await loadProducts();
  }

  var items = state.products.filter(function (p) { return !p.archived; });

  var header = '';
  if (state.productsLoaded) {
   header = '<div class="row between" style="margin-bottom: .5rem;">' +
    '<strong>Saved Products (' + items.length + ')</strong>' +
    '<button class="btn small" type="button" data-toggle-manual-add>' + (state.manualAddVisible ? "Hide Manual Add" : "+ Add Product Manually") + '</button>' +
   '</div>';
  }

  var listHtml = '';
  if (items.length === 0) {
   listHtml = '<p class="muted center">No saved products yet. Scan a product or add one manually.</p>';
  } else {
   listHtml = '<div class="pgrid">' + items.map(productCardHTML).join("") + '</div>';
  }

  var manualAdd = state.manualAddVisible ? renderManualAddForm() : '';

  box.innerHTML = header + listHtml + manualAdd;

  // Bind product card actions
  box.querySelectorAll(".pcard").forEach(function (card) {
   var id = card.getAttribute("data-id");
   function on(sel, fn) {
    var b = card.querySelector(sel);
    if (b) b.addEventListener("click", function (ev) { ev.stopPropagation(); fn(); });
   }
   on("[data-edit]", async function () {
    openEdit(host, id);
   });
   on("[data-archive]", async function () {
    if (await A().confirmDlg("Archive product", "Move this product to the archive? You can restore it later.", "Archive")) {
     try {
      await window.Api.post("/api/products/" + id + "/archive", {});
      A().toast("Archived.", "success");
      state.productsLoaded = false;
      renderProducts(host);
      renderAlerts(host);
      A().refreshBell();
     } catch (e) {
      A().toast(A().errMsg(e), "error");
     }
    }
   });
   on("[data-del]", async function () {
    if (await A().confirmDlg("Delete product", "Permanently delete this product and its scan history? This cannot be undone.", "Delete")) {
     try {
      await window.Api.del("/api/products/" + id);
      A().toast("Deleted.", "success");
      state.productsLoaded = false;
      renderProducts(host);
      renderAlerts(host);
      A().refreshBell();
     } catch (e) {
      A().toast(A().errMsg(e), "error");
     }
    }
   });
  });

  // Manual add toggle
  var toggleBtn = box.querySelector("[data-toggle-manual-add]");
  if (toggleBtn) {
   toggleBtn.addEventListener("click", function () {
    state.manualAddVisible = !state.manualAddVisible;
    renderProducts(host);
   });
  }

  // Manual add form submission
  var maForm = box.querySelector("[data-manual-add-form]");
  if (maForm) bindManualAdd(host, maForm);
 }

 function bindManualAdd(host, form) {
  var errEl = form.querySelector("[data-ma-err]");
  var submitBtn = form.querySelector("[data-ma-submit]");
  var cancelBtn = form.querySelector("[data-ma-cancel]");

  if (cancelBtn) {
   cancelBtn.addEventListener("click", function () {
    state.manualAddVisible = false;
    renderProducts(host);
   });
  }

  form.addEventListener("submit", async function (ev) {
   ev.preventDefault();
   if (errEl) errEl.hidden = true;
   var name = form.querySelector("#ma-name").value.trim();
   var category = form.querySelector("#ma-cat").value;
   var brand = form.querySelector("#ma-brand").value.trim();
   var batch = form.querySelector("#ma-batch").value.trim();
   var mfg = form.querySelector("#ma-mfg").value || null;
   var exp = form.querySelector("#ma-exp").value || null;
   var notes = form.querySelector("#ma-notes").value.trim();
   var rem = form.querySelector("#ma-rem").checked;

   if (!name) {
    if (errEl) { errEl.textContent = "Product name is required."; errEl.hidden = false; }
    return;
   }
   if (mfg && exp && mfg > exp) {
    if (errEl) { errEl.textContent = "Manufacturing date cannot be after the expiry date."; errEl.hidden = false; }
    return;
   }

   if (submitBtn) { submitBtn.disabled = true; submitBtn.textContent = "Saving…"; }
   try {
    await window.Api.post("/api/products", {
     name: name,
     category: category,
     brand: brand,
     batch_number: batch,
     expiry_date: exp,
     mfg_date: mfg,
     notes: notes,
     reminder_enabled: rem,
     trust_score: 0,
     date_source: "user",
     date_role: "user" });
    A().toast("Product saved successfully!", "success");
    state.productsLoaded = false;
    state.manualAddVisible = false;
    A().refreshBell();
    await renderProducts(host);
    renderAlerts(host);
   } catch (err) {
    if (errEl) { errEl.textContent = A().errMsg(err); errEl.hidden = false; }
   } finally {
    if (submitBtn) { submitBtn.disabled = false; submitBtn.textContent = "Save product"; }
   }
  });
 }

 function renderManualAddForm() {
  return '<div class="card stack" style="margin-top: 1rem;">' +
   '<h3>➕ Add Product Manually</h3>' +
   '<form class="card stack" data-manual-add-form>' +
    '<label for="ma-name">Name *</label>' +
    '<input id="ma-name" type="text" required maxlength="200" placeholder="e.g. Organic Almond Milk">' +

    '<div class="grid cols-2">' +
     '<div>' +
      '<label for="ma-cat">Category</label>' +
      '<select id="ma-cat">' +
       CATS.map(function (c) { return '<option value="' + c + '"' + (c === "Other" ? ' selected' : '') + '>' + c + '</option>'; }).join("") +
      '</select>' +
     '</div>' +
     '<div>' +
      '<label for="ma-brand">Brand</label>' +
      '<input id="ma-brand" type="text" maxlength="120" placeholder="Optional">' +
     '</div>' +
    '</div>' +

    '<label for="ma-batch">Batch / Lot</label>' +
    '<input id="ma-batch" type="text" maxlength="80" placeholder="Optional">' +

    '<div class="grid cols-2">' +
     '<div>' +
      '<label for="ma-mfg">Manufacturing date</label>' +
      '<input id="ma-mfg" type="date">' +
     '</div>' +
     '<div>' +
      '<label for="ma-exp">Expiry date</label>' +
      '<input id="ma-exp" type="date">' +
     '</div>' +
    '</div>' +

    '<label for="ma-notes">Notes</label>' +
    '<textarea id="ma-notes" rows="2" placeholder="Storage instructions, batch numbers, or verification notes"></textarea>' +

    '<label class="check">' +
     '<input id="ma-rem" type="checkbox" checked> Expiry reminders' +
    '</label>' +

    '<p data-ma-err class="form-error" role="alert" hidden></p>' +

    '<div class="row" style="margin-top: .6rem;">' +
     '<button class="btn primary" type="submit" data-ma-submit>Save product</button>' +
     '<button class="btn" type="button" data-ma-cancel>Cancel</button>' +
    '</div>' +
   '</form>' +
  '</div>';
 }

 async function openEdit(host, id) {
  var box = host.querySelector("[data-products-list]");
  var p;
  try {
   p = await window.Api.get("/api/products/" + id);
  } catch (e) {
   A().toast(A().errMsg(e), "error");
   return;
  }
  var CATS_LOCAL = categoryOptions(p.category);
  box.innerHTML = '<div class="card stack" data-edit-form>' +
   '<h3>Edit product</h3>' +
   '<form class="card stack" data-eform>' +
   '<label for="e-name">Name</label><input id="e-name" type="text" value="' + esc(p.name) + '" required maxlength="200">' +
   '<label for="e-cat">Category</label><select id="e-cat">' +
    CATS_LOCAL.map(function (c) { return '<option value="' + c + '"' + (c === p.category ? ' selected' : '') + '>' + c + '</option>'; }).join("") +
   '</select>' +
   '<label for="e-brand">Brand</label><input id="e-brand" type="text" value="' + esc(p.brand || "") + '" maxlength="120">' +
   '<label for="e-batch">Batch / Lot</label><input id="e-batch" type="text" value="' + esc(p.batch_number || "") + '" maxlength="80">' +
   '<label for="e-mfg">Manufacturing date</label><input id="e-mfg" type="date" value="' + esc(p.mfg_date || "") + '">' +
   '<label for="e-exp">Expiry date</label><input id="e-exp" type="date" value="' + esc(p.expiry_date || "") + '">' +
   '<label for="e-notes">Notes</label><textarea id="e-notes" rows="3">' + esc(p.notes || "") + '</textarea>' +
   '<label class="check"><input id="e-rem" type="checkbox"' + (p.reminder_enabled ? ' checked' : '') + '> Expiry reminders</label>' +
   '<p data-eerr class="form-error" role="alert" hidden></p>' +
   '<div class="row"><button class="btn primary" type="submit">Save changes</button>' +
   '<button class="btn" type="button" data-ecancel>Cancel</button></div>' +
   '</form>' +
   '</div>';

  var eform = box.querySelector("[data-eform]");
  var eerr = box.querySelector("[data-eerr]");
  var ecancel = box.querySelector("[data-ecancel]");

  ecancel.addEventListener("click", function () {
   renderProducts(host);
  });

  eform.addEventListener("submit", async function (ev) {
   ev.preventDefault();
   eerr.hidden = true;
   var newExp = box.querySelector("#e-exp").value || null;
   var newMfg = box.querySelector("#e-mfg").value || null;
   var body = {
    name: box.querySelector("#e-name").value.trim(),
    category: box.querySelector("#e-cat").value,
    brand: box.querySelector("#e-brand").value.trim(),
    batch_number: box.querySelector("#e-batch").value.trim(),
    mfg_date: newMfg,
    expiry_date: newExp,
    notes: box.querySelector("#e-notes").value.trim(),
    reminder_enabled: box.querySelector("#e-rem").checked
   };
   if (!body.name) { eerr.textContent = "Name is required."; eerr.hidden = false; return; }
   if (newMfg && newExp && newMfg > newExp) { eerr.textContent = "Manufacturing date cannot be after the expiry date."; eerr.hidden = false; return; }
   try {
    await window.Api.patch("/api/products/" + id, body);
    A().toast("Product updated.", "success");
    state.productsLoaded = false;
    await renderProducts(host);
    renderAlerts(host);
   } catch (e) {
    eerr.textContent = A().errMsg(e);
    eerr.hidden = false;
   }
  });
 }

 async function render(page) {
  page.innerHTML =
   '<div class="dash-head">' +
    '<div><span class="eyebrow">Capture &amp; verify</span><h2>Scan a product</h2>' +
    '<p class="muted">Upload or capture 1-3 label photos. OCR merges the evidence into one record and computes an explainable Trust Score.</p></div>' +
   '</div>' +

   '<div class="grid cols-2">' +
    '<div class="card">' +
     '<h3>Photo upload</h3>' +
     '<div class="dropzone" data-dropzone>' +
      '<div class="dropzone-icon" aria-hidden="true">' +
       '<svg viewBox="0 0 24 24" width="30" height="30" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M14.5 4h-5L7 7H4a2 2 0 0 0-2 2v9a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2V9a2 2 0 0 0-2-2h-3l-2.5-3Z"/><circle cx="12" cy="13" r="3.5"/></svg>' +
      '</div>' +
      '<strong>Drag &amp; drop product photos here</strong>' +
      '<p class="muted small">Supports JPEG, PNG, or WebP up to 8 MB each. Upload multiple photos of the same product (e.g. name on one, expiry on another) — they will be merged into a single product record.</p>' +
      '<div class="row center" style="margin-top: .6rem;">' +
       '<label class="btn primary small" style="cursor: pointer;">' +
        'Browse Photos' +
        '<input type="file" accept="image/jpeg,image/png,image/webp" multiple style="display: none;" data-fileinput>' +
       '</label>' +
       '<button class="btn small danger" type="button" data-clear hidden>Clear All</button>' +
      '</div>' +
     '</div>' +
     '<div class="row between" style="margin-top: .6rem;">' +
      '<span class="muted small" data-count>0 / ' + MAX_FILES + ' photos selected</span>' +
     '</div>' +
     '<div class="preview-row" data-previews></div>' +
     '<div style="margin-top: 1rem;">' +
      '<button class="btn primary block" type="button" data-analyze disabled>Run verification scan</button>' +
     '</div>' +
    '</div>' +

    '<div class="card" data-camera></div>' +
   '</div>' +

   '<div data-result style="margin-top: 1.2rem;"></div>' +

   '<div data-alerts style="margin-top: 1.5rem;"></div>' +

   '<div data-products-list style="margin-top: 1.5rem;"></div>';

  cameraPanel(page);

  var dropzone = page.querySelector("[data-dropzone]");
  var fileInput = page.querySelector("[data-fileinput]");
  var analyzeBtn = page.querySelector("[data-analyze]");
  var clearBtn = page.querySelector("[data-clear]");

  fileInput.addEventListener("change", function (e) {
   if (e.target.files && e.target.files.length) {
    var errs = addFiles(e.target.files, page);
    if (errs.length) A().toast(errs.join(" "), "error");
    fileInput.value = "";
   }
  });

  clearBtn.addEventListener("click", function () {
   resetState();
   renderPreviews(page);
   paintResult(page);
   renderProducts(page);
   renderAlerts(page);
   A().toast("All photos cleared.", "info");
  });

  dropzone.addEventListener("dragover", function (e) {
   e.preventDefault();
   dropzone.classList.add("dragover");
  });
  dropzone.addEventListener("dragleave", function (e) {
   e.preventDefault();
   dropzone.classList.remove("dragover");
  });
  dropzone.addEventListener("drop", function (e) {
   e.preventDefault();
   dropzone.classList.remove("dragover");
   if (e.dataTransfer && e.dataTransfer.files) {
    var errs = addFiles(e.dataTransfer.files, page);
    if (errs.length) A().toast(errs.join(" "), "error");
   }
  });

  analyzeBtn.addEventListener("click", async function () {
   if (state.files.length === 0 || state.busy) return;
   state.busy = true;
   renderPreviews(page);

   var fd = new FormData();
   state.files.forEach(function (f) {
    fd.append("files", f, f.name);
   });

   var resBox = page.querySelector("[data-result]");
   resBox.innerHTML = scanProgressHtml(0, "upload");

   try {
    var job = await window.Api.uploadWithProgress("/api/scans/jobs", fd, function (pct) {
     resBox.innerHTML = scanProgressHtml(pct, pct >= 100 ? "analysis" : "upload");
    });
    if (job.image_ids) state.imageIds = job.image_ids;
    if (job.image_urls) state.imageUrls = job.image_urls;
    resBox.innerHTML = jobProgressHtml(0, "Queued");
    var res = await waitForScanJob(job.job_id, resBox);
    state.analysis = res;
    state.scanId = res.scan_id || 0;
    state.imageIds = res.image_ids || [];
    state.imageUrls = res.image_urls || [];
    state.autoSaved = false;
    paintResult(page);
    await autoSaveProduct(page, res);
    renderProducts(page);
    renderAlerts(page);
    A().toast("Scan complete: " + (res.status || "Evaluated") + " (" + res.trust_score + "/100).", "success");
   } catch (err) {
    resBox.innerHTML =
     '<div class="card">' +
      '<h3>Scan Failed</h3>' +
      A().errorBox(A().errMsg(err), false) +
      '<p class="muted small">Please verify that your photos clearly show the product label and printed date stamp.</p>' +
     '</div>';
    A().toast(A().errMsg(err), "error");
   } finally {
    state.busy = false;
    renderPreviews(page);
   }
  });

  renderPreviews(page);
  paintResult(page);
  renderAlerts(page);
  renderProducts(page);
 }

 window.Pages = window.Pages || {};
 window.Pages.scan = render;
})();
