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
    const response = await fetch(path, {
      ...options,
      headers: {
        "Content-Type": "application/json",
        "X-Telegram-Init-Data": initData,
        ...(options.headers || {})
      }
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.error || "Request failed. Please try again.");
    return data;
  }

  function showAuth(message) {
    $("loading-state").classList.add("hidden");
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
  }

  function renderHistory(items) {
    const target = $("history-list");
    if (!items.length) {
      target.innerHTML = '<div class="empty-state">No requests yet. Your demo activity will appear here.</div>';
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
      target.innerHTML = '<div class="empty-state">No demo activity yet. Submit a request to appear here.</div>';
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
      ["home", "history", "profile"].forEach(name => $(name + "-view").classList.toggle("hidden", name !== view));
      $("error-message").classList.add("hidden");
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

  async function boot() {
    if (!tg || !initData) {
      showAuth("Open this Mini App from the Free Fire bot chat in Telegram. Direct browser access is not authenticated.");
      return;
    }
    try {
      const user = await api("/api/me");
      updateDashboard(user);
      $("loading-state").classList.add("hidden");
      $("home-view").classList.remove("hidden");
      renderHistory(user.recent_requests || []);
      if (tg && tg.MainButton) tg.MainButton.hide();
    } catch (error) {
      showAuth(error.message);
    }
  }
  boot();
})();