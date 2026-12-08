
(() => {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const views = new Set(["home", "store", "free", "rewards", "orders", "profile", "community", "admin"]);
  const state = { catalog: null, user: null, tg: null, initData: "", category: "all", view: document.body.dataset.startView };
  const labels = {
    awaiting_payment: "Awaiting payment", pending: "Pending", paid: "Payment verified",
    points: "Points reserved", refund_pending: "Refund pending", refunded: "Refunded",
    not_started: "Awaiting payment", processing: "Processing", delivered: "Delivered",
    failed: "Failed", cancelled: "Cancelled", expired: "Expired", approved: "Approved",
    rejected: "Rejected", successful: "Successful", invalid_uid: "Invalid UID", unverified: "Unverified",
    provider_limit: "Provider limit", development_mock: "Development test", MOCK: "Archived demo",
  };

  function el(tag, className, ...children) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    node.append(...children.filter((child) => child !== null && child !== undefined));
    return node;
  }

  function btn(text, action, className = "secondary", disabled = false) {
    const node = el("button", className, text);
    node.type = "button";
    node.disabled = disabled;
    if (action) node.addEventListener("click", () => action(node));
    return node;
  }

  function link(text, url, className = "secondary") {
    const node = el("a", className, text);
    node.href = url;
    return node;
  }

  function image(src, className = "") {
    const img = el("img", className);
    img.alt = "";
    img.loading = "lazy";
    img.decoding = "async";
    img.src = src;
    return img;
  }

  function badge(status, label) {
    return el("span", "tag " + status, label || labels[status] || status);
  }

  function taka(minor) {
    return "৳" + (minor / 100).toLocaleString("en-BD", { maximumFractionDigits: 2 });
  }

  function when(at) {
    return at ? new Date(at).toLocaleString() : "—";
  }

  function title(text, action) {
    return el("div", "section-title", el("h2", "", text), action);
  }

  function details(values) {
    const list = el("dl", "details");
    for (const [key, value] of values) {
      if (value !== null && value !== undefined && value !== "") {
        list.append(el("dt", "", key), el("dd", "", String(value)));
      }
    }
    return list;
  }

  function field(text, control) {
    return el("label", "", text, control);
  }

  function input(name, type = "text", value = "") {
    const control = el("input");
    control.name = name;
    control.type = type;
    control.value = value ?? "";
    return control;
  }

  function select(values, chosen) {
    const control = el("select");
    for (const [value, label] of values) {
      const opt = el("option", "", label);
      opt.value = value;
      control.append(opt);
    }
    control.value = chosen ?? values[0]?.[0] ?? "";
    return control;
  }

  function empty(text) {
    return el("p", "empty", text);
  }

  function line(titleText, subtitle, end, action) {
    const left = el("span", "", el("strong", "", titleText), subtitle ? el("small", "", subtitle) : null);
    return action ? btn(el("span", "line-contents", left, end || ""), action, "line action-line")
      : el("div", "line", left, end);
  }

  function setNotice(text, error = false) {
    const notice = $("notice");
    notice.replaceChildren(text || "");
    notice.hidden = !text;
    notice.classList.toggle("error", error);
    return notice;
  }

  async function api(path, options = {}) {
    const { timeout = 12000, body, ...rest } = options;
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeout);
    try {
      const headers = { "X-Telegram-Init-Data": state.initData, ...rest.headers };
      if (body && !(body instanceof FormData)) headers["Content-Type"] = "application/json";
      const response = await fetch(path, {
        ...rest, headers, signal: controller.signal, cache: "no-store",
        body: body instanceof FormData ? body : body ? JSON.stringify(body) : undefined,
      });
      if (response.ok && response.headers.get("Content-Type")?.startsWith("image/")) return response.blob();
      const data = await response.json().catch(() => ({}));
      if (!response.ok) {
        const error = new Error(data.error || "The service could not complete the request.");
        error.data = data;
        error.status = response.status;
        throw error;
      }
      return data;
    } catch (error) {
      if (error.name === "AbortError") throw new Error("The request timed out. Check its status before retrying.");
      throw error;
    } finally {
      clearTimeout(timer);
    }
  }

  const post = (path, body = {}, timeout) => api(path, { method: "POST", body, timeout });
  const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  const uid = () => crypto.randomUUID();

  function openSheet(heading, ...children) {
    $("sheet-title").textContent = heading;
    $("sheet-body").replaceChildren(...children);
    if (!$("sheet").open) $("sheet").showModal();
  }

  $("close-sheet").addEventListener("click", () => $("sheet").close());

  async function run(button, action, errorNode) {
    button.disabled = true;
    errorNode.textContent = "";
    try {
      return await action();
    } catch (error) {
      errorNode.textContent = error.message;
    } finally {
      button.disabled = false;
    }
  }

  function signInPrompt() {
    return el("div", "panel", el("p", "empty", "Open Fire Arena from the Telegram bot to continue."),
      link("Open the Telegram bot", $("telegram-entry").href));
  }

  function categoryIcon(category, className) {
    return image("/static/mark-" + category + ".webp", className);
  }

  function product(item, points = false) {
    const zone = el("div", "product-image");
    zone.append(item.image ? image(item.image) : categoryIcon(item.category, "symbol"));
    if (item.discount_minor && !points) zone.append(badge("sale", "Offer"));
    const price = points ? item.point_cost + " points" : taka(item.discount_minor || item.price_minor);
    const tag = points ? null : badge(item.available ? "available" : "unavailable", item.available ? "Available" : "Unavailable");
    const body = el("div", "product-body", el("h3", "", item.name), tag,
      el("p", "price", price, item.discount_minor && !points ? el("s", "former-price", taka(item.price_minor)) : null));
    if (!points && item.available) body.append(el("small", "", item.stars + " Stars at checkout"));
    if (!item.name.includes(item.quantity.toLocaleString("en-BD")) && !item.name.includes(String(item.quantity)) && item.quantity > 1) {
      body.append(el("small", "", item.quantity.toLocaleString("en-BD") + " units"));
    }
    if (item.delivery_estimate) body.append(el("small", "", item.delivery_estimate));
    if (item.benefits) body.append(el("small", "", item.benefits));
    if (item.validity_days) body.append(el("small", "", item.validity_days + " days"));
    if (item.available || points) body.append(btn(points ? "Redeem" : "Buy package", () => orderForm(item, points), "primary"));
    else body.append(btn("Unavailable", null, "secondary", true));
    return el("article", "product", zone, body);
  }

  function renderCatalog() {
    const { categories, banners, products, regions, free_likes } = state.catalog;
    const orderedCategories = ["diamonds", "likes", "weekly", "monthly"].map((key) => [key, categories[key]]);
    $("home-categories").replaceChildren(...orderedCategories.map(([key, label]) =>
      btn(el("span", "category-label", categoryIcon(key, "category-image"), label), () => go("store", key), "category")));
    $("featured").replaceChildren(...products.filter((item) => item.featured).slice(0, 6).map((item) => product(item)));
    if (!$("featured").children.length) $("featured").append(empty("No featured packages."));
    $("promotions").replaceChildren(...banners.map((banner) => {
      const label = el("span", "", banner.title);
      if (!banner.category) return el("div", "promo", image(banner.image), label);
      return btn(el("div", "", image(banner.image), label), () => go("store", banner.category), "promo");
    }));
    $("promotion-window").hidden = !banners.length;
    const choices = free_likes.available ? free_likes.regions : Object.keys(regions);
    $("free-regions").replaceChildren(...choices.map((region) => {
      const option = el("option", "", regions[region]);
      option.value = region;
      return option;
    }));
    let availability = "Supplier unavailable";
    if (free_likes.paused) availability = "Paused by an administrator";
    else if (free_likes.test_only) availability = "Development only · No real likes";
    else if (free_likes.available) availability = "Available for listed regions";
    $("free-availability").textContent = availability;
    $("free-submit").disabled = !free_likes.available || !state.user || !state.user.remaining_today || state.user.maintenance;
    storeProducts();
  }

  function storeProducts() {
    if (!state.catalog) return;
    const { categories, products } = state.catalog;
    $("store-filters").replaceChildren(...Object.entries({ all: "All", ...categories }).map(([key, name]) => {
      const button = btn(name, () => { state.category = key; storeProducts(); }, "");
      button.setAttribute("aria-pressed", String(key === state.category));
      return button;
    }));
    const items = products.filter((item) => state.category === "all" || state.category === item.category);
    $("store-products").replaceChildren(...items.map((item) => product(item)));
    if (!items.length || state.category === "likes") {
      $("store-products").append(empty(items.length ? "More packages coming soon." : "No packages available in this category."));
    }
  }

  function showUser(user) {
    state.user = user;
    if (!user) return;
    const name = user.first_name || user.username || "Player";
    $("top-avatar").textContent = Array.from(name).slice(0, 2).join("").toUpperCase();
    $("admin-link").hidden = !user.is_admin;
    $("free-quota").textContent = user.remaining_today + " / " + user.daily_limit;
    if (user.support) {
      $("support").href = user.support;
      $("support").target = "_blank";
      $("support").rel = "noopener noreferrer";
    }
  }

  function likesRows(items) {
    const target = $("likes-history");
    target.replaceChildren(...items.map((item) =>
      line(item.region + " · " + item.uid, (item.player_name || item.message) + " · " + when(item.created_at), badge(item.status))));
    if (!items.length) target.append(empty("No free likes requests yet."));
  }

  async function loadFree() {
    if (!state.user) {
      $("likes-history").replaceChildren(signInPrompt());
      return;
    }
    const data = await api("/api/like/requests");
    likesRows(data.items);
  }

  $("free-form").addEventListener("submit", (event) => {
    event.preventDefault();
    const form = new FormData(event.target);
    const payload = { uid: form.get("uid").trim(), region: form.get("region"), request_id: uid() };
    const message = el("p", "field-error");
    openSheet("Review free request",
      details([["Free Fire UID", payload.uid], ["Region", state.catalog.regions[payload.region]],
        ["Cost", "Free"], ["Requests remaining", state.user.remaining_today]]),
      btn("Send free request", (button) => run(button, async () => {
        button.textContent = "Processing…";
        try {
          const result = await post("/api/like", payload, 25000);
          state.user.remaining_today = result.remaining_today;
          $("free-quota").textContent = result.remaining_today + " / " + state.user.daily_limit;
          $("free-submit").disabled = result.remaining_today < 1;
          $("sheet").close();
          $("free-result").replaceChildren(line(result.message, result.player_name, badge(result.status)),
            details([["Likes before", result.likes_before], ["Likes after", result.likes_after],
              ["Likes added", result.likes_added]]));
          await loadFree();
        } finally {
          button.textContent = "Send free request";
        }
      }, message), "primary"), message);
  });

  function orderForm(item, points) {
    if (!state.user) return openSheet("Sign in to continue", signInPrompt());
    const regionList = item.regions.map((region) => [region, state.catalog.regions[region]]);
    const region = select(regionList);
    const player = input("uid");
    player.required = true;
    player.inputMode = "numeric";
    player.maxLength = 20;
    player.pattern = "[0-9]{5,20}";
    player.placeholder = "Enter your Free Fire UID";
    const review = el("button", "primary", points ? "Review redemption" : "Review order");
    const form = el("form", "form", field("Free Fire UID", player), field("Region", region), review);
    openSheet(item.name, form);
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      const payload = { product_id: item.id, request_id: uid(), region: region.value, uid: player.value.trim() };
      if (points) payload.point_cost = item.point_cost;
      else Object.assign(payload, { stars: item.stars, amount_minor: item.discount_minor || item.price_minor });
      const error = el("p", "field-error");
      const terms = input("accept_terms", "checkbox");
      const confirmation = el("div", "buttons",
        btn(points ? "Redeem points" : "Create order and pay", (button) => run(button, async () => {
          if (!points && !terms.checked) throw new Error("Accept the store terms before continuing.");
          const order = await post(points ? "/api/store/redeem" : "/api/store/orders",
            points ? payload : { ...payload, accept_terms: true });
          await go("orders");
          orderSheet(order);
          if (!points) {
            try { await pay(order, error); }
            catch (failure) { setNotice(failure.message + " The order is saved in Orders.", true); }
          }
        }, error), "primary"),
        btn("Edit player", () => openSheet(item.name, form)));
      openSheet("Review " + (points ? "redemption" : "order"),
        details([["Package", item.name], ["UID", payload.uid], ["Region", state.catalog.regions[region.value]],
          ["Price (BDT)", points ? null : taka(payload.amount_minor)],
          ["Payment", points ? payload.point_cost + " points" : payload.stars + " Telegram Stars"],
          ["Delivery estimate", item.delivery_estimate], ["Membership", item.validity_days ? item.validity_days + " days" : null]]),
        points ? null : el("label", "terms-choice", terms, "I accept the ", link("store terms", "/app/terms"), "."), confirmation, error);
    });
  }

  async function pay(order, message) {
    if (!state.tg?.openInvoice) throw new Error("Open Fire Arena inside Telegram to pay with Stars.");
    const { link: invoice } = await post("/api/store/orders/" + order.id + "/invoice");
    try {
      state.tg.openInvoice(invoice, async (status) => {
        if (status === "paid" || status === "pending") {
          setNotice("Waiting for verified payment from Telegram.");
          try {
            for (let attempt = 0; attempt < 5; attempt += 1) {
              const updated = await api("/api/store/orders/" + order.id);
              if (updated.payment_status === "paid") {
                state.tg?.HapticFeedback?.notificationOccurred("success");
                setNotice("Payment verified. Check Orders for delivery progress.");
                orderSheet(updated);
                await loadOrders();
                return;
              }
              await wait(1400);
            }
            setNotice("Payment verification is pending. Check this order again shortly.");
          } catch (error) {
            setNotice(error.message, true);
          }
        } else {
          setNotice(status === "failed" ? "Telegram could not complete the checkout." : "Checkout closed. Your order is in Orders.");
          await loadOrders().catch(() => {});
        }
      });
    } catch (error) {
      message.textContent = error.message;
      setNotice("The order is saved. Open it from Orders to try again.");
    }
  }

  function orderSheet(order) {
    const error = el("p", "field-error");
    const actions = el("div", "buttons",
      btn("Refresh status", (button) => run(button, async () => {
        orderSheet(await api("/api/store/orders/" + order.id));
      }, error)));
    if (order.payment_status === "awaiting_payment") {
      actions.prepend(btn("Pay " + order.stars + " Stars", (button) => run(button, () => pay(order, error), error), "primary"));
      actions.append(btn("Cancel order", (button) => run(button, async () => {
        orderSheet(await post("/api/store/orders/" + order.id + "/cancel"));
        await loadOrders();
      }, error)));
    }
    openSheet(order.name, details([
      ["Order ID", order.id], ["Free Fire UID", order.uid], ["Region", order.region],
      ["Payment", labels[order.payment_status] || order.payment_status],
      ["Fulfillment", order.fulfillment_status === "not_started" ? null : labels[order.fulfillment_status]],
      ["Total", order.kind === "redemption" ? order.point_cost + " points" : order.stars + " Stars"],
      ["Placed", when(order.created_at)], ["Delivered", order.delivered_at ? when(order.delivered_at) : null],
      ["Membership activated", order.activated_at ? when(order.activated_at) : null],
      ["Membership expiry", order.membership_expires_at ? when(order.membership_expires_at) : null],
    ]), actions, error);
  }

  async function loadOrders() {
    if (!state.user) {
      $("orders-content").replaceChildren(signInPrompt());
      $("recent-orders").replaceChildren(empty("Sign in to see your orders."));
      return;
    }
    const { items } = await api("/api/store/orders");
    const toLine = (order) => line(order.name, when(order.created_at) + " · " + order.region,
      el("span", "order-statuses", badge(order.payment_status),
        order.fulfillment_status !== "not_started" ? badge(order.fulfillment_status) : null), () => orderSheet(order));
    $("orders-content").replaceChildren(...items.map(toLine));
    $("recent-orders").replaceChildren(...items.slice(0, 3).map(toLine));
    if (!items.length) {
      $("orders-content").append(empty("No orders yet."));
      $("recent-orders").append(empty("No recent orders."));
    }
  }

  let adScript;
  async function watchAd(button, feedback) {
    await run(button, async () => {
      const ticket = await post("/api/store/ads/session");
      if (!adScript) {
        adScript = new Promise((resolve, reject) => {
          const script = el("script");
          script.src = ticket.sdk_url;
          script.dataset.zone = ticket.zone;
          script.dataset.sdk = "show_" + ticket.zone;
          script.onload = resolve;
          script.onerror = () => {
            script.remove();
            adScript = null;
            reject(new Error("The ad network could not load."));
          };
          document.head.append(script);
        });
      }
      await adScript;
      const show = window["show_" + ticket.zone];
      if (typeof show !== "function") throw new Error("The ad network is unavailable.");
      await show({ ymid: ticket.ymid, requestVar: ticket.placement });
      feedback.textContent = "Waiting for the ad network to verify this view.";
      for (let attempt = 0; attempt < 4; attempt += 1) {
        await wait(1300);
        const status = await api("/api/store/rewards");
        if (status.ads.verified_today > Number(button.dataset.verified)) {
          state.tg?.HapticFeedback?.notificationOccurred("success");
          setNotice("Verified ad reward added to your wallet.");
          renderRewards(status);
          return;
        }
      }
      feedback.textContent = "Verification is pending. Reopen Rewards to check your balance.";
    }, feedback);
  }

  async function upload(control, path, privateImage = false) {
    if (!control.files?.length) return null;
    const data = new FormData();
    data.set("image", control.files[0]);
    if (privateImage) data.set("visibility", "private");
    return post(path, data);
  }

  function renderRewards(data) {
    $("top-points").textContent = data.balance;
    const summary = el("div", "split", ...[
      ["Available points", data.balance], ["Total earned", data.earned],
      ["Points spent", data.spent], ["Task and referral earnings", data.task_points + data.referral_points],
    ].map(([label, value]) => el("div", "panel", el("p", "metric-label", label), el("strong", "metric", String(value)))));
    const feedback = el("p", "field-error");
    const watch = btn("Watch rewarded ad", (button) => watchAd(button, feedback), "primary",
      !data.ads.available || !data.ads.remaining_today || state.user.maintenance);
    watch.dataset.verified = data.ads.verified_today;
    const ads = el("div", "panel form", el("h3", "", "Daily rewarded ads"),
      el("p", "muted", data.ads.verified_today + " verified today · " + data.ads.remaining_today + " remaining · 1 point per verified view"),
      data.ads.available ? watch : el("p", "", "Rewarded ads are currently unavailable."), feedback);
    const tasks = el("div");
    for (const task of data.tasks) {
      const claim = data.claims[task.id];
      const status = el("p", "field-error");
      const evidence = input("image", "file");
      evidence.accept = "image/png,image/jpeg,image/webp";
      const ctl = btn(task.kind === "manual" ? "Submit proof" : "Verify membership", (button) =>
        run(button, async () => {
          if (task.kind === "manual" && !evidence.files.length) throw new Error("Choose a screenshot.");
          const proof = task.kind === "manual" ? await upload(evidence, "/api/store/proof") : null;
          await post("/api/store/tasks/" + task.id + "/claim", proof ? { evidence_id: proof.id } : {});
          await loadRewards();
        }, status), "primary", state.user.maintenance);
      const taskLink = task.link ? link("Open task link", task.link) : null;
      if (taskLink) { taskLink.target = "_blank"; taskLink.rel = "noopener noreferrer"; }
      tasks.append(el("article", "panel form", task.image ? image(task.image, "proof-preview") : null,
        el("h3", "", task.title), el("p", "", task.description),
        el("small", "", task.points + " points" + (task.ends_at ? " · Ends " + when(task.ends_at) : "")
          + (task.verified_buyer_only ? " · Delivered purchase required" : "")),
        taskLink, !claim && task.kind === "manual" ? field("Proof screenshot", evidence) : null,
        claim ? badge(claim) : ctl, status));
    }
    const packages = data.packages.length ? el("div", "product-grid", ...data.packages.map((item) => product(item, true)))
      : empty("Diamond redemption is currently unavailable.");
    const ledger = el("div", "line-list", ...data.ledger.map((entry) =>
      line(entry.reason, when(entry.at), badge(entry.amount > 0 ? "successful" : "spent", (entry.amount > 0 ? "+" : "") + entry.amount + " pts"))));
    if (!data.ledger.length) ledger.append(empty("No point transactions yet."));
    $("reward-content").replaceChildren(summary, ads, title("Redeem for diamonds"),
      el("p", "empty", data.rate + " points = 1 diamond · Up to " + data.daily_diamonds + " diamonds per UTC day"),
      packages, title("Diamond redemption history"),
      data.redemptions.length ? el("div", "line-list", ...data.redemptions.map((order) =>
        line(order.name, when(order.created_at), badge(order.fulfillment_status), () => orderSheet(order))))
        : empty("No diamond redemptions yet."),
      title("Promotional tasks"), data.tasks.length ? tasks : empty("No active tasks."),
      title("Transaction history"), ledger);
  }

  async function loadRewards() {
    if (!state.user) {
      $("reward-content").replaceChildren(signInPrompt());
      return;
    }
    renderRewards(await api("/api/store/rewards"));
  }

  async function loadProfile() {
    if (!state.user) {
      $("profile-content").replaceChildren(signInPrompt());
      return;
    }
    const user = state.user;
    const [referrals, rewards] = await Promise.all([api("/api/referrals"), api("/api/store/rewards")]);
    const output = el("p", "field-error");
    const copy = btn("Copy invite link", (button) => run(button, async () => {
      await navigator.clipboard.writeText(referrals.link);
      button.textContent = "Invite link copied";
    }, output), "primary", !referrals.link);
    $("profile-content").replaceChildren(
      el("div", "panel", el("h3", "", user.first_name || "Player"),
        details([["Telegram", user.username ? "@" + user.username : null], ["Telegram ID", user.id],
          ["Free likes remaining", user.remaining_today + " / " + user.daily_limit]])),
      el("div", "panel form", el("h3", "", "Referral rewards"),
        el("p", "muted", rewards.referral_reward + " points per eligible referral. "
          + (rewards.referral_requires_delivery ? "A new player qualifies after their first paid order is delivered."
            : "An administrator reviews new referrals.")),
        details([["Players invited", referrals.count], ["Eligible referrals", rewards.eligible_referrals],
          ["Points earned", rewards.referral_points]]), copy,
        referrals.link ? link(referrals.link, referrals.link, "link-row") : null, output));
  }

  async function loadCommunity() {
    const panel = $("community-content");
    if (!state.user) {
      panel.replaceChildren(signInPrompt());
      return;
    }
    const [rewards, history, leaderboard] = await Promise.all([
      api("/api/rewards"), api("/api/history"), api("/api/leaderboard"),
    ]);
    const { wallet, checkin, missions, achievements } = rewards;
    const summary = el("div", "split", ...[
      ["Community coins", wallet.coins], ["XP", wallet.xp],
      ["Level", wallet.level], ["Day streak", wallet.current_streak],
    ].map(([label, value]) => el("div", "panel", el("p", "metric-label", label), el("strong", "metric", String(value)))));
    const status = el("p", "field-error");
    const claim = (path, payload) => (button) => run(button, async () => {
      await post(path, payload);
      await loadCommunity();
    }, status);
    const checkinPanel = el("div", "panel form", el("h3", "", "Daily check-in"),
      btn(checkin.available ? "Claim today's check-in" : "Claimed today",
        claim("/api/rewards/checkin", {}), "primary", !checkin.available || state.user.maintenance), status);
    const missionRows = missions.map((mission) => line(mission.title,
      mission.description + " " + mission.progress + "/" + mission.target,
      mission.can_claim ? btn("Claim XP", claim("/api/rewards/claim", { mission_key: mission.key }),
        "secondary", state.user.maintenance)
        : badge(mission.claimed ? "approved" : "pending", mission.claimed ? "Claimed" : "In progress")));
    const archive = history.items.map((item) => line(item.region + " · " + item.uid,
      (item.player_name || item.message) + " · " + when(item.created_at), badge(item.status)));
    const ranking = leaderboard.items.map((item) =>
      line("#" + item.rank + " " + item.name + (item.is_you ? " (you)" : ""), item.requests + " requests"));
    panel.replaceChildren(
      summary, el("p", "empty", "Community coins and XP are separate from redeemable points."),
      checkinPanel, title("Daily missions"), el("div", "line-list", ...missionRows),
      title("Achievements"), el("div", "line-list", ...achievements.map((item) => line(item.title,
        item.description, badge(item.unlocked ? "approved" : "unavailable", item.unlocked ? "Unlocked" : "Locked")))),
      title("Activity archive"), el("div", "line-list", ...(archive.length ? archive : [empty("No likes requests yet.")])),
      title("Leaderboard"), el("div", "line-list", ...(ranking.length ? ranking : [empty("No ranked activity yet.")])));
  }

  function viewFromLocation() {
    const view = location.hash.slice(1);
    return views.has(view) ? view : document.body.dataset.startView;
  }

  function launchData() {
    return new URLSearchParams(location.hash.slice(1)).get("tgWebAppData");
  }

  async function go(view, category) {
    if (!views.has(view) || (view === "admin" && !state.user?.is_admin)) view = "home";
    if (category) state.category = category;
    const changed = state.view !== view;
    state.view = view;
    for (const name of views) $("view-" + name).hidden = name !== view;
    document.querySelectorAll(".dock button").forEach((button) => {
      if (button.dataset.go === view) button.setAttribute("aria-current", "page");
      else button.removeAttribute("aria-current");
    });
    if (!launchData() && location.hash !== "#" + view) history.replaceState(null, "", "#" + view);
    if (changed) { window.scrollTo(0, 0); $("content").focus({ preventScroll: true }); }
    const render = { home: loadOrders, free: loadFree, store: storeProducts, orders: loadOrders, rewards: loadRewards,
      profile: loadProfile, community: loadCommunity, admin: () => window.ArenaAdmin?.render() }[view];
    try {
      await render?.();
    } catch (error) {
      setNotice(error.message, true);
    }
  }

  document.querySelectorAll("[data-go]").forEach((control) => {
    control.addEventListener("click", (event) => {
      if (control instanceof HTMLAnchorElement) {
        if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
        event.preventDefault();
      }
      go(control.dataset.go, control.dataset.category);
    });
  });
  window.addEventListener("hashchange", () => go(viewFromLocation()));

  function telegram() {
    const tg = window.Telegram?.WebApp;
    if (!tg) return null;
    try {
      tg.ready();
      if (tg.initData) tg.expand();
    } catch (_) { /* Some Telegram clients do not implement expand. */ }
    return tg;
  }

  async function signIn() {
    state.tg = telegram();
    state.initData = state.tg?.initData || launchData() || "";
    if (!state.initData) return;
    try {
      showUser(await api("/api/me", { timeout: 5000 }));
      if (state.user.maintenance) setNotice("Maintenance is active. New requests and purchases are paused.");
      else setNotice("");
    } catch (error) {
      const notice = setNotice(error.message, true);
      for (const channel of error.data?.channels || []) {
        if (/^@[A-Za-z][A-Za-z0-9_]{4,31}$/.test(channel)) {
          const join = link("Join " + channel, "https://t.me/" + channel.slice(1));
          join.target = "_blank";
          join.rel = "noopener noreferrer";
          notice.append(join);
        }
      }
      if (error.data?.membership_required) notice.append(btn("Verify membership", async () => {
        await signIn();
        if (state.catalog) renderCatalog();
        await go(state.view);
      }));
    }
  }

  async function boot() {
    $("featured").append(el("div", "skeleton"));
    const catalog = api("/api/store/catalog", { timeout: 5000 }).then((data) => {
      state.catalog = data;
      renderCatalog();
    });
    if (!window.Telegram?.WebApp) {
      const script = document.querySelector('script[src^="https://telegram.org/"]');
      await Promise.race([new Promise((done) => {
        script?.addEventListener("load", done, { once: true });
        script?.addEventListener("error", done, { once: true });
      }), wait(1900)]);
    }
    const result = await Promise.allSettled([catalog, signIn()]);
    if (result[0].status === "rejected") {
      $("featured").replaceChildren(empty("The catalog could not load."));
      setNotice(result[0].reason.message, true).append(btn("Reload", () => location.reload()));
    } else {
      renderCatalog();
    }
    document.dispatchEvent(new Event("arena:ready"));
    await go(viewFromLocation());
    if (state.user) api("/api/store/rewards").then((data) => { $("top-points").textContent = data.balance; }).catch(() => {});
  }

  window.Arena = { $, state, el, btn, link, badge, line, field, input, select, details, empty, title,
    taka, when, openSheet, api, post, run, upload, uid };
  window.addEventListener("DOMContentLoaded", () => { boot().catch((error) => setNotice(error.message, true)); }, { once: true });
})();
