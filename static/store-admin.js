
(() => {
  "use strict";
  const A = window.Arena;
  const { $, state, el, btn, link, badge, line, field, input, select, details, empty,
    title, when, openSheet, api, post, run, upload, uid } = A;
  const base = "/api/admin/store/";
  let currentTab = "summary";

  const fieldSchemas = {
    products: [
      ["name", "Package name", "text", true], ["category", "Category", "category", true],
      ["quantity", "Quantity", "number", true], ["price_minor", "BDT price (taka)", "money", true],
      ["discount_minor", "Sale price (taka)", "money"], ["cost_minor", "Supplier cost (taka)", "money"],
      ["stars", "Stars charged", "number"], ["sku", "Supplier SKU", "text"], ["regions", "Regions", "regions"],
      ["benefits", "Benefits", "textarea"], ["validity_days", "Membership days", "number"],
      ["delivery_estimate", "Delivery estimate", "text"], ["image_id", "Product image", "file"],
      ["position", "Sort order", "number"], ["enabled", "Enabled", "checkbox"], ["featured", "Featured", "checkbox"],
    ],
    banners: [
      ["title", "Banner title", "text", true], ["category", "Link to category", "category"],
      ["image_id", "Banner image", "file"], ["position", "Sort order", "number"],
      ["starts_at", "Starts", "datetime-local"], ["ends_at", "Ends", "datetime-local"], ["enabled", "Enabled", "checkbox"],
    ],
    tasks: [
      ["title", "Task title", "text", true], ["description", "Instructions", "textarea", true],
      ["kind", "Verification", "task-kind", true], ["channel", "Telegram channel username", "text"],
      ["link", "External HTTPS link", "url"], ["image_id", "Task image", "file"], ["points", "Point reward", "number", true],
      ["max_claims", "Maximum claims", "number"], ["starts_at", "Starts", "datetime-local"],
      ["ends_at", "Ends", "datetime-local"], ["enabled", "Enabled", "checkbox"],
      ["verified_buyer_only", "Require a delivered purchase", "checkbox"],
    ],
    settings: [
      ["points_per_diamond", "Points per diamond", "number", true], ["daily_ads", "Ads per UTC day", "number", true],
      ["referral_points", "Points per eligible referral", "number", true], ["daily_diamonds", "Diamonds per UTC day", "number", true],
      ["account_diamonds", "Diamonds per account", "number", true], ["redemptions", "Enable diamond redemption", "checkbox"],
      ["refund_points", "Return points after verified supplier failure", "checkbox"],
      ["referral_requires_delivery", "Reward after first paid delivery (uncheck for manual review)", "checkbox"],
    ],
  };

  function localDate(value) {
    const date = new Date(value);
    return new Date(date.getTime() - date.getTimezoneOffset() * 60000).toISOString().slice(0, 16);
  }

  function formFor(schema, values, save, submitLabel = "Save") {
    const message = el("p", "field-error");
    const form = el("form", "form");
    const fields = schema.map(([key, label, type, required]) => {
      let control;
      const value = values[key] ?? (key === "position" ? 0 : "");
      if (type === "category") {
        const options = Object.entries(state.catalog.categories);
        if (!required) options.unshift(["", "None"]);
        control = select(options, value || options[0][0]);
      } else if (type === "task-kind") {
        control = select([["manual", "Manual screenshot review"], ["channel", "Telegram membership"]], value || "manual");
      } else if (type === "regions") {
        control = select(Object.entries(state.catalog.regions), "");
        control.multiple = true;
        for (const option of control.options) option.selected = (value || []).includes(option.value);
      } else if (type === "textarea") {
        control = el("textarea");
        control.rows = 3;
        control.value = value;
      } else {
        const saved = type === "datetime-local" && value ? localDate(value) : value;
        control = input(key, type === "money" ? "number" : type, type === "file" ? "" : saved);
        if (type === "checkbox") control.checked = Boolean(value);
        if (type === "money") {
          control.step = ".01";
          control.value = value === "" ? "" : value / 100;
        }
        if (type === "file") control.accept = "image/png,image/jpeg,image/webp";
      }
      control.name = key;
      control.required = Boolean(required);
      const labelNode = field(label, control);
      if (type === "checkbox") labelNode.classList.add("check");
      if (type === "file" && value) labelNode.append(el("small", "", "Current image is saved."));
      form.append(labelNode);
      return { key, type, control };
    });
    const button = el("button", "primary", submitLabel);
    form.append(button, message);
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      run(button, async () => {
        const payload = {};
        for (const { key, type, control } of fields) {
          let value = control.value;
          if (type === "checkbox") value = control.checked;
          if (type === "number") value = value ? Number(value) : null;
          if (type === "money") value = value ? Math.round(Number(value) * 100) : null;
          if (type === "datetime-local") value = value ? new Date(value).toISOString() : "";
          if (type === "regions") value = Array.from(control.selectedOptions).map((option) => option.value);
          if (type === "file") value = (await upload(control, base + "image"))?.id || values[key] || "";
          payload[key] = value;
        }
        await save(payload);
      }, message);
    });
    return form;
  }

  function editor(section, item = {}) {
    const label = { products: "product", banners: "banner", tasks: "task" }[section];
    const path = base + section + (item.id ? "/" + item.id : "");
    const form = formFor(fieldSchemas[section], item, async (payload) => {
      await post(path, payload);
      $("sheet").close();
      await render();
    });
    const error = el("p", "field-error");
    const remove = item.id ? btn("Remove " + label, () => openSheet("Remove " + label + "?",
      el("p", "", item.name || item.title),
      btn("Confirm removal", (button) => run(button, async () => {
        await api(path, { method: "DELETE" });
        $("sheet").close();
        await render();
      }, error), "danger-button"), error), "secondary") : null;
    openSheet((item.id ? "Edit " : "Create ") + label, form, el("hr"), remove);
  }

  async function catalogView(target) {
    const data = await api(base + "catalog");
    for (const [section, name] of [["products", "Products"], ["banners", "Banners"]]) {
      target.append(title(name, btn("Add " + (section === "products" ? "product" : "banner"), () => editor(section))));
      const list = el("div", "line-list");
      for (const item of data[section]) {
        list.append(line(item.name || item.title, item.category || "Promotional banner",
          badge(item.enabled ? "approved" : "unavailable", item.enabled ? "Enabled" : "Disabled"), () => editor(section, item)));
      }
      target.append(list);
      if (!list.children.length) list.append(empty("No " + section + " yet."));
    }
    target.prepend(el("p", "notice", data.supplier ? "Authorized fulfillment partner: " + data.supplier
      : "Checkout is paused until an authorized fulfillment partner is configured."));
  }

  async function privateImage(id, target) {
    const blob = await api(base + "proof/" + id);
    const image = el("img", "proof-preview");
    const resource = URL.createObjectURL(blob);
    image.src = resource;
    image.alt = "Submitted proof";
    image.addEventListener("load", () => URL.revokeObjectURL(resource), { once: true });
    image.addEventListener("error", () => URL.revokeObjectURL(resource), { once: true });
    target.replaceChildren(image);
  }

  async function orderDetail(id) {
    const item = await api(base + "orders/" + id);
    showOrder(item);
  }

  function showOrder(item) {
    const destination = el("div");
    const evidence = el("div");
    const output = el("p", "field-error");
    const operations = ["note"];
    const settled = item.payment_status === "paid" || item.payment_status === "points";
    if (settled && item.fulfillment_status === "pending") operations.push("processing");
    if (settled && item.fulfillment_status === "processing") operations.push("delivered", "failed");
    if (settled && item.fulfillment_status === "failed") operations.push("retry", "refund");
    if (item.payment_status === "paid" && item.fulfillment_status === "pending") operations.push("refund");
    const actions = select(operations.map((action) => [action, action.replace(/^./, (first) => first.toUpperCase())]));
    const reason = input("reason");
    reason.required = true;
    const reference = input("supplier_reference");
    const receipt = input("image", "file");
    receipt.accept = "image/png,image/jpeg,image/webp";
    const activation = input("activated_at", "datetime-local");
    const expiry = input("membership_expires_at", "datetime-local");
    const membership = ["weekly", "monthly"].includes(item.category);
    const evidenceFields = el("div", "form", field("Supplier reference", reference), field("Supplier receipt image", receipt));
    const dates = el("div", "form", field("Activation time", activation), field("Expiry time", expiry));
    const submit = el("button", "primary", "Save action");
    const form = el("form", "form", field("Order action", actions), field("Reason", reason), evidenceFields, dates, submit, output);
    function toggle() {
      evidenceFields.hidden = !["failed", "delivered"].includes(actions.value);
      dates.hidden = !(membership && actions.value === "delivered");
      reference.required = receipt.required = !evidenceFields.hidden;
      activation.required = expiry.required = !dates.hidden;
    }
    actions.addEventListener("change", toggle);
    toggle();
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      run(submit, async () => {
        const data = { action: actions.value, reason: reason.value };
        if (reference.required) {
          const proof = await upload(receipt, base + "image", true);
          data.supplier_reference = reference.value;
          data.evidence_id = proof.id;
        }
        if (activation.required) {
          data.activated_at = new Date(activation.value).toISOString();
          data.membership_expires_at = new Date(expiry.value).toISOString();
        }
        const order = await post(base + "orders/" + item.id, data);
        showOrder(order);
        await render();
      }, output);
    });
    destination.append(details([["Order ID", item.id], ["Telegram ID", item.user_id], ["UID", item.uid],
      ["Region", item.region], ["SKU", item.sku], ["Supplier", item.supplier], ["Receipt", item.supplier_reference],
      ["Payment", badge(item.payment_status).textContent], ["Charge reference", item.charge_id],
      ["Fulfillment", badge(item.fulfillment_status).textContent], ["Supplier note", item.fulfillment_note]]));
    if (item.evidence_id) destination.append(btn("View supplier receipt", (button) =>
      run(button, () => privateImage(item.evidence_id, evidence), output)), evidence);
    destination.append(el("hr"), form);
    if (item.events.length) destination.append(title("Payment events"),
      ...item.events.map((event) => line(event.event.replaceAll("_", " "), when(event.at))));
    if (item.notes.length) destination.append(title("Internal notes"), ...item.notes.map((note) => line(note.text, when(note.at))));
    openSheet(item.name, destination);
  }

  async function ordersView(target) {
    const filters = el("form", "form panel");
    const q = input("q", "search");
    const payment = select(["", "awaiting_payment", "pending", "paid", "cancelled", "expired", "refund_pending", "refunded", "points"]
      .map((key) => [key, key ? badge(key).textContent : "All"]));
    const delivery = select(["", "not_started", "pending", "processing", "delivered", "failed", "cancelled"]
      .map((key) => [key, key ? badge(key).textContent : "All"]));
    const category = select([["", "All"], ...Object.entries(state.catalog.categories)]);
    const rows = el("div", "line-list");
    const error = el("p", "field-error");
    const submit = el("button", "primary", "Search orders");
    let offset = 0;
    async function load() {
      const params = new URLSearchParams({
        q: q.value, category: category.value, payment_status: payment.value,
        fulfillment_status: delivery.value, offset,
      });
      const data = await api(base + "orders?" + params);
      rows.replaceChildren(...data.items.map((item) =>
        line(item.name + " · " + item.uid, item.id + " · Telegram " + item.user_id,
          el("span", "order-statuses", badge(item.payment_status), badge(item.fulfillment_status)), (button) =>
            run(button, () => orderDetail(item.id), error))));
      if (!data.items.length) rows.append(empty("No matching orders."));
      const nav = el("div", "buttons");
      if (offset) nav.append(btn("Previous", (button) => run(button, async () => { offset -= 50; await load(); }, error)));
      if (data.has_more) nav.append(btn("Next", (button) => run(button, async () => { offset += 50; await load(); }, error)));
      rows.append(nav);
    }
    filters.append(field("Order ID, Telegram ID or UID", q), field("Product category", category),
      field("Payment status", payment), field("Fulfillment", delivery), submit, error);
    filters.addEventListener("submit", (event) => {
      event.preventDefault();
      offset = 0;
      run(submit, load, error);
    });
    target.append(filters, rows);
    await load();
  }

  async function userDetail(identifier) {
    const item = await api(base + "users/" + identifier);
    const reason = input("reason");
    reason.required = true;
    const amount = input("amount", "number");
    amount.required = true;
    const adjustmentKey = uid();
    const feedback = el("p", "field-error");
    const form = el("form", "form", field("Point change (positive or negative)", amount), field("Reason", reason));
    const submit = el("button", "primary", "Apply point adjustment");
    form.append(submit, feedback);
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      run(submit, async () => {
        await post(base + "users/" + identifier + "/points", {
          amount: Number(amount.value), reason: reason.value, request_id: adjustmentKey,
        });
        await userDetail(identifier);
      }, feedback);
    });
    const referrals = el("div", "line-list");
    for (const ref of item.referrals) {
      referrals.append(line("Player " + ref.user_id, when(ref.at),
        ref.reward ? badge("approved", ref.reward + " pts") : btn("Review", () => {
          const note = input("reason");
          const out = el("p", "field-error");
          openSheet("Review referral", el("div", "form", field("Eligibility evidence", note), btn("Approve referral", (button) =>
            run(button, async () => {
              await post(base + "referrals/" + ref.user_id + "/approve", { reason: note.value });
              await userDetail(identifier);
            }, out), "primary"), out));
        })));
    }
    if (!item.referrals.length) referrals.append(empty("No referrals."));
    openSheet(item.name || "Player", details([["Telegram ID", item.user_id], ["Username", item.username],
      ["Status", item.banned ? "Banned" : "Active"], ["Points", item.balance]]),
    el("div", "buttons", btn(item.banned ? "Unban player" : "Ban player", (button) => run(button, async () => {
      await post("/api/admin/users/" + identifier, { action: item.banned ? "unban" : "ban" });
      await userDetail(identifier);
    }, feedback))), form, title("Recent orders"),
    ...item.orders.map((order) => line(order.name, order.id, badge(order.payment_status), () =>
      orderDetail(order.id).catch((error) => { feedback.textContent = error.message; }))),
    title("Referrals"), referrals, title("Point ledger"),
    ...item.ledger.map((entry) => line(entry.reason, when(entry.at), badge("points", entry.amount + " pts"))));
  }

  async function usersView(target) {
    const q = input("q", "search");
    const submit = el("button", "primary", "Find players");
    const error = el("p", "field-error");
    const rows = el("div", "line-list");
    const form = el("form", "form panel", field("Telegram ID, username or name", q), submit, error);
    async function load() {
      const result = await api("/api/admin/users?" + new URLSearchParams({ q: q.value }));
      rows.replaceChildren(...result.items.map((item) =>
        line(item.first_name || item.username || "Player", String(item.id),
          badge(item.is_banned ? "failed" : "approved", item.is_banned ? "Banned" : "Active"),
          (button) => run(button, () => userDetail(item.id), error))));
      if (!result.items.length) rows.append(empty("No matching players."));
    }
    form.addEventListener("submit", (event) => { event.preventDefault(); run(submit, load, error); });
    target.append(form, rows);
    await load();
  }

  async function tasksView(target) {
    const result = await api(base + "tasks");
    target.append(title("Tasks", btn("Add task", () => editor("tasks"))));
    for (const item of result.tasks) {
      target.append(line(item.title, (item.claims.approved || 0) + " approved · " + (item.claims.pending || 0) + " pending",
        badge("points", item.points + " pts"), () => editor("tasks", item)));
    }
    if (!result.tasks.length) target.append(empty("No tasks configured."));
    target.append(title("Manual review"));
    if (!result.claims.length) target.append(empty("No claims awaiting review."));
    for (const claim of result.claims) {
      target.append(line(claim.task, "Telegram " + claim.user_id, badge("pending"), () => {
        const attachment = el("div");
        const reason = input("reason");
        const error = el("p", "field-error");
        const controls = el("div", "buttons", ...["approved", "rejected"].map((decision) =>
          btn(decision === "approved" ? "Approve" : "Reject", (button) => run(button, async () => {
            await post(base + "task-claims/" + claim.id, { decision, reason: reason.value });
            $("sheet").close();
            await render();
          }, error), decision === "approved" ? "primary" : "danger-button")));
        openSheet(claim.task, attachment, el("div", "form", field("Review reason", reason), controls, error));
        privateImage(claim.evidence_id, attachment).catch((err) => { error.textContent = err.message; });
      }));
    }
  }

  async function settingsView(target) {
    const [settings, likes] = await Promise.all([api(base + "settings"), api("/api/admin/likes-settings")]);
    const provider = likes.provider;
    const providerLabels = {
      disabled: "Disabled", not_configured: "Authorized supplier not configured", not_checked: "Awaiting first check",
      development: "Development only", responding: "Responding", timeout: "Timed out", unreachable: "Unreachable",
      auth_error: "Supplier rejected credentials", rate_limited: "Provider rate limit", invalid_response: "Invalid reply",
      http_error: "Supplier HTTP error", stale: "Last observation is over 30 minutes old",
    };
    const probeNotice = el("p", "field-error");
    const probe = provider.health_check_supported ? btn("Check supplier health", (button) => run(button, async () => {
      await post("/api/admin/likes-provider/check");
      await render();
    }, probeNotice)) : null;
    target.append(title("Free likes", probe),
      details([["Active users (UTC today)", likes.stats.active_users], ["Requests today", likes.stats.requests],
        ["Successful", likes.stats.successful], ["Failed or unverified", likes.stats.failed],
        ["Remaining quota", likes.stats.remaining], ["Provider", providerLabels[provider.state] || provider.state],
        ["Last observation", provider.last_checked_at ? when(provider.last_checked_at) : null],
        ["Configured regions", provider.regions.length ? provider.regions.join(", ") : null],
        ["Requests by region", Object.entries(likes.stats.regions).map(([region, n]) => region + " " + n).join(", ") || "None"]]),
      probeNotice, formFor([
        ["daily_limit", "Default daily limit", "number", true], ["channels", "Required public @channels", "textarea"],
        ["paused", "Pause new free likes requests", "checkbox"],
      ], { daily_limit: likes.stats.daily_limit, channels: likes.channels.join("\n"), paused: provider.paused }, async (value) => {
          await post("/api/admin/likes-settings", {
            daily_limit: value.daily_limit, channels: value.channels.split(/[\s,]+/).filter(Boolean), paused: value.paused,
          });
          await render();
        }), title("Reward settings"), formFor(fieldSchemas.settings, settings, async (payload) => {
      await post(base + "settings", payload);
      await render();
    }));
  }

  async function summaryView(target, period = "7") {
    const data = await api(base + "analytics?period=" + period);
    const sums = data.daily.reduce((totals, day) => [totals[0] + day.orders, totals[1] + day.stars], [0, 0]);
    const chart = el("div", "admin-chart");
    const ceiling = Math.max(1, ...data.daily.map((day) => day.stars));
    for (const day of data.daily) {
      const meter = el("progress");
      meter.max = ceiling;
      meter.value = day.stars;
      meter.setAttribute("aria-label", day.date + ": " + day.stars + " Stars");
      chart.append(el("div", "", day.date, meter, day.stars + " XTR"));
    }
    const range = select([["7", "Last 7 days"], ["30", "Last 30 days"]], period);
    range.addEventListener("change", () => { target.replaceChildren(); summaryView(target, range.value).catch(showAdminError); });
    target.append(title("Sales"), field("Time period", range),
      details([["Registered players", data.users], ["Active players", data.active_users],
        ["Verified sales", sums[0]], ["Stars after confirmed refunds", sums[1]], ["Total referrals", data.referrals],
        ["Eligible referrals", data.qualified_referrals]]), chart, title("Sales by category"),
    ...Object.entries(data.sales).map(([category, qty]) => line(state.catalog.categories[category] || category, qty + " units")),
    title("Order status totals"), ...data.states.map((item) => line(
      badge(item.payment).textContent + " · " + badge(item.fulfillment).textContent, item.count + " orders")),
    title("Point transactions"), ...Object.entries(data.points).map(([source, amount]) => line(source, amount + " points")),
    title("Recent admin activity"), ...data.audit.map((entry) =>
      line(entry.action.replaceAll("_", " "), when(entry.at) + " · " + entry.actor)));
  }

  function showAdminError(error) {
    $("admin-content").append(el("p", "notice error", error.message));
  }

  async function render() {
    if (!state.user?.is_admin || !state.catalog) return;
    const tabs = {
      summary: ["Overview", summaryView], catalog: ["Catalog", catalogView], orders: ["Orders", ordersView],
      users: ["Players", usersView], tasks: ["Tasks", tasksView], settings: ["Settings", settingsView],
    };
    const nav = el("div", "filters");
    for (const [key, [label]] of Object.entries(tabs)) {
      const button = btn(label, () => { currentTab = key; render(); }, "");
      button.setAttribute("aria-pressed", String(currentTab === key));
      nav.append(button);
    }
    const management = link("Community admin", "/app/community/management", "text-button");
    management.addEventListener("click", (event) => {
      if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      if (!new URLSearchParams(location.hash.slice(1)).has("tgWebAppData")) return;
      event.preventDefault();
      location.assign(management.href + location.hash);
    });
    nav.append(management);
    const target = el("div");
    $("admin-content").replaceChildren(nav, target);
    try {
      await tabs[currentTab][1](target);
    } catch (error) {
      showAdminError(error);
    }
  }

  window.ArenaAdmin = { render };
})();
