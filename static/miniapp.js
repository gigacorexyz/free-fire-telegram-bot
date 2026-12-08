(() => {
  const tg = window.Telegram && window.Telegram.WebApp;
  const initData = tg ? tg.initData : "";
  const $ = (id) => document.getElementById(id);
  const state = { user: null, history: [] };
  if (tg) {
    tg.ready();
    tg.expand();
    try { tg.setHeaderColor("#101114"); tg.setBackgroundColor("#101114"); } catch (_) {}
  }

  async function api(path, options = {}) {
    const timeout = new AbortController();
    const timer = setTimeout(() => timeout.abort(), 6500);
    const response = await fetch(path, {
      signal: timeout.signal,
      ...options,
      headers: {
        "Content-Type": "application/json",
        "X-Telegram-Init-Data": initData,
        ...(options.headers || {})
      }
    }).finally(() => clearTimeout(timer));
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.error || "Request failed. Please try again.");
    return data;
  }

  async function showAuth(message) {
    await finishSplash();
    $("auth-state").classList.remove("hidden");
    $("auth-state").querySelector("p").textContent = message;
    document.querySelectorAll("main > section").forEach(el => el.classList.add("hidden"));
  }

  function updateDashboard(user) {
    state.user = user;
    const name = user.first_name || user.username || "PLAYER";
    $("top-name").textContent = name.toUpperCase().slice(0, 18);
    $("avatar").textContent = name.charAt(0).toUpperCase();
    $("profile-avatar").textContent = name.charAt(0).toUpperCase();
    $("profile-name").textContent = name;
    $("profile-username").textContent = user.username ? "@" + user.username : "Telegram player";
    $("profile-id").textContent = user.id;
    $("remaining").textContent = user.remaining_today;
    $("used").textContent = user.used_today;
    $("total").textContent = user.total_requests;
    $("quota-caption").textContent = user.remaining_today + " of " + user.daily_limit + " remaining";
    const pct = user.daily_limit > 0 ? (user.used_today / user.daily_limit) * 100 : 100;
    $("quota-bar").style.width = Math.min(100, pct) + "%";
    $("profile-limit").textContent = user.daily_limit;
    $("profile-used").textContent = user.used_today;
    $("profile-remaining").textContent = user.remaining_today;
    const maintenanceBanner = $("maintenance-banner");
    maintenanceBanner.classList.toggle("hidden", !user.maintenance);
    if (user.maintenance) {
      $("submit-btn").disabled = true;
      $("submit-btn").querySelector("span").textContent = "TEMPORARILY UNAVAILABLE";
      $("region").disabled = true;
      $("uid").disabled = true;
      document.querySelectorAll('.nav-item[data-view="history"], .nav-item[data-view="leaderboard"]').forEach(item => item.disabled = true);
    } else {
      $("submit-btn").disabled = false;
      $("submit-btn").querySelector("span").textContent = "SUBMIT DEMO REQUEST";
      $("region").disabled = false;
      $("uid").disabled = false;
      document.querySelectorAll('.nav-item[data-view="history"], .nav-item[data-view="leaderboard"]').forEach(item => item.disabled = false);
    }
  }

  function renderHistory(items) {
    const target = $("history-list");
    if (!items.length) {
      target.innerHTML = '<div class="empty-state">No free likes requests yet.</div>';
      return;
    }
    target.replaceChildren();
    items.forEach(item => {
      const row = document.createElement("div");
      row.className = "history-item";
      const left = document.createElement("div");
      const title = document.createElement("b");
      title.textContent = "UID " + item.uid + " · " + item.region;
      const date = document.createElement("small");
      date.textContent = item.created_at ? new Date(item.created_at).toLocaleString() : "Date unavailable";
      left.append(title, date);
      const status = document.createElement("span");
      status.className = "history-status";
      status.textContent = item.status || "MOCK";
      row.append(left, status);
      target.append(row);
    });
  }

  function renderLeaderboard(items) {
    const target = $("leaderboard-list");
    target.replaceChildren();
    if (!items.length) {
      target.innerHTML = '<div class="empty-state">No request activity on the leaderboard yet.</div>';
      return;
    }
    items.forEach(item => {
      const row = document.createElement("div");
      row.className = "leaderboard-item" + (item.is_you ? " is-you" : "");
      const rank = document.createElement("span");
      rank.className = "leaderboard-rank";
      rank.textContent = "#" + item.rank;
      const name = document.createElement("b");
      name.className = "leaderboard-name";
      name.textContent = item.name + (item.is_you ? " (YOU)" : "");
      const count = document.createElement("span");
      count.className = "leaderboard-count";
      count.textContent = item.requests + " requests";
      row.append(rank, name, count);
      target.append(row);
    });
  }

  function showError(message) {
    $("error-message").textContent = message;
    $("error-message").classList.remove("hidden");
  }

  document.querySelectorAll(".nav-item").forEach(button => {
    button.addEventListener("click", async () => {
      const view = button.dataset.view;
      document.querySelectorAll(".nav-item").forEach(item => item.classList.toggle("active", item === button));
      ["home", "rewards", "history", "leaderboard", "profile", "admin"].forEach(name => {
        const panel = $(name + "-view");
        if (panel) panel.classList.toggle("hidden", name !== view);
      });
      $("error-message").classList.add("hidden");
      if (view === "rewards") {
        try { await loadRewards(); }
        catch (error) { showRewardsMessage(error.message, true); }
      }
      if (view === "history") {
        try {
          const data = await api("/api/history");
          renderHistory(data.items || []);
        } catch (error) { showError(error.message); }
      }
      if (view === "leaderboard") {
        try {
          const data = await api("/api/leaderboard");
          renderLeaderboard(data.items || []);
        } catch (error) { showError(error.message); }
      }
      if (view === "admin" && state.user && state.user.is_admin) {
        try { await loadAdminOverview(); }
        catch (error) { showAdminMessage(error.message, true); }
      }
    });
  });

  $("like-form").addEventListener("submit", async event => {
    event.preventDefault();
    $("error-message").classList.add("hidden");
    $("result-card").classList.add("hidden");
    const button = $("submit-btn");
    button.disabled = true;
    button.querySelector("span").textContent = "PROCESSING...";
    try {
      const result = await api("/api/like", {
        method: "POST",
        body: JSON.stringify({ region: $("region").value, uid: $("uid").value.trim() })
      });
      $("remaining").textContent = result.remaining_today;
      $("used").textContent = state.user ? state.user.daily_limit - result.remaining_today : "—";
      $("total").textContent = state.user ? state.user.total_requests + 1 : "—";
      if (state.user) state.user.total_requests += 1;
      $("quota-caption").textContent = result.remaining_today + " requests remaining";
      $("quota-bar").style.width = (state.user && state.user.daily_limit ? ((state.user.daily_limit - result.remaining_today) / state.user.daily_limit) * 100 : 100) + "%";
      const card = $("result-card");
      card.replaceChildren();
      const heading = document.createElement("h3");
      heading.textContent = "✓ DEMO REQUEST COMPLETE";
      const intro = document.createElement("div");
      intro.textContent = result.nickname + " · UID " + result.uid + " · " + result.region;
      const numbers = document.createElement("div");
      numbers.className = "result-numbers";
      [["BEFORE", result.before], ["AFTER", result.after], ["SIMULATED", "+" + result.given]].forEach(([label, value]) => {
        const cell = document.createElement("div");
        const small = document.createElement("small");
        small.textContent = label;
        const bold = document.createElement("b");
        bold.textContent = value;
        cell.append(small, bold);
        numbers.append(cell);
      });
      const note = document.createElement("div");
      note.textContent = "DEMO ONLY — no likes were sent to Free Fire.";
      card.append(heading, intro, numbers, note);
      card.classList.remove("hidden");
      $("uid").value = "";
      if (tg && tg.HapticFeedback) tg.HapticFeedback.notificationOccurred("success");
    } catch (error) {
      showError(error.message);
      if (tg && tg.HapticFeedback) tg.HapticFeedback.notificationOccurred("error");
    } finally {
      button.disabled = false;
      button.querySelector("span").textContent = "SUBMIT DEMO REQUEST";
    }
  });


  function showRewardsMessage(message, isError = false) {
    const target = $("rewards-message");
    target.textContent = message;
    target.classList.remove("hidden");
    target.classList.toggle("is-error", isError);
  }

  function renderRewards(data) {
    const wallet = data.wallet || {};
    $("reward-coins").textContent = Number(wallet.coins || 0).toLocaleString();
    $("reward-xp").textContent = Number(wallet.xp || 0).toLocaleString();
    $("reward-level").textContent = wallet.level || 1;
    $("reward-streak").textContent = wallet.current_streak || 0;
    $("checkin-description").textContent = data.checkin && data.checkin.available
      ? "Today's reward: 25+ virtual coins and 10 XP. Consecutive days increase the coin bonus."
      : "Today's check-in has already been claimed. Come back after the next UTC day.";
    $("checkin-button").disabled = !(data.checkin && data.checkin.available);
    $("checkin-button").textContent = $("checkin-button").disabled ? "CHECK-IN CLAIMED" : "CLAIM DAILY CHECK-IN";

    const missions = $("mission-list");
    missions.replaceChildren();
    (data.missions || []).forEach(mission => {
      const card = document.createElement("article");
      card.className = "reward-item";
      const title = document.createElement("b");
      title.textContent = mission.title;
      const description = document.createElement("p");
      description.textContent = mission.description + " (" + mission.progress + "/" + mission.target + ")";
      const reward = document.createElement("small");
      reward.textContent = "+" + mission.coins + " coins · +" + mission.xp + " XP";
      const button = document.createElement("button");
      button.type = "button";
      button.dataset.missionKey = mission.key;
      button.textContent = mission.claimed ? "CLAIMED TODAY" : (mission.can_claim ? "CLAIM REWARD" : "IN PROGRESS");
      button.disabled = !mission.can_claim;
      card.append(title, description, reward, button);
      missions.append(card);
    });

    const achievements = $("achievement-list");
    achievements.replaceChildren();
    (data.achievements || []).forEach(item => {
      const card = document.createElement("article");
      card.className = "reward-item achievement-item" + (item.unlocked ? " unlocked" : "");
      const title = document.createElement("b");
      title.textContent = (item.unlocked ? "🏅 " : "🔒 ") + item.title;
      const description = document.createElement("p");
      description.textContent = item.description;
      const status = document.createElement("small");
      status.textContent = item.unlocked ? "UNLOCKED" : "LOCKED";
      card.append(title, description, status);
      achievements.append(card);
    });
  }

  async function loadRewards() {
    const data = await api("/api/rewards");
    renderRewards(data);
  }

  $("checkin-button").addEventListener("click", async () => {
    $("checkin-button").disabled = true;
    try {
      const result = await api("/api/rewards/checkin", {method:"POST", body:JSON.stringify({})});
      showRewardsMessage("Check-in claimed: +" + result.coins + " coins, +" + result.xp + " XP. Streak: " + result.streak + " day(s).");
      await loadRewards();
    } catch (error) {
      showRewardsMessage(error.message, true);
      await loadRewards().catch(() => {});
    }
  });

  $("mission-list").addEventListener("click", async event => {
    const button = event.target.closest("button[data-mission-key]");
    if (!button) return;
    button.disabled = true;
    try {
      const result = await api("/api/rewards/claim", {method:"POST", body:JSON.stringify({mission_key:button.dataset.missionKey})});
      showRewardsMessage("Mission reward claimed: +" + result.coins + " coins and +" + result.xp + " XP.");
      await loadRewards();
    } catch (error) {
      showRewardsMessage(error.message, true);
      await loadRewards().catch(() => {});
    }
  });

  function showAdminMessage(message, isError = false) {
    const target = $("admin-message");
    target.textContent = message;
    target.classList.remove("hidden");
    target.classList.toggle("is-error", isError);
  }

  function renderAdminStats(stats) {
    const target = $("admin-stats");
    target.replaceChildren();
    [["USERS", stats.total_users], ["BANNED", stats.banned_users], ["ALL REQUESTS", stats.total_requests], ["TODAY", stats.today_requests]].forEach(([label, value]) => {
      const card = document.createElement("div");
      card.className = "admin-stat";
      const number = document.createElement("b");
      number.textContent = value;
      const caption = document.createElement("small");
      caption.textContent = label;
      card.append(number, caption);
      target.append(card);
    });
  }

  function renderAdminRecent(items) {
    const target = $("admin-recent-list");
    target.replaceChildren();
    if (!items.length) {
      target.innerHTML = '<div class="empty-state">No likes activity recorded yet.</div>';
      return;
    }
    items.forEach(item => {
      const row = document.createElement("div");
      row.className = "history-item";
      const left = document.createElement("div");
      const title = document.createElement("b");
      title.textContent = "UID " + item.uid + " · " + item.region;
      const detail = document.createElement("small");
      detail.textContent = (item.username ? "@" + item.username : "Telegram ID " + item.user_id) + " · " + (item.created_at ? new Date(item.created_at).toLocaleString() : "Date unavailable");
      left.append(title, detail);
      const status = document.createElement("span");
      status.className = "history-status";
      status.textContent = item.status || "MOCK";
      row.append(left, status);
      target.append(row);
    });
  }

  let broadcastPreviewText = null;
  let broadcastAudience = 0;
  let broadcastPreviewToken = null;

  async function loadStageFourAdmin() {
    const overview = await api("/api/admin/overview");
    const maintenance = $("maintenance-toggle");
    maintenance.textContent = overview.maintenance ? "TURN MAINTENANCE OFF" : "TURN MAINTENANCE ON";
    maintenance.dataset.enabled = overview.maintenance ? "true" : "false";
    const analytics = await api("/api/admin/analytics");
    const target = $("advanced-analytics");
    target.replaceChildren();
    const summary = document.createElement("p");
    summary.textContent = "Total tracked referrals: " + analytics.referrals;
    target.append(summary);
    (analytics.daily_requests || []).forEach(day => {
      const line = document.createElement("div");
      line.textContent = day.date + " — " + day.requests + " requests";
      target.append(line);
    });
    const broadcasts = await api("/api/admin/broadcast");
    const jobs = $("broadcast-jobs");
    jobs.replaceChildren();
    (broadcasts.jobs || []).forEach(job => {
      const line = document.createElement("div");
      line.className = "history-item";
      line.textContent = "#" + job.id + " · " + job.status.toUpperCase() + " · " + job.sent + "/" + job.total + " sent · " + job.failed + " failed";
      jobs.append(line);
    });
  }

  async function loadAdminOverview() {
    const data = await api("/api/admin/overview");
    renderAdminStats(data.stats);
    renderAdminRecent(data.recent || []);
    await loadStageFourAdmin();
  }

  $("maintenance-toggle").addEventListener("click", async () => {
    try {
      const enabled = $("maintenance-toggle").dataset.enabled !== "true";
      const result = await api("/api/admin/maintenance", {method:"POST", body:JSON.stringify({enabled})});
      $("maintenance-toggle").dataset.enabled = result.maintenance ? "true" : "false";
      $("maintenance-toggle").textContent = result.maintenance ? "TURN MAINTENANCE OFF" : "TURN MAINTENANCE ON";
      showAdminMessage(result.maintenance ? "Maintenance mode enabled. Admins retain access." : "Maintenance mode disabled.");
    } catch (error) { showAdminMessage(error.message, true); }
  });

  $("broadcast-preview").addEventListener("click", async () => {
    try {
      const message = $("broadcast-message").value.trim();
      const result = await api("/api/admin/broadcast", {method:"POST", body:JSON.stringify({action:"preview",message})});
      broadcastPreviewText = message;
      broadcastAudience = result.audience;
      broadcastPreviewToken = result.preview_token;
      $("broadcast-preview-result").textContent = "Preview ready: this message will be sent to " + result.audience + " non-banned users. Sending cannot be undone.";
      $("broadcast-preview-result").classList.remove("hidden");
      $("broadcast-send").disabled = false;
    } catch (error) { showAdminMessage(error.message, true); }
  });

  $("broadcast-send").addEventListener("click", async () => {
    const message = $("broadcast-message").value.trim();
    if (!broadcastPreviewText || message !== broadcastPreviewText) {
      showAdminMessage("Create a new preview after editing the message.", true);
      $("broadcast-send").disabled = true;
      return;
    }
    if (!window.confirm("Send this message to " + broadcastAudience + " users? This cannot be undone.")) return;
    try {
      const result = await api("/api/admin/broadcast", {method:"POST", body:JSON.stringify({action:"send",confirm:true,message,preview_token:broadcastPreviewToken})});
      showAdminMessage("Broadcast queued as job #" + result.job_id + ". Delivery progress will appear below.");
      broadcastPreviewText = null;
      broadcastPreviewToken = null;
      $("broadcast-send").disabled = true;
      await loadStageFourAdmin();
    } catch (error) { showAdminMessage(error.message, true); }
  });

  function renderAdminUsers(items) {
    const target = $("admin-user-list");
    target.replaceChildren();
    if (!items.length) {
      target.innerHTML = '<div class="empty-state">No matching users found.</div>';
      return;
    }
    items.forEach(user => {
      const card = document.createElement("article");
      card.className = "admin-user";
      const top = document.createElement("div");
      top.className = "admin-user-top";
      const identity = document.createElement("div");
      const name = document.createElement("b");
      name.textContent = user.first_name || (user.username ? "@" + user.username : "Telegram player");
      const meta = document.createElement("small");
      meta.textContent = "ID " + user.id + (user.username ? " · @" + user.username : "");
      identity.append(name, meta);
      const status = document.createElement("span");
      status.className = user.is_banned ? "admin-status banned" : "admin-status";
      status.textContent = user.is_banned ? "BANNED" : "ACTIVE";
      top.append(identity, status);
      const details = document.createElement("div");
      details.className = "admin-user-details";
      details.textContent = user.total_requests + " requests · " + user.used_today + "/" + user.effective_limit + " used today · " + (user.daily_limit === null ? "Global limit" : "Custom limit");
      const actions = document.createElement("div");
      actions.className = "admin-actions";
      const toggle = document.createElement("button");
      toggle.type = "button";
      toggle.textContent = user.is_banned ? "UNBAN" : "BAN";
      toggle.addEventListener("click", () => updateAdminUser(user.id, user.is_banned ? "unban" : "ban"));
      const limitInput = document.createElement("input");
      limitInput.type = "number";
      limitInput.min = "0";
      limitInput.max = "1000";
      limitInput.inputMode = "numeric";
      limitInput.placeholder = "Limit";
      limitInput.setAttribute("aria-label", "Daily limit for user " + user.id);
      const setLimit = document.createElement("button");
      setLimit.type = "button";
      setLimit.textContent = "SET LIMIT";
      setLimit.addEventListener("click", () => {
        if (limitInput.value === "") { showAdminMessage("Enter a daily limit from 0 to 1000.", true); return; }
        updateAdminUser(user.id, "set_limit", Number(limitInput.value));
      });
      const reset = document.createElement("button");
      reset.type = "button";
      reset.textContent = "DEFAULT";
      reset.addEventListener("click", () => updateAdminUser(user.id, "reset_limit"));
      actions.append(toggle, limitInput, setLimit, reset);
      card.append(top, details, actions);
      target.append(card);
    });
  }

  async function searchAdminUsers() {
    const query = $("admin-search-input").value.trim();
    const data = await api("/api/admin/users?q=" + encodeURIComponent(query));
    renderAdminUsers(data.items || []);
  }

  async function updateAdminUser(userId, action, limit) {
    try {
      const payload = { action };
      if (typeof limit === "number") payload.limit = limit;
      await api("/api/admin/users/" + userId, { method: "POST", body: JSON.stringify(payload) });
      showAdminMessage("User account updated successfully.");
      await searchAdminUsers();
      await loadAdminOverview();
    } catch (error) {
      showAdminMessage(error.message, true);
    }
  }

  $("admin-search-btn").addEventListener("click", async () => {
    try { await searchAdminUsers(); }
    catch (error) { showAdminMessage(error.message, true); }
  });
  $("admin-search-input").addEventListener("keydown", async event => {
    if (event.key === "Enter") {
      event.preventDefault();
      try { await searchAdminUsers(); }
      catch (error) { showAdminMessage(error.message, true); }
    }
  });

  $("referral-copy").addEventListener("click", async () => {
    const link = $("referral-copy").dataset.link;
    if (!link) return;
    try {
      await navigator.clipboard.writeText(link);
      $("referral-copy").textContent = "LINK COPIED";
    } catch (_) {
      $("referral-copy").textContent = link;
    }
  });

  async function loadReferralInfo() {
    try {
      const data = await api("/api/referrals");
      $("referral-count").textContent = "Successful referrals: " + data.count;
      if (data.link) {
        $("referral-copy").dataset.link = data.link;
        $("referral-copy").textContent = "COPY INVITE LINK";
        $("referral-copy").disabled = false;
      } else {
        $("referral-copy").textContent = "LINK UNAVAILABLE";
      }
    } catch (_) {
      $("referral-copy").textContent = "LINK UNAVAILABLE";
    }
  }

  const splashStartedAt = Date.now();
  async function finishSplash() {
    const image = $("loading-state").querySelector("img");
    if (image && !image.complete) {
      await Promise.race([
        new Promise(resolve => image.addEventListener("load", resolve, {once:true})),
        new Promise(resolve => image.addEventListener("error", resolve, {once:true})),
        new Promise(resolve => setTimeout(resolve, 2500))
      ]);
    }
    const remaining = Math.max(0, 1800 - (Date.now() - splashStartedAt));
    if (remaining) await new Promise(resolve => setTimeout(resolve, remaining));
    document.body.classList.remove("is-loading");
    $("loading-state").classList.add("hidden");
  }

  async function boot() {
    if (!tg || !initData) {
      showAuth("Open this Mini App from the Free Fire bot chat in Telegram. Direct browser access is not authenticated.");
      return;
    }
    try {
      const user = await api("/api/me");
      updateDashboard(user);
      loadReferralInfo();
      if (user.is_admin) $("admin-nav").classList.remove("hidden");
      await finishSplash();
      $("home-view").classList.remove("hidden");
      if (user.is_admin && location.pathname === "/app/community/management") $("admin-nav").click();
      renderHistory(user.recent_requests || []);
      if (tg && tg.MainButton) tg.MainButton.hide();
    } catch (error) {
      showAuth(error.message);
    }
  }
  boot();
})();