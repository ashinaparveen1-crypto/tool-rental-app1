/* RentGuard Frontend — works identically on Python REST API & Java Android Local SQLite Bridge */
(function () {
  "use strict";

  const TOKEN_KEY = "rentguard_session_token";
  const isAndroidBridge = () => typeof window.AndroidBridge !== "undefined" && typeof window.AndroidBridge.request === "function";
  const isOfflineLocalMode = () => isAndroidBridge() && window.AndroidBridge.isOfflineMode && window.AndroidBridge.isOfflineMode();

  const state = {
    token: localStorage.getItem(TOKEN_KEY) || "",
    user: null,
    activeTab: "catalogue",
    activeCategory: "All",
    items: [],
    ownerBookings: [],
    ownerCustomers: [],
    startDate: "",
    endDate: "",
    sse: null,
    unreadCount: 0,
    lastToastId: 0,
    pendingCheck: null,
  };

  // ---------- Utilities ----------
  const $ = (id) => document.getElementById(id);

  function escapeHtml(val) {
    return String(val ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function csvCell(val) {
    let s = String(val ?? "");
    if (s && ["=", "+", "-", "@"].includes(s[0])) s = "'" + s;
    return `"${s.replace(/"/g, '""')}"`;
  }

  function downloadCsv(filename, headers, rows) {
    const lines = [headers.map(csvCell).join(",")];
    for (const row of rows) lines.push(row.map(csvCell).join(","));
    const blob = new Blob([lines.join("\r\n")], { type: "text/csv;charset=utf-8;" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
  }

  function fmtMoney(n) {
    const num = Number(n || 0);
    return "₹" + num.toLocaleString("en-IN", { maximumFractionDigits: 2 });
  }

  function todayIso(offsetDays = 0) {
    const d = new Date();
    d.setDate(d.getDate() + offsetDays);
    const yyyy = d.getFullYear();
    const mm = String(d.getMonth() + 1).padStart(2, "0");
    const dd = String(d.getDate()).padStart(2, "0");
    return `${yyyy}-${mm}-${dd}`;
  }

  function genIdempotencyKey() {
    return "bk-" + Date.now() + "-" + Math.random().toString(36).slice(2, 10);
  }

  function toast(message, kind = "ok", title = "") {
    const stack = $("toastStack");
    const el = document.createElement("div");
    el.className = "toast" + (kind === "error" ? " error" : kind === "alert" ? " alert" : "");
    el.innerHTML = title ? `<strong>${escapeHtml(title)}</strong><br/>${escapeHtml(message)}` : escapeHtml(message);
    stack.appendChild(el);
    setTimeout(() => el.remove(), kind === "alert" ? 6500 : 4200);
  }

  function playAlertChime() {
    try {
      const ctx = new (window.AudioContext || window.webkitAudioContext)();
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type = "sine";
      osc.frequency.setValueAtTime(880, ctx.currentTime);
      osc.frequency.exponentialRampToValueAtTime(1174, ctx.currentTime + 0.14);
      gain.gain.setValueAtTime(0.08, ctx.currentTime);
      gain.gain.exponentialRampToValueAtTime(0.001, ctx.currentTime + 0.4);
      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.start();
      osc.stop(ctx.currentTime + 0.42);
    } catch (_) {}
  }

  function itemSvg(iconKey) {
    const icons = {
      tent: `<path d="M12 3L2 20h20L12 3z"/><path d="M12 3v17M8.5 20l3.5-7 3.5 7"/>`,
      speaker: `<rect x="5" y="2" width="14" height="20" rx="2"/><circle cx="12" cy="14" r="4"/><circle cx="12" cy="7" r="1.5"/>`,
      drill: `<path d="M14 9l-2 2-5-5 2-2 5 5z"/><path d="M7 6L3 10l4 4 4-4"/><path d="M14 9h6l1 2-1 2h-6"/><path d="M12 13v6a2 2 0 0 1-2 2H8"/>`,
      washer: `<path d="M4 18h16M7 18V7a2 2 0 0 1 2-2h6a2 2 0 0 1 2 2v11"/><circle cx="12" cy="12" r="3"/>`,
      power: `<polygon points="13 2 3 14 12 14 11 22 21 10 12 10 13 2"/>`,
      light: `<path d="M9 18h6M10 22h4M12 2a7 7 0 0 0-4 12.7c.6.4 1 1.1 1 1.8V17h6v-.5c0-.7.4-1.4 1-1.8A7 7 0 0 0 12 2z"/>`,
      chair: `<path d="M6 11V4h12v7M4 11h16v4H4zM6 15v5M18 15v5"/>`,
      tool: `<path d="M14.7 6.3a1 1 0 0 0 0 1.4l1.6 1.6a1 1 0 0 0 1.4 0l3.77-3.77a6 6 0 0 1-7.94 7.94l-6.91 6.91a2.12 2.12 0 0 1-3-3l6.91-6.91a6 6 0 0 1 7.94-7.94l-3.76 3.76z"/>`,
    };
    return `<svg viewBox="0 0 24 24" width="24" height="24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">${icons[iconKey] || icons.tool}</svg>`;
  }

  // ---------- Unified API Client (Python HTTP or Java SQLite Bridge) ----------
  async function api(method, path, body = null) {
    if (isOfflineLocalMode()) {
      const respStr = window.AndroidBridge.request(method, path, body ? JSON.stringify(body) : "", state.token);
      const parsed = JSON.parse(respStr || "{}");
      if (!parsed.ok) {
        const err = new Error(parsed.error || "Request failed");
        err.status = parsed.status || 400;
        err.data = parsed;
        throw err;
      }
      return parsed;
    }

    const baseUrl = isAndroidBridge() && window.AndroidBridge.getServerUrl ? window.AndroidBridge.getServerUrl() : "";
    const headers = { "Content-Type": "application/json" };
    if (state.token) headers["Authorization"] = "Bearer " + state.token;
    const res = await fetch(baseUrl + path, {
      method,
      headers,
      body: body !== null ? JSON.stringify(body) : undefined,
    });
    let data = {};
    try { data = await res.json(); } catch (_) {}
    if (!res.ok || data.ok === false) {
      const err = new Error(data.error || `HTTP ${res.status}`);
      err.status = res.status;
      err.data = data;
      throw err;
    }
    return data;
  }

  // ---------- Modal ----------
  function openModal(title, html, wide = false) {
    $("modalTitle").textContent = title;
    $("modalBody").innerHTML = html;
    document.querySelector(".modal-card").classList.toggle("wide", wide);
    $("modalBackdrop").classList.remove("hidden");
  }
  function closeModal() {
    $("modalBackdrop").classList.add("hidden");
    $("modalBody").innerHTML = "";
    document.querySelector(".modal-card").classList.remove("wide");
  }

  // ---------- Navigation & Role UI ----------
  function switchTab(tab) {
    state.activeTab = tab;
    document.querySelectorAll(".tab-panel").forEach((el) => el.classList.remove("active"));
    const target = $("tab-" + tab);
    if (target) target.classList.add("active");
    document.querySelectorAll(".nav-btn, .bnav-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.tab === tab);
    });
    if (tab === "bookings") loadMyBookings();
    if (tab === "owner" && state.user?.role === "owner") loadOwnerHub();
    if (tab === "share") updateShareTab();
  }

  function updateAuthUI() {
    const isOwner = state.user?.role === "owner";
    $("navOwnerDesktop").classList.toggle("hidden", !isOwner);
    $("navOwnerMobile").classList.toggle("hidden", !isOwner);
    $("notifBellBtn").classList.toggle("hidden", !isOwner);
    $("authBtn").textContent = state.user
      ? `@${state.user.username || state.user.name.split(" ")[0]} (${state.user.role})`
      : "Sign In";
    if (!isOwner && state.activeTab === "owner") switchTab("catalogue");
    if (isOwner) {
      startOwnerLiveAlerts();
      refreshUnreadCount();
    } else {
      stopOwnerLiveAlerts();
    }
  }

  function updateBadge(count) {
    state.unreadCount = count;
    const badge = $("notifBadge");
    const inline = $("ownerAlertCount");
    badge.textContent = count > 99 ? "99+" : String(count);
    inline.textContent = String(count);
    badge.classList.toggle("hidden", count <= 0);
    inline.classList.toggle("hidden", count <= 0);
  }

  // ---------- Live Owner Notifications ----------
  function stopOwnerLiveAlerts() {
    if (state.sse) { state.sse.close(); state.sse = null; }
    if (isAndroidBridge() && window.AndroidBridge.clearOwnerSession) window.AndroidBridge.clearOwnerSession();
  }

  function startOwnerLiveAlerts() {
    stopOwnerLiveAlerts();
    if (!state.user || state.user.role !== "owner") return;
    if (isAndroidBridge() && window.AndroidBridge.setOwnerSession) {
      window.AndroidBridge.setOwnerSession(state.token, state.user.name);
    }
    if (!isOfflineLocalMode() && typeof EventSource !== "undefined") {
      const baseUrl = isAndroidBridge() && window.AndroidBridge.getServerUrl ? window.AndroidBridge.getServerUrl() : "";
      const es = new EventSource(`${baseUrl}/api/notifications/stream?token=${encodeURIComponent(state.token)}`);
      es.addEventListener("notification", (ev) => {
        try {
          const notif = JSON.parse(ev.data);
          if (notif.id && notif.id === state.lastToastId) return;
          state.lastToastId = notif.id;
          playAlertChime();
          toast(notif.message, "alert", notif.title);
          if ("Notification" in window && Notification.permission === "granted") {
            new Notification(notif.title, { body: notif.message, icon: "icon.svg" });
          }
          refreshUnreadCount();
          if (state.activeTab === "owner") loadOwnerHub();
        } catch (_) {}
      });
      state.sse = es;
    }
  }

  async function refreshUnreadCount() {
    if (!state.user || state.user.role !== "owner") return;
    try {
      const res = await api("GET", "/api/notifications?unread=1");
      updateBadge(res.unreadCount || 0);
    } catch (_) {}
  }

  // ---------- Auth Modals ----------
  function openAuthModal(defaultMode = "login") {
    if (state.user) {
      openModal(
        "Account & Security",
        `
        <div class="stack-form">
          <div class="demo-creds">
            <strong>${escapeHtml(state.user.name)}</strong> (<code>@${escapeHtml(state.user.username || "user")}</code>)<br/>
            ${escapeHtml(state.user.email)} • ${escapeHtml(state.user.phone || "No phone")}<br/>
            Address: ${escapeHtml(state.user.address || "Not saved yet")}<br/>
            Role: <strong>${escapeHtml(state.user.role.toUpperCase())}</strong>
          </div>
          <button class="btn btn-outline" id="openChangePwBtn">Change Password</button>
          <button class="btn btn-danger" id="logoutBtn">Sign Out</button>
        </div>
        `
      );
      $("openChangePwBtn").onclick = openChangePasswordModal;
      $("logoutBtn").onclick = async () => {
        try { await api("POST", "/api/auth/logout"); } catch (_) {}
        state.token = "";
        state.user = null;
        localStorage.removeItem(TOKEN_KEY);
        updateAuthUI();
        closeModal();
        toast("Signed out securely.");
      };
      return;
    }

    const renderLogin = () => {
      openModal(
        "Sign In to RentGuard",
        `
        <form id="loginForm" class="stack-form">
          <div id="authErr" class="alert-box alert-error hidden"></div>
          <label class="field"><span>Username or Email</span><input type="text" id="loginEmail" required placeholder="e.g. ravi.kumar or owner@rentguard.local" /></label>
          <label class="field"><span>Password</span><input type="password" id="loginPassword" required placeholder="Enter password" /></label>
          <div class="demo-creds">
            ${isOfflineLocalMode()
              ? `<strong>Offline Local Mode:</strong> Sign in with your local owner or customer account, or create a new customer account below.`
              : `<strong>Sign In:</strong> Enter your username or email and password. New customers can create an account below.`}
          </div>
          <div class="form-actions">
            <button type="button" class="btn btn-outline" id="switchToRegBtn">Create Customer Account</button>
            <button type="submit" class="btn btn-primary">Sign In</button>
          </div>
        </form>
        `
      );
      $("switchToRegBtn").onclick = renderRegister;
      $("loginForm").onsubmit = async (e) => {
        e.preventDefault();
        try {
          const val = $("loginEmail").value.trim();
          const res = await api("POST", "/api/auth/login", { identifier: val, email: val, password: $("loginPassword").value });
          state.token = res.token;
          state.user = res.user;
          localStorage.setItem(TOKEN_KEY, res.token);
          updateAuthUI();
          closeModal();
          toast(`Welcome back, ${res.user.name} (@${res.user.username})!`);
          if (state.user.role === "owner") switchTab("owner");
        } catch (err) {
          $("authErr").textContent = err.message;
          $("authErr").classList.remove("hidden");
        }
      };
    };

    const renderRegister = () => {
      openModal(
        "Create Customer Account",
        `
        <form id="regForm" class="stack-form">
          <div id="regErr" class="alert-box alert-error hidden"></div>
          <div class="form-row-2">
            <label class="field"><span>Full Name</span><input type="text" id="regName" required minlength="2" placeholder="Your full name" /></label>
            <label class="field"><span>Username (unique)</span><input type="text" id="regUsername" required minlength="3" placeholder="e.g. suresh.b" /></label>
          </div>
          <div class="form-row-2">
            <label class="field"><span>Email</span><input type="email" id="regEmail" required placeholder="you@example.com" /></label>
            <label class="field"><span>Phone Number</span><input type="tel" id="regPhone" required minlength="7" placeholder="+91 98765 43210" /></label>
          </div>
          <label class="field"><span>Address (stored for future orders)</span><input type="text" id="regAddress" placeholder="House/Street, Area, City" /></label>
          <label class="field"><span>Password (min 8 chars)</span><input type="password" id="regPassword" required minlength="8" /></label>
          <div class="form-actions">
            <button type="button" class="btn btn-outline" id="switchToLoginBtn">Back to Sign In</button>
            <button type="submit" class="btn btn-primary">Register</button>
          </div>
        </form>
        `
      );
      $("switchToLoginBtn").onclick = renderLogin;
      $("regForm").onsubmit = async (e) => {
        e.preventDefault();
        try {
          const res = await api("POST", "/api/auth/register", {
            name: $("regName").value.trim(),
            username: $("regUsername").value.trim(),
            email: $("regEmail").value.trim(),
            phone: $("regPhone").value.trim(),
            address: $("regAddress").value.trim(),
            password: $("regPassword").value,
          });
          state.token = res.token;
          state.user = res.user;
          localStorage.setItem(TOKEN_KEY, res.token);
          updateAuthUI();
          closeModal();
          toast(`Account @${res.user.username} created securely!`);
        } catch (err) {
          $("regErr").textContent = err.message;
          $("regErr").classList.remove("hidden");
        }
      };
    };

    defaultMode === "register" ? renderRegister() : renderLogin();
  }

  function openChangePasswordModal() {
    openModal(
      "Change Password",
      `
      <form id="pwForm" class="stack-form">
        <div id="pwErr" class="alert-box alert-error hidden"></div>
        <label class="field"><span>Current Password</span><input type="password" id="curPw" required /></label>
        <label class="field"><span>New Password (min 8 chars)</span><input type="password" id="newPw" required minlength="8" /></label>
        <div class="form-actions"><button type="submit" class="btn btn-primary">Update Password</button></div>
      </form>
      `
    );
    $("pwForm").onsubmit = async (e) => {
      e.preventDefault();
      try {
        await api("POST", "/api/auth/change-password", {
          currentPassword: $("curPw").value,
          newPassword: $("newPw").value,
        });
        state.token = "";
        state.user = null;
        localStorage.removeItem(TOKEN_KEY);
        updateAuthUI();
        closeModal();
        toast("Password changed. Please sign in again.");
      } catch (err) {
        $("pwErr").textContent = err.message;
        $("pwErr").classList.remove("hidden");
      }
    };
  }

  // ---------- Catalogue & Availability Calendar ----------
  async function loadCatalogue() {
    const startDate = $("filterStartDate").value;
    const endDate = $("filterEndDate").value;
    const q = $("filterSearch").value.trim();
    state.startDate = startDate;
    state.endDate = endDate;

    const params = new URLSearchParams();
    if (startDate && endDate) { params.set("startDate", startDate); params.set("endDate", endDate); }
    if (state.activeCategory && state.activeCategory !== "All") params.set("category", state.activeCategory);
    if (q) params.set("q", q);

    try {
      const res = await api("GET", `/api/items?${params.toString()}`);
      state.items = res.items || [];
      if (startDate && endDate) {
        const freeCount = state.items.filter((i) => i.availableQty > 0).length;
        $("availSummaryLine").textContent = `Showing live availability for ${startDate} to ${endDate}: ${freeCount} of ${state.items.length} tools/items available.`;
      } else {
        $("availSummaryLine").textContent = `Showing ${state.items.length} tools/items. Select dates to check availability before booking.`;
      }
      renderItems();
    } catch (err) {
      $("itemsGrid").innerHTML = `<div class="empty-state">${escapeHtml(err.message)}</div>`;
    }
  }

  function renderItems() {
    const grid = $("itemsGrid");
    if (!state.items.length) {
      grid.innerHTML = `<div class="empty-state">No rental items match your filter.</div>`;
      return;
    }
    grid.innerHTML = state.items
      .map((item) => {
        const avail = item.availableQty;
        const total = item.totalStock;
        const statusPill =
          avail <= 0
            ? `<span class="pill pill-red">Fully Booked</span>`
            : avail < total
            ? `<span class="pill pill-amber">${avail} of ${total} Free</span>`
            : `<span class="pill pill-emerald">${avail} of ${total} Free</span>`;

        return `
        <article class="item-card">
          <div class="item-top">
            <div style="display:flex;gap:12px;align-items:flex-start;">
              <div class="item-icon">${itemSvg(item.iconKey)}</div>
              <div>
                <div class="item-cat">${escapeHtml(item.category)} • ${escapeHtml(item.sku)}</div>
                <h3 class="item-title">${escapeHtml(item.name)}</h3>
              </div>
            </div>
            ${statusPill}
          </div>
          <p class="item-desc">${escapeHtml(item.description)}</p>
          <div class="item-specs">${escapeHtml(item.specs || "Standard condition")}</div>
          <div class="item-price-row">
            <div><span class="price-big">${fmtMoney(item.dailyRate)}</span> <span class="price-unit">/ day</span></div>
            <div class="price-unit">Deposit: ${fmtMoney(item.depositAmount)}</div>
          </div>
          <div class="stock-line">
            <span>Booked on selected dates: <strong>${item.bookedQty || 0}</strong></span>
            <span>Condition: ${escapeHtml(item.conditionNote || "GOOD")}</span>
          </div>
          <div class="item-actions">
            <button class="btn btn-outline btn-sm" data-action="calendar" data-id="${item.id}">Calendar</button>
            <button class="btn btn-primary btn-sm" data-action="book" data-id="${item.id}" ${avail <= 0 ? "disabled" : ""}>
              ${avail <= 0 ? "Dates Unavailable" : "Book Now"}
            </button>
          </div>
        </article>`;
      })
      .join("");

    grid.querySelectorAll("button[data-action='calendar']").forEach((b) =>
      b.addEventListener("click", () => openCalendarModal(Number(b.dataset.id)))
    );
    grid.querySelectorAll("button[data-action='book']").forEach((b) =>
      b.addEventListener("click", () => openBookingModal(Number(b.dataset.id)))
    );
  }

  async function openCalendarModal(itemId, monthStr = null) {
    const now = new Date();
    const month = monthStr || `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}`;
    try {
      const cal = await api("GET", `/api/items/${itemId}/calendar?month=${month}`);
      const [y, m] = cal.month.split("-").map(Number);
      const firstDow = new Date(y, m - 1, 1).getDay();
      const prevDate = new Date(y, m - 2, 1);
      const nextDate = new Date(y, m, 1);
      const prevM = `${prevDate.getFullYear()}-${String(prevDate.getMonth() + 1).padStart(2, "0")}`;
      const nextM = `${nextDate.getFullYear()}-${String(nextDate.getMonth() + 1).padStart(2, "0")}`;
      const label = new Date(y, m - 1, 1).toLocaleDateString("en-IN", { month: "long", year: "numeric" });

      let cells = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"].map((d) => `<div class="cal-dow">${d}</div>`).join("");
      for (let i = 0; i < firstDow; i++) cells += `<div class="cal-cell empty"></div>`;
      for (const d of cal.days) {
        const cls = d.status === "FULL" ? "full" : d.status === "LIMITED" ? "limited" : "open";
        cells += `<div class="cal-cell ${cls}" title="${d.date}: ${d.availableQty}/${d.totalStock} free"><strong>${d.day}</strong><span class="cal-qty">${d.availableQty}/${d.totalStock}</span></div>`;
      }

      openModal(
        `Availability Calendar — ${cal.itemName}`,
        `
        <div class="cal-header">
          <button class="btn btn-sm btn-outline" id="calPrevBtn">← Prev</button>
          <strong>${escapeHtml(label)}</strong>
          <button class="btn btn-sm btn-outline" id="calNextBtn">Next →</button>
        </div>
        <div class="cal-grid">${cells}</div>
        <div class="cal-legend">
          <span><i class="legend-dot" style="background:#a7f3d0;"></i>All units free</span>
          <span><i class="legend-dot" style="background:#fde68a;"></i>Partially booked</span>
          <span><i class="legend-dot" style="background:#fecaca;"></i>Full (booking blocked)</span>
        </div>
        <div class="form-actions" style="margin-top:14px;">
          <button class="btn btn-primary" id="calBookNowBtn">Book This Item</button>
        </div>
        `
      );
      $("calPrevBtn").onclick = () => openCalendarModal(itemId, prevM);
      $("calNextBtn").onclick = () => openCalendarModal(itemId, nextM);
      $("calBookNowBtn").onclick = () => openBookingModal(itemId);
    } catch (err) { toast(err.message, "error"); }
  }

  function openBookingModal(itemId) {
    if (!state.user) {
      toast("Please sign in or create a customer account to book.", "alert");
      openAuthModal("login");
      return;
    }
    const item = state.items.find((i) => i.id === itemId);
    if (!item) return;
    const idemKey = genIdempotencyKey();
    const sDate = $("filterStartDate").value || todayIso(0);
    const eDate = $("filterEndDate").value || todayIso(1);

    openModal(
      `Reserve: ${item.name}`,
      `
      <form id="bookingForm" class="stack-form">
        <div id="bkCheckBox" class="alert-box alert-info">Checking live availability...</div>

        <div class="form-section-title">1. Dates &amp; Quantity</div>
        <div class="form-row-2">
          <label class="field"><span>Start Date</span><input type="date" id="bkStart" value="${escapeHtml(sDate)}" min="${todayIso(0)}" required /></label>
          <label class="field"><span>End Date</span><input type="date" id="bkEnd" value="${escapeHtml(eDate)}" min="${todayIso(0)}" required /></label>
        </div>
        <div class="form-row-2">
          <label class="field"><span>Quantity (Total stock: ${item.totalStock})</span><input type="number" id="bkQty" value="1" min="1" max="${item.totalStock}" required /></label>
          <label class="field"><span>Delivery Mode</span>
            <select id="bkDeliveryMode">
              <option value="SELF_PICKUP">Self Pickup at Shop</option>
              <option value="SHOP_DELIVERY">Shop Delivery to Venue/Site</option>
            </select>
          </label>
        </div>

        <div class="form-section-title">2. Ordered Person &amp; Customer Details (Stored)</div>
        <div class="form-row-2">
          <label class="field"><span>Ordered Person's Full Name *</span><input type="text" id="bkName" value="${escapeHtml(state.user.name)}" required /></label>
          <label class="field"><span>Username (@handle) *</span><input type="text" id="bkUsername" value="${escapeHtml(state.user.username || "")}" required /></label>
        </div>
        <div class="form-row-2">
          <label class="field"><span>Primary Mobile *</span><input type="tel" id="bkPhone" value="${escapeHtml(state.user.phone || "")}" required /></label>
          <label class="field"><span>Alternate / Site Phone</span><input type="tel" id="bkAltPhone" placeholder="Optional backup number" /></label>
        </div>
        <div class="form-row-2">
          <label class="field"><span>Email</span><input type="email" id="bkEmail" value="${escapeHtml(state.user.email || "")}" /></label>
          <label class="field"><span>Emergency / Supervisor Contact</span><input type="text" id="bkEmergency" placeholder="Name &amp; phone" /></label>
        </div>
        <label class="field"><span>Customer Full Address *</span><input type="text" id="bkAddress" value="${escapeHtml(state.user.address || "")}" required placeholder="Door/Street, Area, City" /></label>
        <label class="field"><span>Venue / Delivery Address (if different)</span><input type="text" id="bkDelivAddr" placeholder="Event hall, construction site, landmark..." /></label>

        <div class="form-section-title">3. ID Verification &amp; Work Details</div>
        <div class="form-row-2">
          <label class="field"><span>ID Proof Type</span>
            <select id="bkIdType">
              <option value="AADHAAR">Aadhaar Card</option>
              <option value="DRIVING_LICENSE">Driving License</option>
              <option value="VOTER_ID">Voter ID</option>
              <option value="PASSPORT">Passport</option>
              <option value="COMPANY_ID">Company / Site ID</option>
              <option value="NONE">Not Collected Yet</option>
            </select>
          </label>
          <label class="field"><span>ID Proof Ref Number</span><input type="text" id="bkIdNum" placeholder="Stored securely for handover" /></label>
        </div>
        <label class="field"><span>Event / Work Purpose</span><input type="text" id="bkPurpose" placeholder="Wedding tent setup, slab casting, party..." /></label>
        <label class="field"><span>Special Notes / Accessories Checklist</span><textarea id="bkNotes" rows="2" placeholder="Cables, drill bits, side curtains, delivery time..."></textarea></label>

        <div class="form-section-title">4. Advance Payment &amp; Security Deposit</div>
        <div class="form-row-2">
          <label class="field"><span>Advance Paid (₹0 if not specified yet)</span><input type="number" id="bkAdvance" value="0" min="0" step="0.01" /></label>
          <label class="field"><span>Security Deposit Collected (₹)</span><input type="number" id="bkDeposit" value="0" min="0" step="0.01" placeholder="Ref: ${item.depositAmount}/unit" /></label>
        </div>
        <div class="form-row-2">
          <label class="field"><span>Payment Mode</span>
            <select id="bkMethod">
              <option value="UNSPECIFIED">Not Specified Yet</option>
              <option value="UPI">UPI</option>
              <option value="CASH">Cash</option>
              <option value="BANK_TRANSFER">Bank Transfer</option>
              <option value="CARD">Card</option>
            </select>
          </label>
          <label class="field"><span>Payment Reference / Txn ID</span><input type="text" id="bkRef" placeholder="UPI txn / receipt #" /></label>
        </div>

        <div id="bkTotalBox" class="demo-creds"></div>
        <div class="form-actions">
          <button type="button" class="btn btn-outline" id="bkCancelModalBtn">Cancel</button>
          <button type="submit" class="btn btn-primary" id="bkSubmitBtn">Confirm &amp; Store Booking</button>
        </div>
      </form>
      `,
      true
    );

    const runLiveCheck = async () => {
      const box = $("bkCheckBox");
      const totalBox = $("bkTotalBox");
      const submit = $("bkSubmitBtn");
      try {
        const res = await api("POST", "/api/bookings/check", {
          itemId,
          startDate: $("bkStart").value,
          endDate: $("bkEnd").value,
          quantity: Number($("bkQty").value || 1),
        });
        state.pendingCheck = res;
        const adv = Number($("bkAdvance").value || 0);
        const dep = Number($("bkDeposit").value || 0);
        const bal = Math.max(0, res.totalAmount - adv);
        if (res.canBook) {
          box.className = "alert-box alert-ok";
          box.textContent = `✓ Available! ${res.availableQty} of ${res.totalStock} free for ${res.startDate} to ${res.endDate} (${res.daysCount} day(s)).`;
          submit.disabled = false;
        } else {
          box.className = "alert-box alert-error";
          box.textContent = `✕ Double-booking blocked! Only ${res.availableQty} of ${res.totalStock} free on those dates.`;
          submit.disabled = true;
        }
        totalBox.innerHTML = `Total Rental: <strong>${fmtMoney(res.totalAmount)}</strong> (${res.daysCount}d × ${res.requestedQty} × ${fmtMoney(res.dailyRate)})<br/>Advance Paid: <strong>${fmtMoney(adv)}</strong> • Balance Due: <strong>${fmtMoney(bal)}</strong> • Deposit Collected: <strong>${fmtMoney(dep)}</strong>`;
      } catch (err) {
        box.className = "alert-box alert-error";
        box.textContent = err.message;
        submit.disabled = true;
      }
    };

    ["bkStart", "bkEnd", "bkQty", "bkAdvance", "bkDeposit"].forEach((id) => $(id).addEventListener("input", runLiveCheck));
    $("bkCancelModalBtn").onclick = closeModal;
    runLiveCheck();

    $("bookingForm").onsubmit = async (e) => {
      e.preventDefault();
      $("bkSubmitBtn").disabled = true;
      try {
        const res = await api("POST", "/api/bookings", {
          itemId,
          startDate: $("bkStart").value,
          endDate: $("bkEnd").value,
          quantity: Number($("bkQty").value),
          customerName: $("bkName").value.trim(),
          customerUsername: $("bkUsername").value.trim(),
          customerPhone: $("bkPhone").value.trim(),
          alternatePhone: $("bkAltPhone").value.trim(),
          customerEmail: $("bkEmail").value.trim(),
          customerAddress: $("bkAddress").value.trim(),
          deliveryMode: $("bkDeliveryMode").value,
          deliveryAddress: $("bkDelivAddr").value.trim(),
          idProofType: $("bkIdType").value,
          idProofNumber: $("bkIdNum").value.trim(),
          emergencyContact: $("bkEmergency").value.trim(),
          eventPurpose: $("bkPurpose").value.trim(),
          specialNotes: $("bkNotes").value.trim(),
          advanceAmount: Number($("bkAdvance").value || 0),
          depositCollected: Number($("bkDeposit").value || 0),
          paymentMethod: $("bkMethod").value,
          paymentRef: $("bkRef").value.trim(),
          idempotencyKey: idemKey,
        });
        closeModal();
        toast(`Booking ${res.booking.bookingCode} saved & owner notified!`, "ok", "Reservation Confirmed");
        loadCatalogue();
        refreshUnreadCount();
        switchTab("bookings");
      } catch (err) {
        $("bkCheckBox").className = "alert-box alert-error";
        $("bkCheckBox").textContent = err.message;
        $("bkSubmitBtn").disabled = false;
      }
    };
  }

  // ---------- Booking Cards & Printable Invoice ----------
  function statusPill(status, isOverdue) {
    if (isOverdue) return `<span class="pill pill-red">Overdue Return</span>`;
    if (status === "CONFIRMED") return `<span class="pill pill-blue">Confirmed</span>`;
    if (status === "CHECKED_OUT") return `<span class="pill pill-amber">Checked Out</span>`;
    if (status === "RETURNED") return `<span class="pill pill-emerald">Returned</span>`;
    return `<span class="pill pill-slate">Cancelled</span>`;
  }

  function payPill(pstatus) {
    if (pstatus === "PAID") return `<span class="pill pill-emerald">Paid</span>`;
    if (pstatus === "PARTIAL") return `<span class="pill pill-amber">Advance Paid</span>`;
    return `<span class="pill pill-red">Unpaid</span>`;
  }

  function renderBookingsHtml(bookings, isOwnerView) {
    if (!bookings.length) return `<div class="empty-state">No bookings found for this filter.</div>`;
    return bookings
      .map((b) => {
        const actions = [];
        actions.push(`<button class="btn btn-sm btn-outline" data-bact="details" data-id="${b.id}">View &amp; Print Invoice</button>`);
        if (isOwnerView && b.status !== "CANCELLED") {
          actions.push(`<button class="btn btn-sm btn-outline" data-bact="payment" data-id="${b.id}">Record Payment</button>`);
        }
        if (isOwnerView && b.status === "CONFIRMED") {
          actions.push(`<button class="btn btn-sm btn-primary" data-bact="checkout" data-id="${b.id}">Hand Over</button>`);
        }
        if (isOwnerView && (b.status === "CONFIRMED" || b.status === "CHECKED_OUT")) {
          actions.push(`<button class="btn btn-sm btn-success" data-bact="checkin" data-id="${b.id}">Return Check-In</button>`);
        }
        if (b.status === "CONFIRMED") {
          actions.push(`<button class="btn btn-sm btn-danger" data-bact="cancel" data-id="${b.id}">Cancel</button>`);
        }
        return `
        <article class="booking-card ${b.isOverdue ? "overdue" : ""}">
          <div class="booking-head">
            <div>
              <div class="booking-code">${escapeHtml(b.bookingCode)} • <span>@${escapeHtml(b.customerUsername || "user")}</span></div>
              <div class="booking-title">${escapeHtml(b.itemName)} × ${b.quantity}</div>
              <div class="muted"><strong>${escapeHtml(b.customerName)}</strong> • ${escapeHtml(b.customerPhone)}${b.deliveryMode === "SHOP_DELIVERY" ? " • Delivery" : " • Self Pickup"}${b.eventPurpose ? " • " + escapeHtml(b.eventPurpose) : ""}</div>
            </div>
            <div style="display:flex;gap:6px;flex-wrap:wrap;">
              ${statusPill(b.status, b.isOverdue)}
              ${payPill(b.paymentStatus)}
            </div>
          </div>
          <div class="booking-meta">
            <div><div class="meta-label">Rental Dates</div><div class="meta-val">${escapeHtml(b.startDate)} → ${escapeHtml(b.endDate)} (${b.daysCount}d)</div></div>
            <div><div class="meta-label">Total Bill</div><div class="meta-val">${fmtMoney(b.grandTotal)}</div></div>
            <div><div class="meta-label">Advance Paid</div><div class="meta-val">${fmtMoney(b.advancePaid)}</div></div>
            <div><div class="meta-label">Balance Due</div><div class="meta-val">${fmtMoney(b.balanceDue)}</div></div>
            <div><div class="meta-label">Security Deposit</div><div class="meta-val">${fmtMoney(b.depositCollected || 0)} (${escapeHtml(b.depositStatus || "PENDING")})</div></div>
            <div><div class="meta-label">ID Proof</div><div class="meta-val">${escapeHtml(b.idProofType || "NONE")}${b.idProofMasked ? " " + escapeHtml(b.idProofMasked) : ""}</div></div>
          </div>
          ${b.customerAddress ? `<div class="muted"><strong>Address:</strong> ${escapeHtml(b.customerAddress)}${b.deliveryAddress ? " | <strong>Site:</strong> " + escapeHtml(b.deliveryAddress) : ""}</div>` : ""}
          ${b.returnCondition ? `<div class="muted"><strong>Return Check-In:</strong> ${escapeHtml(b.returnCondition)}${b.returnNotes ? " — " + escapeHtml(b.returnNotes) : ""}</div>` : ""}
          <div class="booking-actions">${actions.join("")}</div>
        </article>`;
      })
      .join("");
  }

  function wireBookingActions(container, bookings, reloadFn) {
    container.querySelectorAll("button[data-bact]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const id = Number(btn.dataset.id);
        const act = btn.dataset.bact;
        const booking = bookings.find((x) => x.id === id);
        if (!booking) return;

        if (act === "details") return openBookingDetailsModal(booking);
        if (act === "payment") return openPaymentModal(booking, reloadFn);
        if (act === "checkin") return openCheckinModal(booking, reloadFn);
        if (act === "checkout") {
          try {
            await api("POST", `/api/bookings/${id}/checkout`, {});
            toast(`${booking.bookingCode} marked Checked Out.`);
            reloadFn();
          } catch (err) { toast(err.message, "error"); }
        }
        if (act === "cancel") {
          if (!confirm(`Cancel booking ${booking.bookingCode}? These dates will be freed immediately.`)) return;
          try {
            await api("POST", `/api/bookings/${id}/cancel`, {});
            toast(`Booking ${booking.bookingCode} cancelled.`);
            reloadFn();
            loadCatalogue();
          } catch (err) { toast(err.message, "error"); }
        }
      });
    });
  }

  function openBookingDetailsModal(b) {
    const payRows = (b.payments || []).length
      ? b.payments.map((p) => `<tr><td>${escapeHtml((p.recordedAt || "").slice(0, 10))}</td><td>${fmtMoney(p.amount)}</td><td>${escapeHtml(p.method)}</td><td>${escapeHtml(p.reference || p.notes || "—")}</td></tr>`).join("")
      : `<tr><td colspan="4" style="text-align:center;color:#64748b;">No payments recorded yet.</td></tr>`;

    openModal(
      `Rental Invoice & Handover Slip • ${b.bookingCode}`,
      `
      <div class="invoice-sheet">
        <div class="invoice-header">
          <div>
            <div class="invoice-brand">RentGuard Tools &amp; Event Rental</div>
            <div class="muted">Official Booking Receipt &amp; Stored Customer Record</div>
          </div>
          <div style="text-align:right;">
            <div class="booking-code">${escapeHtml(b.bookingCode)}</div>
            <div>Status: <strong>${escapeHtml(b.status)}</strong></div>
            <div class="muted">Booked: ${escapeHtml((b.createdAt || "").slice(0, 10))}</div>
          </div>
        </div>

        <div class="invoice-grid">
          <div>
            <p><strong>Ordered Person (Customer)</strong></p>
            <p>Name: <strong>${escapeHtml(b.customerName)}</strong></p>
            <p>Username: <code>@${escapeHtml(b.customerUsername || "user")}</code></p>
            <p>Phone: ${escapeHtml(b.customerPhone)}${b.alternatePhone ? " / " + escapeHtml(b.alternatePhone) : ""}</p>
            <p>Email: ${escapeHtml(b.customerEmail || "—")}</p>
            <p>Address: ${escapeHtml(b.customerAddress || "—")}</p>
          </div>
          <div>
            <p><strong>Verification &amp; Logistics</strong></p>
            <p>ID Proof: <strong>${escapeHtml(b.idProofType || "NONE")}</strong> ${escapeHtml(b.idProofNumber || "")}</p>
            <p>Delivery: <strong>${escapeHtml(b.deliveryMode === "SHOP_DELIVERY" ? "Shop Delivery" : "Self Pickup")}</strong></p>
            <p>Venue/Site: ${escapeHtml(b.deliveryAddress || "Same as customer address")}</p>
            <p>Purpose: ${escapeHtml(b.eventPurpose || "—")}</p>
            <p>Emergency Contact: ${escapeHtml(b.emergencyContact || "—")}</p>
          </div>
        </div>

        <div class="table-wrap">
          <table>
            <thead><tr><th>SKU</th><th>Equipment / Tool</th><th>Dates</th><th>Qty</th><th>Days</th><th>Rate/Day</th><th>Subtotal</th></tr></thead>
            <tbody>
              <tr>
                <td><code>${escapeHtml(b.itemSku)}</code></td>
                <td><strong>${escapeHtml(b.itemName)}</strong></td>
                <td>${escapeHtml(b.startDate)} → ${escapeHtml(b.endDate)}</td>
                <td>${b.quantity}</td>
                <td>${b.daysCount}</td>
                <td>${fmtMoney(b.dailyRate)}</td>
                <td><strong>${fmtMoney(b.totalAmount)}</strong></td>
              </tr>
            </tbody>
          </table>
        </div>

        <div class="booking-meta">
          <div><div class="meta-label">Base Rental</div><div class="meta-val">${fmtMoney(b.totalAmount)}</div></div>
          <div><div class="meta-label">Late / Damage Fees</div><div class="meta-val">${fmtMoney((b.lateFee || 0) + (b.damageFee || 0))}</div></div>
          <div><div class="meta-label">Advance / Paid</div><div class="meta-val">${fmtMoney(b.advancePaid)}</div></div>
          <div><div class="meta-label">Balance Due</div><div class="meta-val">${fmtMoney(b.balanceDue)}</div></div>
          <div><div class="meta-label">Security Deposit</div><div class="meta-val">${fmtMoney(b.depositCollected || 0)} (${escapeHtml(b.depositStatus || "PENDING")})</div></div>
          <div><div class="meta-label">Payment Status</div><div class="meta-val">${escapeHtml(b.paymentStatus)}</div></div>
        </div>

        ${b.specialNotes ? `<div class="alert-box alert-info"><strong>Notes / Accessories Checklist:</strong> ${escapeHtml(b.specialNotes)}</div>` : ""}

        <div>
          <strong>Payment Ledger (Stored)</strong>
          <div class="table-wrap" style="margin-top:6px;">
            <table><thead><tr><th>Date</th><th>Amount</th><th>Mode</th><th>Reference / Note</th></tr></thead><tbody>${payRows}</tbody></table>
          </div>
        </div>

        ${b.returnedAt ? `<div class="alert-box alert-ok"><strong>Return Check-In:</strong> Condition ${escapeHtml(b.returnCondition)} on ${escapeHtml(b.returnedAt.slice(0, 10))}. ${escapeHtml(b.returnNotes)}</div>` : ""}

        <div class="sign-row">
          <div class="sign-box">Customer Signature (${escapeHtml(b.customerName)})</div>
          <div class="sign-box">Shop Owner Signature &amp; Stamp</div>
        </div>

        <div class="form-actions no-print">
          <button class="btn btn-outline" id="printInvoiceBtn">Print / Save PDF</button>
          <button class="btn btn-primary" id="closeReceiptBtn">Done</button>
        </div>
      </div>
      `,
      true
    );
    $("printInvoiceBtn").onclick = () => window.print();
    $("closeReceiptBtn").onclick = closeModal;
  }

  function openPaymentModal(b, reloadFn) {
    openModal(
      `Record Payment • ${b.bookingCode}`,
      `
      <form id="payForm" class="stack-form">
        <div class="demo-creds">Ordered by: <strong>${escapeHtml(b.customerName)}</strong> (@${escapeHtml(b.customerUsername)})<br/>Balance Due: <strong>${fmtMoney(b.balanceDue)}</strong> (Already paid: ${fmtMoney(b.advancePaid)})</div>
        <label class="field"><span>Amount Received (₹)</span><input type="number" id="payAmt" min="0.01" step="0.01" value="${b.balanceDue > 0 ? b.balanceDue : ""}" required /></label>
        <label class="field"><span>Method</span>
          <select id="payMethod"><option value="UPI">UPI</option><option value="CASH">Cash</option><option value="BANK_TRANSFER">Bank Transfer</option><option value="CARD">Card</option></select>
        </label>
        <label class="field"><span>Reference / Transaction ID</span><input type="text" id="payRef" placeholder="Optional" /></label>
        <label class="field"><span>Notes</span><input type="text" id="payNotes" placeholder="Advance / partial / final" /></label>
        <div class="form-actions"><button type="submit" class="btn btn-primary">Save Payment Record</button></div>
      </form>
      `
    );
    $("payForm").onsubmit = async (e) => {
      e.preventDefault();
      try {
        await api("POST", `/api/bookings/${b.id}/payment`, {
          amount: Number($("payAmt").value),
          method: $("payMethod").value,
          reference: $("payRef").value.trim(),
          notes: $("payNotes").value.trim(),
        });
        closeModal();
        toast("Payment recorded.");
        reloadFn();
      } catch (err) { toast(err.message, "error"); }
    };
  }

  function openCheckinModal(b, reloadFn) {
    openModal(
      `Return Check-In • ${b.bookingCode}`,
      `
      <form id="checkinForm" class="stack-form">
        <div class="demo-creds">Checking in <strong>${b.quantity}× ${escapeHtml(b.itemName)}</strong> from <strong>${escapeHtml(b.customerName)}</strong> (@${escapeHtml(b.customerUsername)}).<br/>Balance due: <strong>${fmtMoney(b.balanceDue)}</strong> • Deposit held: <strong>${fmtMoney(b.depositCollected || 0)}</strong>.</div>
        <div class="form-row-2">
          <label class="field"><span>Returned Item Condition</span>
            <select id="ciCond">
              <option value="GOOD">Good — Ready for next booking</option>
              <option value="MINOR_WEAR">Minor Wear</option>
              <option value="DAMAGED">Damaged</option>
              <option value="MISSING_PART">Missing Part / Accessory</option>
            </select>
          </label>
          <label class="field"><span>Security Deposit Status</span>
            <select id="ciDepStatus">
              <option value="REFUNDED" ${b.depositCollected > 0 ? "selected" : ""}>Refunded to Customer</option>
              <option value="DEDUCTED">Deducted for Damage/Late</option>
              <option value="HELD">Still Held</option>
              <option value="PENDING" ${!b.depositCollected ? "selected" : ""}>None / Pending</option>
            </select>
          </label>
        </div>
        <div class="form-row-2">
          <label class="field"><span>Late Fee (₹)</span><input type="number" id="ciLate" value="0" min="0" step="0.01" /></label>
          <label class="field"><span>Damage Fee (₹)</span><input type="number" id="ciDmg" value="0" min="0" step="0.01" /></label>
        </div>
        <div class="form-row-2">
          <label class="field"><span>Final Payment Collected Now (₹)</span><input type="number" id="ciSettle" value="${b.balanceDue > 0 ? b.balanceDue : 0}" min="0" step="0.01" /></label>
          <label class="field"><span>Payment Mode</span>
            <select id="ciMethod"><option value="CASH">Cash</option><option value="UPI">UPI</option><option value="CARD">Card</option><option value="BANK_TRANSFER">Bank Transfer</option></select>
          </label>
        </div>
        <label class="field"><span>Inspection Notes</span><textarea id="ciNotes" rows="2" placeholder="All cables, bits, poles verified..."></textarea></label>
        <div class="form-actions"><button type="submit" class="btn btn-success">Complete Return Check-In</button></div>
      </form>
      `
    );
    $("checkinForm").onsubmit = async (e) => {
      e.preventDefault();
      try {
        await api("POST", `/api/bookings/${b.id}/checkin`, {
          condition: $("ciCond").value,
          depositStatus: $("ciDepStatus").value,
          lateFee: Number($("ciLate").value || 0),
          damageFee: Number($("ciDmg").value || 0),
          settledAmount: Number($("ciSettle").value || 0),
          paymentMethod: $("ciMethod").value,
          returnNotes: $("ciNotes").value.trim(),
        });
        closeModal();
        toast(`${b.bookingCode} returned! Stock released immediately.`);
        reloadFn();
        loadCatalogue();
      } catch (err) { toast(err.message, "error"); }
    };
  }

  // ---------- My Bookings Tab ----------
  async function loadMyBookings() {
    const el = $("myBookingsList");
    if (!state.user) {
      el.innerHTML = `<div class="empty-state">Please <strong>Sign In</strong> to view your booked tools, invoices, and advance payment receipts.</div>`;
      return;
    }
    try {
      const status = $("myBookingFilter").value;
      const res = await api("GET", `/api/bookings?status=${encodeURIComponent(status)}`);
      el.innerHTML = renderBookingsHtml(res.bookings || [], state.user.role === "owner");
      wireBookingActions(el, res.bookings || [], loadMyBookings);
    } catch (err) {
      el.innerHTML = `<div class="empty-state">${escapeHtml(err.message)}</div>`;
    }
  }

  // ---------- Owner Hub ----------
  async function loadOwnerHub() {
    if (!state.user || state.user.role !== "owner") return;
    try {
      const [sumRes, bkRes, custRes, notifRes, invRes] = await Promise.all([
        api("GET", "/api/owner/summary"),
        api("GET", `/api/bookings?status=${encodeURIComponent($("ownerOrderStatus").value)}&q=${encodeURIComponent($("ownerOrderSearch").value.trim())}`),
        api("GET", "/api/owner/customers"),
        api("GET", "/api/notifications"),
        api("GET", "/api/items?all=1"),
      ]);
      const s = sumRes.summary;
      state.ownerBookings = bkRes.bookings || [];
      state.ownerCustomers = custRes.customers || [];

      $("ownerKpiGrid").innerHTML = `
        <div class="kpi-card"><div class="kpi-label">Active Orders</div><div class="kpi-val">${s.activeBookings}</div></div>
        <div class="kpi-card"><div class="kpi-label">Checked Out</div><div class="kpi-val">${s.checkedOutCount}</div></div>
        <div class="kpi-card"><div class="kpi-label">Overdue Returns</div><div class="kpi-val ${s.overdueReturns > 0 ? "danger" : ""}">${s.overdueReturns}</div></div>
        <div class="kpi-card"><div class="kpi-label">Advance Collected</div><div class="kpi-val success">${fmtMoney(s.advanceCollected)}</div></div>
        <div class="kpi-card"><div class="kpi-label">Balance Pending</div><div class="kpi-val">${fmtMoney(s.pendingBalance)}</div></div>
        <div class="kpi-card"><div class="kpi-label">Deposits Held</div><div class="kpi-val">${fmtMoney(s.depositsHeld || 0)}</div></div>
        <div class="kpi-card"><div class="kpi-label">Customers</div><div class="kpi-val">${s.totalCustomers || state.ownerCustomers.length}</div></div>
        <div class="kpi-card"><div class="kpi-label">Tools / Units</div><div class="kpi-val">${s.totalItems} / ${s.totalUnits}</div></div>
      `;
      updateBadge(s.unreadNotifications);

      const obList = $("ownerBookingsList");
      obList.innerHTML = renderBookingsHtml(state.ownerBookings, true);
      wireBookingActions(obList, state.ownerBookings, loadOwnerHub);

      $("ownerCustomersList").innerHTML = state.ownerCustomers.length
        ? `<table>
            <thead><tr><th>Username</th><th>Customer Name</th><th>Phone</th><th>Email</th><th>Address</th><th>Orders (Active)</th><th>Paid</th><th>Balance</th><th>Deposit Held</th></tr></thead>
            <tbody>
              ${state.ownerCustomers.map((c) => `<tr>
                <td><code>@${escapeHtml(c.username)}</code></td>
                <td><strong>${escapeHtml(c.name)}</strong></td>
                <td>${escapeHtml(c.phone)}</td>
                <td>${escapeHtml(c.email)}</td>
                <td>${escapeHtml(c.address || "—")}</td>
                <td>${c.totalBookings} (${c.activeBookings})</td>
                <td>${fmtMoney(c.totalPaid)}</td>
                <td>${fmtMoney(c.totalBalance)}</td>
                <td>${fmtMoney(c.heldDeposit)}</td>
              </tr>`).join("")}
            </tbody>
          </table>`
        : `<div class="empty-state">No customers registered yet.</div>`;

      const nList = $("notificationsList");
      const notifs = notifRes.notifications || [];
      nList.innerHTML = notifs.length
        ? notifs.map((n) => `
          <div class="notif-card ${n.isRead ? "" : "unread"}">
            <div>
              <div class="notif-title">${escapeHtml(n.title)}</div>
              <div class="notif-msg">${escapeHtml(n.message)}</div>
              <div class="notif-time">${escapeHtml((n.createdAt || "").replace("T", " ").slice(0, 19))} UTC</div>
            </div>
            ${n.isRead ? "" : `<button class="btn btn-sm btn-outline" data-read-id="${n.id}">Mark Read</button>`}
          </div>`).join("")
        : `<div class="empty-state">No alerts yet.</div>`;
      nList.querySelectorAll("button[data-read-id]").forEach((b) =>
        b.addEventListener("click", async () => {
          await api("POST", "/api/notifications/read", { notificationId: Number(b.dataset.readId) });
          loadOwnerHub();
        })
      );

      const items = invRes.items || [];
      $("ownerInventoryList").innerHTML = `
        <table>
          <thead><tr><th>SKU</th><th>Item</th><th>Category</th><th>Stock</th><th>Daily Rate</th><th>Deposit</th><th>Status</th><th></th></tr></thead>
          <tbody>
            ${items.map((i) => `<tr>
              <td><code>${escapeHtml(i.sku)}</code></td>
              <td><strong>${escapeHtml(i.name)}</strong></td>
              <td>${escapeHtml(i.category)}</td>
              <td>${i.totalStock}</td>
              <td>${fmtMoney(i.dailyRate)}</td>
              <td>${fmtMoney(i.depositAmount)}</td>
              <td>${i.isActive ? `<span class="pill pill-emerald">Active</span>` : `<span class="pill pill-slate">Hidden</span>`}</td>
              <td><button class="btn btn-sm btn-outline" data-edit-item="${i.id}">Edit</button></td>
            </tr>`).join("")}
          </tbody>
        </table>`;
      $("ownerInventoryList").querySelectorAll("button[data-edit-item]").forEach((b) =>
        b.addEventListener("click", () => {
          const item = items.find((x) => x.id === Number(b.dataset.editItem));
          if (item) openItemFormModal(item);
        })
      );

      if (!isOfflineLocalMode()) {
        const ws = await api("GET", "/api/settings/webhook");
        $("ntfyTopicInput").value = ws.ntfyTopic || "";
      }
    } catch (err) { toast(err.message, "error"); }
  }

  function exportOrdersCsvClient() {
    if (!isOfflineLocalMode()) {
      const baseUrl = isAndroidBridge() && window.AndroidBridge.getServerUrl ? window.AndroidBridge.getServerUrl() : "";
      window.open(`${baseUrl}/api/bookings/export?token=${encodeURIComponent(state.token)}`, "_blank");
      return;
    }
    const headers = [
      "Booking Code", "Status", "Item SKU", "Item Name", "Qty", "Start Date", "End Date", "Days",
      "Customer Name", "Username", "Phone", "Alt Phone", "Email", "Address", "ID Proof Type", "ID Proof Ref",
      "Delivery Mode", "Delivery Address", "Purpose", "Emergency Contact", "Notes",
      "Grand Total", "Advance Paid", "Balance Due", "Payment Status", "Deposit Collected", "Deposit Status",
    ];
    const rows = state.ownerBookings.map((b) => [
      b.bookingCode, b.status, b.itemSku, b.itemName, b.quantity, b.startDate, b.endDate, b.daysCount,
      b.customerName, b.customerUsername, b.customerPhone, b.alternatePhone, b.customerEmail, b.customerAddress,
      b.idProofType, b.idProofNumber, b.deliveryMode, b.deliveryAddress, b.eventPurpose, b.emergencyContact, b.specialNotes,
      b.grandTotal, b.advancePaid, b.balanceDue, b.paymentStatus, b.depositCollected, b.depositStatus,
    ]);
    downloadCsv("rentguard-bookings-report.csv", headers, rows);
    toast("Bookings CSV exported.");
  }

  function exportCustomersCsvClient() {
    const headers = ["Username", "Name", "Phone", "Email", "Address", "Total Orders", "Active Orders", "Total Paid", "Balance Due", "Held Deposit"];
    const rows = state.ownerCustomers.map((c) => [
      c.username, c.name, c.phone, c.email, c.address, c.totalBookings, c.activeBookings, c.totalPaid, c.totalBalance, c.heldDeposit,
    ]);
    downloadCsv("rentguard-customers.csv", headers, rows);
    toast("Customer directory CSV exported.");
  }

  function openItemFormModal(item = null) {
    const cats = ["Tents", "Speakers", "Tools", "Power", "Lighting", "Furniture"];
    const icons = ["tent", "speaker", "drill", "washer", "power", "light", "chair", "tool"];
    openModal(
      item ? `Edit Item • ${item.sku}` : "Add New Rental Item",
      `
      <form id="itemForm" class="stack-form">
        <div class="form-row-2">
          <label class="field"><span>Item Name</span><input type="text" id="itName" value="${escapeHtml(item?.name || "")}" required /></label>
          <label class="field"><span>SKU Code</span><input type="text" id="itSku" value="${escapeHtml(item?.sku || "")}" placeholder="Auto if blank" /></label>
        </div>
        <div class="form-row-2">
          <label class="field"><span>Category</span><select id="itCat">${cats.map((c) => `<option ${item?.category === c ? "selected" : ""}>${c}</option>`).join("")}</select></label>
          <label class="field"><span>Icon</span><select id="itIcon">${icons.map((ic) => `<option ${item?.iconKey === ic ? "selected" : ""}>${ic}</option>`).join("")}</select></label>
        </div>
        <div class="form-row-2">
          <label class="field"><span>Daily Rate (₹)</span><input type="number" id="itRate" value="${item?.dailyRate ?? 500}" min="1" step="0.01" required /></label>
          <label class="field"><span>Total Stock Units</span><input type="number" id="itStock" value="${item?.totalStock ?? 1}" min="1" max="500" required /></label>
        </div>
        <label class="field"><span>Suggested Deposit (₹)</span><input type="number" id="itDep" value="${item?.depositAmount ?? 500}" min="0" step="0.01" /></label>
        <label class="field"><span>Specs</span><input type="text" id="itSpecs" value="${escapeHtml(item?.specs || "")}" placeholder="Size, wattage, accessories..." /></label>
        <label class="field"><span>Description</span><textarea id="itDesc" rows="2">${escapeHtml(item?.description || "")}</textarea></label>
        <div class="form-actions"><button type="submit" class="btn btn-primary">${item ? "Save Changes" : "Add Item"}</button></div>
      </form>
      `
    );
    $("itemForm").onsubmit = async (e) => {
      e.preventDefault();
      const payload = {
        name: $("itName").value.trim(),
        sku: $("itSku").value.trim(),
        category: $("itCat").value,
        iconKey: $("itIcon").value,
        dailyRate: Number($("itRate").value),
        totalStock: Number($("itStock").value),
        depositAmount: Number($("itDep").value || 0),
        specs: $("itSpecs").value.trim(),
        description: $("itDesc").value.trim(),
        isActive: true,
      };
      try {
        if (item) await api("PUT", `/api/items/${item.id}`, payload);
        else await api("POST", "/api/items", payload);
        closeModal();
        toast(item ? "Item updated." : "New item added to catalogue.");
        loadOwnerHub();
        loadCatalogue();
      } catch (err) { toast(err.message, "error"); }
    };
  }

  // ---------- Share & Connect Tab ----------
  function updateShareTab() {
    if (isAndroidBridge()) {
      $("androidServerConfig").classList.remove("hidden");
      const curUrl = window.AndroidBridge.getServerUrl ? window.AndroidBridge.getServerUrl() : "";
      $("serverUrlInput").value = curUrl;
      $("connectionModeDesc").textContent = curUrl
        ? `Connected to live Python server: ${curUrl}. Bookings sync across all devices and send instant Owner mobile alerts.`
        : "Running in Standalone Offline Mode using the built-in Java SQLite database (15 tools & sample customer orders preloaded).";
      $("shareUrlInput").value = curUrl || "Install RentGuard-Tools-Rental.apk or start Python server to share link";
    } else {
      $("connectionModeDesc").textContent = `Connected to live Python server (${window.location.origin}). Share this URL with friends on the same Wi-Fi or after deploying online.`;
      $("shareUrlInput").value = window.location.origin;
    }
  }

  // ---------- Event Wiring ----------
  function bindEvents() {
    document.querySelectorAll("[data-tab]").forEach((btn) => btn.addEventListener("click", () => switchTab(btn.dataset.tab)));
    document.querySelectorAll(".subtab").forEach((btn) =>
      btn.addEventListener("click", () => {
        document.querySelectorAll(".subtab").forEach((b) => b.classList.remove("active"));
        document.querySelectorAll(".subtab-panel").forEach((p) => p.classList.remove("active"));
        btn.classList.add("active");
        $("subtab-" + btn.dataset.subtab).classList.add("active");
      })
    );
    $("brandHome").onclick = () => switchTab("catalogue");
    $("authBtn").onclick = () => openAuthModal("login");
    $("notifBellBtn").onclick = () => {
      switchTab("owner");
      document.querySelector(".subtab[data-subtab='owner-alerts']").click();
    };
    $("modalCloseBtn").onclick = closeModal;
    $("modalBackdrop").addEventListener("click", (e) => { if (e.target === $("modalBackdrop")) closeModal(); });

    $("checkAvailBtn").onclick = loadCatalogue;
    $("filterSearch").addEventListener("keydown", (e) => { if (e.key === "Enter") loadCatalogue(); });
    $("categoryBar").querySelectorAll(".chip").forEach((ch) =>
      ch.addEventListener("click", () => {
        $("categoryBar").querySelectorAll(".chip").forEach((x) => x.classList.remove("active"));
        ch.classList.add("active");
        state.activeCategory = ch.dataset.cat;
        loadCatalogue();
      })
    );

    $("myBookingFilter").onchange = loadMyBookings;
    $("refreshMyBookingsBtn").onclick = loadMyBookings;
    $("ownerOrderStatus").onchange = loadOwnerHub;
    $("refreshOwnerOrdersBtn").onclick = loadOwnerHub;
    $("ownerOrderSearch").addEventListener("keydown", (e) => { if (e.key === "Enter") loadOwnerHub(); });
    $("exportCsvBtn").onclick = exportOrdersCsvClient;
    $("exportCustomersCsvBtn").onclick = exportCustomersCsvClient;
    $("addItemBtn").onclick = () => openItemFormModal(null);

    $("markAllReadBtn").onclick = async () => {
      await api("POST", "/api/notifications/read", { all: true });
      toast("All notifications marked as read.");
      loadOwnerHub();
    };

    $("enableBrowserPushBtn").onclick = async () => {
      if (isAndroidBridge() && window.AndroidBridge.requestNotificationPermission) {
        window.AndroidBridge.requestNotificationPermission();
        toast("Android notification permission requested.");
        return;
      }
      if (!("Notification" in window)) { toast("Browser notifications not supported in this browser.", "alert"); return; }
      const perm = await Notification.requestPermission();
      toast(perm === "granted" ? "Live owner alerts enabled!" : "Notification permission denied.", perm === "granted" ? "ok" : "alert");
    };

    $("webhookSettingsForm").onsubmit = async (e) => {
      e.preventDefault();
      try {
        await api("POST", "/api/settings/webhook", {
          ntfyTopic: $("ntfyTopicInput").value.trim(),
          webhookUrl: $("webhookUrlInput").value.trim(),
        });
        toast("Owner mobile push alert settings saved!");
      } catch (err) { toast(err.message, "error"); }
    };

    $("copyShareUrlBtn").onclick = async () => {
      try { await navigator.clipboard.writeText($("shareUrlInput").value); toast("Share link copied!"); }
      catch (_) { $("shareUrlInput").select(); document.execCommand("copy"); toast("Share link copied!"); }
    };

    $("serverUrlForm").onsubmit = (e) => {
      e.preventDefault();
      if (isAndroidBridge() && window.AndroidBridge.setServerUrl) {
        window.AndroidBridge.setServerUrl($("serverUrlInput").value.trim());
        localStorage.removeItem(TOKEN_KEY);
        toast("Connection updated. Reloading...");
      }
    };
    $("useOfflineModeBtn").onclick = () => {
      if (isAndroidBridge() && window.AndroidBridge.setServerUrl) {
        window.AndroidBridge.setServerUrl("");
        localStorage.removeItem(TOKEN_KEY);
        toast("Switching to Standalone Local Mode...");
      }
    };
  }

  // ---------- Init ----------
  async function init() {
    $("filterStartDate").value = todayIso(1);
    $("filterEndDate").value = todayIso(2);
    $("modeBadge").textContent = isOfflineLocalMode()
      ? "Android Local Mode (Java SQLite)"
      : isAndroidBridge()
      ? "Android Live Connected"
      : "Live Web App (Python API)";

    bindEvents();
    if (state.token) {
      try {
        const me = await api("GET", "/api/auth/me");
        state.user = me.user;
      } catch (_) {
        state.token = "";
        localStorage.removeItem(TOKEN_KEY);
      }
    }
    updateAuthUI();
    updateShareTab();
    await loadCatalogue();
  }

  init();
})();
