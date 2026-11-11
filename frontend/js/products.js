/* products.js — Dedicated Saved Products page view & unified product rendering.
   Supports live search, category & status filtering, sorting, manual addition,
   editing, archiving, deleting, and high-resolution thumbnail previews. */
(function () {
 "use strict";

 var CATS = ["Medicine", "Food", "Cosmetics", "Other"];
 var STATUSES = [
  { val: "", label: "All Statuses" },
  { val: "SAFE", label: "Safe / Valid" },
  { val: "EXPIRING_SOON", label: "Expiring Soon" },
  { val: "EXPIRED", label: "Expired" },
  { val: "VERIFICATION_REQUIRED", label: "Needs Verification" }
 ];

 var state = {
  products: [],
  total: 0,
  loading: false,
  error: null,
  loaded: false,
  search: "",
  category: "",
  status: "",
  sort: "expiry_asc",
  manualAddOpen: false,
  editingId: null
 };

 function A() { return window.App; }
 function esc(s) { return A().esc(s); }

 function daysLabel(exp, days) {
  var d = (days == null) ? A().daysLeft(exp) : days;
  if (d == null) return "";
  if (d < 0) return "Expired " + Math.abs(d) + "d ago";
  if (d === 0) return "Expires today";
  return d + "d left";
 }

 function productCardHTML(p) {
  var days = p.days_remaining != null ? p.days_remaining : A().daysLeft(p.expiry_date);
  var dl = p.expiry_date ? (days == null ? "" : days < 0 ? " (Expired " + Math.abs(days) + "d ago)" : " (" + days + "d left)") : "";
  var imgHtml = "";
  if (p.images && p.images.length) {
   var firstImage = p.images[0];
   var imageSrc = firstImage.url || firstImage.id;
   imgHtml = '<div class="pcard-img-wrap" style="cursor: pointer;" data-zoom-img="' + esc(window.Api.imageUrl(imageSrc)) + '">' +
    '<img src="' + esc(window.Api.imageUrl(imageSrc)) + '" alt="' + esc(p.name) + '" class="pcard-img" loading="lazy" onerror="this.style.display=\'none\';">' +
   '</div>';
  } else {
   var icon = p.category === "Medicine" ? "Rx" : ((p.category === "Cosmetic" || p.category === "Cosmetics") ? "C" : (p.category === "Food" ? "F" : "O"));
   imgHtml = '<div class="pcard-img-wrap"><span class="pcard-img-placeholder">' + icon + '</span></div>';
  }

  var freshnessLabel = p.status === "EXPIRED" ? "Expired" :
   (p.status === "EXPIRING_SOON" ? (days === 0 ? "Expires today" : "Expiring soon") :
   (p.status === "SAFE" ? "Safe period" : "Needs check"));
  var badgeHtml = (p.status === "EXPIRING_SOON" && days === 0)
   ? '<span class="badge-status soon">EXPIRES TODAY</span>' : A().badge(p.status);

  return '<article class="pcard" data-id="' + p.id + '">' +
   imgHtml +
   '<div class="row between" style="align-items: flex-start; gap: .5rem;">' +
    '<strong class="pcard-title">' + esc(p.name) + '</strong>' +
    badgeHtml +
   '</div>' +
   '<p class="muted small" style="margin: .2rem 0 .5rem;">' + esc(p.category) + (p.brand ? " · " + esc(p.brand) : "") + '</p>' +
   '<div class="pcard-meta">' +
    '<span class="small">Expiry: <strong>' + A().fmtDate(p.expiry_date) + '</strong>' + esc(dl) + '</span><br>' +
    '<span class="tiny muted">MFG: ' + A().fmtDate(p.mfg_date) + ' · Condition: <strong>' + freshnessLabel + '</strong> · Trust: ' + A().scoreChip(p.trust_score) + '</span>' +
    (p.batch_number ? '<br><span class="tiny muted">Batch / Lot: ' + esc(p.batch_number) + '</span>' : '') +
   '</div>' +
   '<div class="row" style="margin-top: auto; padding-top: .6rem; gap: .4rem;">' +
    '<button class="btn small" data-edit type="button">Edit</button>' +
    '<button class="btn small" data-archive type="button">Archive</button>' +
    '<button class="btn small danger" data-del type="button">Delete</button>' +
   '</div>' +
  '</article>';
 }

 async function fetchProductsList(force) {
  if (state.loading) return;
  state.loading = true;
  state.error = null;
  try {
   var params = new URLSearchParams();
   params.set("page_size", "100");
   params.set("include_expired", "true");
   params.set("include_archived", "false");
   if (state.search.trim()) params.set("q", state.search.trim());
   if (state.category) params.set("category", state.category);
   if (state.status) params.set("status", state.status);
   if (state.sort) params.set("sort", state.sort);

   var r = await window.Api.get("/api/products?" + params.toString());
   state.products = r.items || [];
   state.total = r.total != null ? r.total : state.products.length;
   state.loaded = true;
  } catch (err) {
   state.error = err;
   state.products = [];
   state.total = 0;
  } finally {
   state.loading = false;
  }
 }

 function renderManualAddHtml() {
  var todayIST = "";
  try {
   todayIST = new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Kolkata", year: "numeric", month: "2-digit", day: "2-digit" }).format(new Date());
  } catch (_) {
   todayIST = new Date().toISOString().slice(0, 10);
  }

  return '<form class="card stack" data-manual-add-form style="margin-bottom: 1.25rem; border-left: 4px solid var(--primary);">' +
   '<div class="row between" style="align-items: center;">' +
    '<h4 style="margin: 0; font-size: 1.05rem;">+ Add Product Manually</h4>' +
    '<button type="button" class="btn small" data-ma-cancel>Cancel</button>' +
   '</div>' +
   '<p class="muted small" style="margin: .2rem 0 .6rem;">Record an item directly without scanning. You can add expiry alerts and batch details.</p>' +
   '<div class="grid cols-2">' +
    '<div>' +
     '<label for="ma-name" style="font-size: .85rem; font-weight: 600;">Product Name *</label>' +
     '<input id="ma-name" type="text" required maxlength="200" placeholder="e.g. Paracetamol 500mg">' +
    '</div>' +
    '<div>' +
     '<label for="ma-cat" style="font-size: .85rem; font-weight: 600;">Category *</label>' +
     '<select id="ma-cat">' +
      CATS.map(function (c) { return '<option value="' + c + '">' + c + '</option>'; }).join("") +
     '</select>' +
    '</div>' +
   '</div>' +
   '<div class="grid cols-2">' +
    '<div>' +
     '<label for="ma-brand" style="font-size: .85rem; font-weight: 600;">Brand / Manufacturer</label>' +
     '<input id="ma-brand" type="text" maxlength="120" placeholder="Optional">' +
    '</div>' +
    '<div>' +
     '<label for="ma-batch" style="font-size: .85rem; font-weight: 600;">Batch / Lot Number</label>' +
     '<input id="ma-batch" type="text" maxlength="80" placeholder="Optional">' +
    '</div>' +
   '</div>' +
   '<div class="grid cols-2">' +
    '<div>' +
     '<label for="ma-mfg" style="font-size: .85rem; font-weight: 600;">Manufacturing Date</label>' +
     '<input id="ma-mfg" type="date">' +
    '</div>' +
    '<div>' +
     '<label for="ma-exp" style="font-size: .85rem; font-weight: 600;">Expiry Date</label>' +
     '<input id="ma-exp" type="date">' +
    '</div>' +
   '</div>' +
   '<div>' +
    '<label for="ma-notes" style="font-size: .85rem; font-weight: 600;">Notes</label>' +
    '<textarea id="ma-notes" rows="2" placeholder="Storage instructions or usage notes"></textarea>' +
   '</div>' +
   '<label class="check" style="font-size: .88rem;">' +
    '<input id="ma-rem" type="checkbox" checked> Enable Automated Expiry Reminders' +
   '</label>' +
   '<p data-ma-err class="form-error" role="alert" hidden></p>' +
   '<div class="row" style="margin-top: .4rem; gap: .5rem;">' +
    '<button class="btn primary" type="submit" data-ma-submit>Save Product to Database</button>' +
    '<button class="btn" type="button" data-ma-cancel>Cancel</button>' +
   '</div>' +
  '</form>';
 }

 function renderEditModalHtml(p) {
  return '<div class="card stack" data-edit-form style="margin-bottom: 1.25rem; border-left: 4px solid var(--accent);">' +
   '<div class="row between" style="align-items: center;">' +
    '<h4 style="margin: 0; font-size: 1.05rem;">Edit Product: ' + esc(p.name) + '</h4>' +
    '<button type="button" class="btn small" data-edit-cancel>Close</button>' +
   '</div>' +
   '<div class="grid cols-2">' +
    '<div>' +
     '<label for="ed-name" style="font-size: .85rem; font-weight: 600;">Product Name *</label>' +
     '<input id="ed-name" type="text" required maxlength="200" value="' + esc(p.name) + '">' +
    '</div>' +
    '<div>' +
     '<label for="ed-cat" style="font-size: .85rem; font-weight: 600;">Category *</label>' +
     '<select id="ed-cat">' +
      CATS.map(function (c) { return '<option value="' + c + '"' + (c === p.category ? ' selected' : '') + '>' + c + '</option>'; }).join("") +
     '</select>' +
    '</div>' +
   '</div>' +
   '<div class="grid cols-2">' +
    '<div>' +
     '<label for="ed-brand" style="font-size: .85rem; font-weight: 600;">Brand</label>' +
     '<input id="ed-brand" type="text" maxlength="120" value="' + esc(p.brand || "") + '">' +
    '</div>' +
    '<div>' +
     '<label for="ed-batch" style="font-size: .85rem; font-weight: 600;">Batch Number</label>' +
     '<input id="ed-batch" type="text" maxlength="80" value="' + esc(p.batch_number || "") + '">' +
    '</div>' +
   '</div>' +
   '<div class="grid cols-2">' +
    '<div>' +
     '<label for="ed-mfg" style="font-size: .85rem; font-weight: 600;">Manufacturing Date</label>' +
     '<input id="ed-mfg" type="date" value="' + esc(p.mfg_date || "") + '">' +
    '</div>' +
    '<div>' +
     '<label for="ed-exp" style="font-size: .85rem; font-weight: 600;">Expiry Date</label>' +
     '<input id="ed-exp" type="date" value="' + esc(p.expiry_date || "") + '">' +
    '</div>' +
   '</div>' +
   '<div>' +
    '<label for="ed-notes" style="font-size: .85rem; font-weight: 600;">Notes</label>' +
    '<textarea id="ed-notes" rows="2">' + esc(p.notes || "") + '</textarea>' +
   '</div>' +
   '<label class="check" style="font-size: .88rem;">' +
    '<input id="ed-rem" type="checkbox"' + (p.reminder_enabled ? ' checked' : '') + '> Enable Automated Expiry Reminders' +
   '</label>' +
   '<p data-ed-err class="form-error" role="alert" hidden></p>' +
   '<div class="row" style="margin-top: .4rem; gap: .5rem;">' +
    '<button class="btn primary" type="button" data-edit-submit>Update Record</button>' +
    '<button class="btn" type="button" data-edit-cancel>Cancel</button>' +
   '</div>' +
  '</div>';
 }

 async function render(page) {
  if (!state.loaded && !state.loading) {
   await fetchProductsList();
  }

  var isFiltered = !!(state.search.trim() || state.category || state.status);

  var manualAddHtml = state.manualAddOpen ? renderManualAddHtml() : "";

  var editHtml = "";
  if (state.editingId) {
   var editingProd = state.products.find(function (x) { return x.id === state.editingId; });
   if (editingProd) editHtml = renderEditModalHtml(editingProd);
  }

  var bodyContent = "";
  if (state.loading) {
   bodyContent = '<div class="loading-state" style="padding: 3rem 1rem;"><div class="spinner" aria-hidden="true"></div><p>Loading your saved products…</p></div>';
  } else if (state.error) {
   bodyContent = '<div class="card stack" style="margin-top: 1rem;">' +
    A().errorBox("Failed to load saved products: " + A().errMsg(state.error), false) +
    '<button class="btn primary" type="button" data-retry style="width: fit-content;">Retry Loading</button>' +
   '</div>';
  } else if (state.products.length === 0) {
   if (isFiltered) {
    bodyContent = '<div class="empty-state-box" style="margin-top: 1rem;">' +
     '<strong>No products match your filters</strong>' +
     '<p class="muted small">Try clearing your search keyword, category, or status filter.</p>' +
     '<button class="btn small" type="button" data-clear-filters style="margin-top: .75rem;">Clear All Filters</button>' +
    '</div>';
   } else {
    bodyContent = '<div class="empty-state-box" style="margin-top: 1rem;">' +
     '<div class="empty-state-icon" aria-hidden="true">' +
      '<svg viewBox="0 0 24 24" width="44" height="44" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round">' +
       '<path d="m7.5 4.27 9 5.15M21 8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16Z"/>' +
       '<path d="m3.3 7 8.7 5 8.7-5M12 22V12"/>' +
      '</svg>' +
     '</div>' +
     '<strong>No Products Yet</strong>' +
     '<p class="muted small" style="max-width: 440px; margin: .3rem auto 1rem;">You have not saved any products yet. Scan a product label using your device camera or upload an image to automatically analyze dates and compute Trust Scores.</p>' +
     '<div class="row" style="gap: .75rem; justify-content: center; flex-wrap: wrap;">' +
      '<a href="#/scan" class="btn primary">Scan Your First Product</a>' +
      '<button class="btn" type="button" data-toggle-manual-add>+ Add Product Manually</button>' +
     '</div>' +
    '</div>';
   }
  } else {
   bodyContent = '<div class="pgrid" style="margin-top: 1rem;">' + state.products.map(productCardHTML).join("") + '</div>';
  }

  page.innerHTML =
   '<div class="dash-head">' +
    '<div>' +
     '<span class="eyebrow">Inventory &amp; Verification</span>' +
     '<h2>Saved Products ' + (state.total != null ? '<span class="muted small" style="font-weight: 500;">(' + state.total + ')</span>' : '') + '</h2>' +
     '<p class="muted">Browse, search, review, and manage your verified product records and expiry timelines.</p>' +
    '</div>' +
    '<div class="row" style="gap: .5rem; flex-wrap: wrap;">' +
     '<a href="#/scan" class="btn primary" style="text-decoration: none;">+ Scan Product</a>' +
     '<button class="btn" type="button" data-toggle-manual-add>' + (state.manualAddOpen ? "Hide Form" : "+ Add Manually") + '</button>' +
     '<button class="btn" type="button" data-refresh title="Refresh list" style="padding: .5rem .75rem;">' +
      '<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21.5 2v6h-6M21.34 15.57a10 10 0 1 1-.57-8.38l5.67-5.67"/></svg>' +
     '</button>' +
    '</div>' +
   '</div>' +

   manualAddHtml +
   editHtml +

   '<div class="card" style="margin-bottom: 1rem; padding: 1rem;">' +
    '<div class="grid" style="grid-template-columns: 2fr 1fr 1fr 1fr; gap: .75rem; align-items: end;">' +
     '<div>' +
      '<label for="prod-search" style="font-size: .8rem; font-weight: 600; display: block; margin-bottom: .25rem;">Search Products</label>' +
      '<input id="prod-search" type="search" placeholder="Search by name, brand, or notes…" value="' + esc(state.search) + '" style="width: 100%;">' +
     '</div>' +
     '<div>' +
      '<label for="prod-cat" style="font-size: .8rem; font-weight: 600; display: block; margin-bottom: .25rem;">Category</label>' +
      '<select id="prod-cat" style="width: 100%;">' +
       '<option value="">All Categories</option>' +
       CATS.map(function (c) { return '<option value="' + c + '"' + (c === state.category ? ' selected' : '') + '>' + c + '</option>'; }).join("") +
      '</select>' +
     '</div>' +
     '<div>' +
      '<label for="prod-status" style="font-size: .8rem; font-weight: 600; display: block; margin-bottom: .25rem;">Status</label>' +
      '<select id="prod-status" style="width: 100%;">' +
       STATUSES.map(function (s) { return '<option value="' + s.val + '"' + (s.val === state.status ? ' selected' : '') + '>' + s.label + '</option>'; }).join("") +
      '</select>' +
     '</div>' +
     '<div>' +
      '<label for="prod-sort" style="font-size: .8rem; font-weight: 600; display: block; margin-bottom: .25rem;">Sort By</label>' +
      '<select id="prod-sort" style="width: 100%;">' +
       '<option value="expiry_asc"' + (state.sort === "expiry_asc" ? ' selected' : '') + '>Expiry: Soonest</option>' +
       '<option value="expiry_desc"' + (state.sort === "expiry_desc" ? ' selected' : '') + '>Expiry: Latest</option>' +
       '<option value="name_asc"' + (state.sort === "name_asc" ? ' selected' : '') + '>Name: A-Z</option>' +
       '<option value="recent"' + (state.sort === "recent" ? ' selected' : '') + '>Recently Added</option>' +
      '</select>' +
     '</div>' +
    '</div>' +
   '</div>' +

   bodyContent;

  // Bind controls
  var searchInput = page.querySelector("#prod-search");
  var catSelect = page.querySelector("#prod-cat");
  var statusSelect = page.querySelector("#prod-status");
  var sortSelect = page.querySelector("#prod-sort");

  if (searchInput) {
   var searchDebounce = null;
   searchInput.addEventListener("input", function (e) {
    clearTimeout(searchDebounce);
    searchDebounce = setTimeout(async function () {
     state.search = e.target.value;
     await fetchProductsList();
     render(page);
    }, 320);
   });
  }

  if (catSelect) {
   catSelect.addEventListener("change", async function (e) {
    state.category = e.target.value;
    await fetchProductsList();
    render(page);
   });
  }

  if (statusSelect) {
   statusSelect.addEventListener("change", async function (e) {
    state.status = e.target.value;
    await fetchProductsList();
    render(page);
   });
  }

  if (sortSelect) {
   sortSelect.addEventListener("change", async function (e) {
    state.sort = e.target.value;
    await fetchProductsList();
    render(page);
   });
  }

  var toggleBtns = page.querySelectorAll("[data-toggle-manual-add]");
  toggleBtns.forEach(function (btn) {
   btn.addEventListener("click", function () {
    state.manualAddOpen = !state.manualAddOpen;
    render(page);
   });
  });

  var refreshBtn = page.querySelector("[data-refresh]");
  if (refreshBtn) {
   refreshBtn.addEventListener("click", async function () {
    await fetchProductsList();
    render(page);
    A().toast("Products refreshed.", "info");
   });
  }

  var retryBtn = page.querySelector("[data-retry]");
  if (retryBtn) {
   retryBtn.addEventListener("click", async function () {
    await fetchProductsList();
    render(page);
   });
  }

  var clearFiltersBtn = page.querySelector("[data-clear-filters]");
  if (clearFiltersBtn) {
   clearFiltersBtn.addEventListener("click", async function () {
    state.search = "";
    state.category = "";
    state.status = "";
    await fetchProductsList();
    render(page);
   });
  }

  // Bind Manual Add Form
  var maForm = page.querySelector("[data-manual-add-form]");
  if (maForm) {
   var maCancelBtns = maForm.querySelectorAll("[data-ma-cancel]");
   maCancelBtns.forEach(function (b) {
    b.addEventListener("click", function () {
     state.manualAddOpen = false;
     render(page);
    });
   });

   maForm.addEventListener("submit", async function (ev) {
    ev.preventDefault();
    var errEl = maForm.querySelector("[data-ma-err]");
    if (errEl) errEl.hidden = true;
    var name = maForm.querySelector("#ma-name").value.trim();
    var category = maForm.querySelector("#ma-cat").value;
    var brand = maForm.querySelector("#ma-brand").value.trim();
    var batch = maForm.querySelector("#ma-batch").value.trim();
    var mfg = maForm.querySelector("#ma-mfg").value || null;
    var exp = maForm.querySelector("#ma-exp").value || null;
    var notes = maForm.querySelector("#ma-notes").value.trim();
    var rem = maForm.querySelector("#ma-rem").checked;

    if (!name) {
     if (errEl) { errEl.textContent = "Product name is required."; errEl.hidden = false; }
     return;
    }
    if (mfg && exp && mfg > exp) {
     if (errEl) { errEl.textContent = "Manufacturing date cannot be after the expiry date."; errEl.hidden = false; }
     return;
    }

    var submitBtn = maForm.querySelector("[data-ma-submit]");
    if (submitBtn) { submitBtn.disabled = true; submitBtn.textContent = "Saving…"; }

    try {
     await window.Api.post("/api/products", {
      name: name,
      category: category,
      brand: brand,
      batch_number: batch,
      mfg_date: mfg,
      expiry_date: exp,
      notes: notes,
      reminder_enabled: rem,
      date_source: "user",
      date_role: "user"
     });
     state.manualAddOpen = false;
     A().toast("Product saved successfully!", "success");
     A().refreshBell();
     await fetchProductsList();
     render(page);
    } catch (err) {
     if (errEl) { errEl.textContent = A().errMsg(err); errEl.hidden = false; }
    } finally {
     if (submitBtn) { submitBtn.disabled = false; submitBtn.textContent = "Save Product to Database"; }
    }
   });
  }

  // Bind Edit Form
  var edForm = page.querySelector("[data-edit-form]");
  if (edForm) {
   var edCancelBtns = edForm.querySelectorAll("[data-edit-cancel]");
   edCancelBtns.forEach(function (b) {
    b.addEventListener("click", function () {
     state.editingId = null;
     render(page);
    });
   });

   var edSubmitBtn = edForm.querySelector("[data-edit-submit]");
   if (edSubmitBtn) {
    edSubmitBtn.addEventListener("click", async function () {
     var errEl = edForm.querySelector("[data-ed-err]");
     if (errEl) errEl.hidden = true;
     var name = edForm.querySelector("#ed-name").value.trim();
     var category = edForm.querySelector("#ed-cat").value;
     var brand = edForm.querySelector("#ed-brand").value.trim();
     var batch = edForm.querySelector("#ed-batch").value.trim();
     var mfg = edForm.querySelector("#ed-mfg").value || null;
     var exp = edForm.querySelector("#ed-exp").value || null;
     var notes = edForm.querySelector("#ed-notes").value.trim();
     var rem = edForm.querySelector("#ed-rem").checked;

     if (!name) {
      if (errEl) { errEl.textContent = "Product name is required."; errEl.hidden = false; }
      return;
     }
     if (mfg && exp && mfg > exp) {
      if (errEl) { errEl.textContent = "Manufacturing date cannot be after the expiry date."; errEl.hidden = false; }
      return;
     }

     edSubmitBtn.disabled = true;
     edSubmitBtn.textContent = "Updating…";
     try {
      await window.Api.patch("/api/products/" + state.editingId, {
       name: name,
       category: category,
       brand: brand,
       batch_number: batch,
       mfg_date: mfg,
       expiry_date: exp,
       notes: notes,
       reminder_enabled: rem
      });
      state.editingId = null;
      A().toast("Product updated successfully!", "success");
      A().refreshBell();
      await fetchProductsList();
      render(page);
     } catch (err) {
      if (errEl) { errEl.textContent = A().errMsg(err); errEl.hidden = false; }
     } finally {
      edSubmitBtn.disabled = false;
      edSubmitBtn.textContent = "Update Record";
     }
    });
   }
  }

  // Bind Card Actions
  page.querySelectorAll(".pcard").forEach(function (card) {
   var id = parseInt(card.getAttribute("data-id"), 10);
   function on(sel, fn) {
    var b = card.querySelector(sel);
    if (b) b.addEventListener("click", function (ev) { ev.stopPropagation(); fn(); });
   }

   on("[data-edit]", function () {
    state.editingId = id;
    render(page);
    var formEl = page.querySelector("[data-edit-form]");
    if (formEl) formEl.scrollIntoView({ behavior: "smooth" });
   });

   on("[data-archive]", async function () {
    if (await A().confirmDlg("Archive Product", "Move this product to the archive? You can view or restore it later.", "Archive")) {
     try {
      await window.Api.post("/api/products/" + id + "/archive", {});
      A().toast("Product archived.", "success");
      A().refreshBell();
      await fetchProductsList();
      render(page);
     } catch (err) {
      A().toast(A().errMsg(err), "error");
     }
    }
   });

   on("[data-del]", async function () {
    if (await A().confirmDlg("Delete Product", "Permanently delete this product and its scan records? This cannot be undone.", "Delete Permanently")) {
     try {
      await window.Api.del("/api/products/" + id);
      A().toast("Product deleted.", "success");
      A().refreshBell();
      await fetchProductsList();
      render(page);
     } catch (err) {
      A().toast(A().errMsg(err), "error");
     }
    }
   });

   on("[data-zoom-img]", function () {
    var wrap = card.querySelector("[data-zoom-img]");
    var src = wrap ? wrap.getAttribute("data-zoom-img") : "";
    if (src) {
     window.open(src, "_blank");
    }
   });
  });
 }

 // Export unified global module
 window.ProductsView = {
  render: render,
  productCardHTML: productCardHTML,
  refresh: async function () {
   state.loaded = false;
   await fetchProductsList();
  },
  getProducts: function () {
   return state.products;
  }
 };

 window.Pages = window.Pages || {};
 window.Pages.products = render;
})();

