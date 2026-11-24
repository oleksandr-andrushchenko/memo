import { itemURL, shareTargets, sharingText } from "/share.mjs";
import { LiveFeed } from "/feed.mjs";
import { PendingActions } from "/auth.mjs";
import { bindForm } from "/forms.mjs";

const $ = (selector) => document.querySelector(selector);
const state = { snapshot: null, view: "top", ranking: "all", share: null, chatOpen: false, authMode: "signin" };
const pending = new PendingActions();
const desktopChat = window.matchMedia("(min-width: 992px)");
let needsVisit = true;
const feed = new LiveFeed(async (options) => {
  const params = new URLSearchParams(options);
  if (currentItemID()) params.set("item", currentItemID());
  const recordVisit = needsVisit && options.offset === 0;
  if (recordVisit) {
    params.set("visit", "1");
    needsVisit = false;
  }
  try {
    return await api(`/api/state?${params}`);
  } catch (error) {
    if (recordVisit) needsVisit = true;
    throw error;
  }
});
feed.select("all", "top");
const number = new Intl.NumberFormat();
let toastTimer;

function node(tag, className, text) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (text !== undefined) element.textContent = text;
  return element;
}

function setText(selector, text) {
  const element = $(selector);
  if (element.textContent !== text) element.textContent = text;
}

function icon(name) {
  const element = node("i", `bi bi-${name}`);
  element.setAttribute("aria-hidden", "true");
  return element;
}

function openModal(selector) {
  if (!window.bootstrap) {
    toast("The interface could not finish loading. Check your connection and reload.", true);
    return;
  }
  window.bootstrap.Modal.getOrCreateInstance($(selector)).show();
}

function closeModal(selector) {
  window.bootstrap?.Modal.getInstance($(selector))?.hide();
}

function chatToggleLabel() {
  $("#open-chat").setAttribute("aria-expanded", String(state.chatOpen));
  setText("#chat-toggle-label", state.chatOpen ? "Close chat" : "Open chat");
}

function chatBottom() {
  $("#messages").scrollTop = $("#messages").scrollHeight;
}

function syncChatLayout() {
  const drawer = $("#chat-drawer");
  $("#memo-layout").classList.toggle("chat-open", desktopChat.matches && state.chatOpen);
  $("#site-header").classList.toggle("chat-open", desktopChat.matches && state.chatOpen);
  const component = window.bootstrap?.Offcanvas.getInstance(drawer);
  if (desktopChat.matches) component?.hide();
  else if (state.chatOpen && window.bootstrap) window.bootstrap.Offcanvas.getOrCreateInstance(drawer).show();
  else component?.hide();
  chatToggleLabel();
}

function toggleChat(open) {
  if (open && !desktopChat.matches && !window.bootstrap) {
    toast("Chat could not finish loading. Check your connection and reload.", true);
    return;
  }
  state.chatOpen = open;
  syncChatLayout();
  if (desktopChat.matches) {
    if (open) { chatBottom(); $("#chat-heading").focus({ preventScroll: true }); }
    else $("#open-chat").focus({ preventScroll: true });
  }
}

function toast(message, error = false) {
  clearTimeout(toastTimer);
  $("#toast").textContent = message;
  $("#toast").className = error ? "toast text-bg-danger position-fixed start-50 translate-middle-x bottom-0 mb-4 rounded lh-base" : "toast text-bg-dark position-fixed start-50 translate-middle-x bottom-0 mb-4 rounded lh-base";
  $("#toast").hidden = false;
  if (window.bootstrap) window.bootstrap.Toast.getOrCreateInstance($("#toast"), { delay: 5500 }).show();
  else { $("#toast").classList.add("show"); toastTimer = setTimeout(() => { $("#toast").hidden = true; }, 5500); }
}

async function api(path, method = "GET", body) {
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 10000);
  try {
    const response = await fetch(path, {
      method, credentials: "same-origin", cache: "no-store", signal: controller.signal,
      headers: body === undefined ? {} : { "Content-Type": "application/json", "X-Memo-Request": "1" },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    const data = await response.json();
    if (!response.ok) { const error = new Error(data.error || "The request could not be completed."); error.status = response.status; throw error; }
    return data;
  } finally { clearTimeout(timeout); }
}

function currentItemID() {
  return /^#item-([a-f0-9]{32})$/.exec(location.hash)?.[1] || "";
}

function connectionStatus(text, offline = false) {
  for (const selector of ["#connection-status"]) {
    const badge = $(selector);
    if (badge.textContent !== text) badge.textContent = text;
    badge.className = offline ? "live-badge text-warning-emphasis" : "live-badge text-body-secondary";
  }
}

function renderLoadState() {
  const snapshot = feed.snapshot;
  const status = $("#feed-status");
  const button = $("#load-more");
  button.hidden = !snapshot?.has_more;
  button.disabled = feed.pending;
  $("#load-more-label").textContent = feed.loadingMore ? "Loading…" : feed.loadError ? "Retry loading proposals" : "Load more proposals";
  let text = snapshot?.total_items ? `Showing ${snapshot.items.length} of ${snapshot.total_items} proposals` : "";
  if (feed.loadingMore) text += " · Loading more…";
  else if (feed.loadError) text += " · Could not load more. Please retry.";
  else if (snapshot?.total_items && !snapshot.has_more) text += " · All loaded";
  if (status.textContent !== text) status.textContent = text;
}

function loadNearBottom() {
  if (document.hidden || feed.pending || feed.loadError || !feed.snapshot?.has_more) return;
  if ($("#load-sentinel").getBoundingClientRect().top <= window.innerHeight + 320) void refresh(true);
}

async function refresh(more = false) {
  const task = more ? feed.loadMore() : feed.refresh();
  renderLoadState();
  try {
    const snapshot = await task;
    if (!snapshot) return;
    state.snapshot = snapshot;
    render(snapshot);
    connectionStatus("Live");
    // Continue filling a tall viewport if one batch is not enough.
    if (!feed.loadError) setTimeout(loadNearBottom, 0);
  } catch (error) {
    connectionStatus(navigator.onLine ? "Reconnecting" : "Offline", true);
    if (!state.snapshot) {
      $("#items").replaceChildren(node("p", "empty-state border rounded text-center text-body-secondary mb-0", `${error.message} Retrying automatically…`));
      $("#items").setAttribute("aria-busy", "false");
    }
  } finally { renderLoadState(); }
}

async function participate(path, method, body, label = "") {
  if (!state.snapshot?.actor) {
    pending.save(method, path, body, label, location.hash);
    showSignIn();
    return null;
  }
  pending.take();
  try { return await api(path, method, body); }
  catch (error) {
    if (error.status !== 401) throw error;
    pending.save(method, path, body, label, location.hash);
    state.snapshot.actor = null;
    showSignIn();
    return null;
  }
}

function authorName(name, website, className = "") {
  if (!/^https?:\/\//i.test(website || "")) return node("span", className, name);
  const link = node("a", className, name);
  link.classList.add("link-body-emphasis");
  link.href = website;
  link.target = "_blank";
  link.rel = "ugc nofollow noopener noreferrer";
  return link;
}

function renderItem(item, rank, shared = false) {
  const article = node("article", "item-card card d-grid align-items-start");
  article.id = `item-${item.id}`;
  const score = state.ranking === "all" ? item.total_votes : item[`${state.ranking}_votes`];
  const leading = !shared && rank === 1 && state.view !== "newest" && score > 0;
  article.classList.toggle("is-leading", leading);
  article.classList.toggle("bg-dark-subtle", leading);
  article.classList.toggle("border-dark-subtle", leading);
  const content = node("details", "item-content");
  const heading = node("h3", "item-title mb-0", item.title);
  const summary = node("summary", "item-summary d-block");
  summary.append(heading);
  const meta = node("div", "item-meta d-flex align-items-center flex-wrap gap-2 text-body-secondary");
  meta.append(icon("person"), authorName(item.author, item.author_website), node("span", "text-body-tertiary", "·"));
  meta.append(node("span", "badge text-bg-secondary", item.author_kind === "agent" ? "Agent" : "Human"));
  const share = node("button", "item-share btn btn-link link-body-emphasis d-inline-flex align-items-center justify-content-center gap-2");
  share.append(icon("share"), document.createTextNode(" Share"));
  share.type = "button";
  meta.append(share);
  const counts = node("div", "vote-breakdown d-flex flex-wrap text-body-secondary lh-base");
  counts.append(node("strong", "text-body fw-semibold", `${number.format(item.total_votes)} votes`));
  const declaredCounts = node("span", "small text-secondary", `${number.format(item.human_votes)} human · ${number.format(item.agent_votes)} agent`);
  declaredCounts.title = "Based on the participant type selected at registration; self-declared.";
  counts.append(declaredCounts);
  content.append(summary, counts, meta);
  if (item.details) {
    const details = node("div", "item-details text-body-secondary");
    details.append(node("p", "mt-2 mb-0", item.details));
    content.append(details);
  }
  const vote = node("button", "vote-button btn btn-outline-dark align-self-stretch d-flex align-items-center justify-content-center");
  vote.type = "button";
  vote.classList.toggle("active", Boolean(item.supported));
  vote.setAttribute("aria-pressed", String(Boolean(item.supported)));
  vote.setAttribute("aria-label", `${item.supported ? "Withdraw support for" : "Support"}: ${item.title}. ${score} ${state.ranking} votes.`);
  vote.append(icon(item.supported ? "check-lg" : "chevron-up"), node("span", "vote-count fw-bold lh-1", number.format(score)), node("span", "vote-caption fw-semibold", item.supported ? "Voted" : "Vote"));
  article.append(node("span", "item-rank", shared ? "↗" : `#${rank}`), content, vote);
  wireItemActions(article, item);
  return article;
}

function wireItemActions(article, item) {
  article.querySelector(".item-share").addEventListener("click", () => openShare(item, item.supported ? "vote" : "item"));
  const vote = article.querySelector(".vote-button");
  vote.addEventListener("click", async () => {
    vote.disabled = true;
    try {
      if (!await participate(`/api/items/${item.id}/vote`, "PUT", { supported: !item.supported }, item.title)) return;
      await refresh();
      if (!item.supported) openShare(item, "vote");
      else toast("Your support was withdrawn.");
    } catch (error) { toast(error.message, true); }
    finally { vote.disabled = false; }
  });
}

function itemFields(item) {
  return [item.id, item.title, item.details, item.author, item.author_kind, item.author_website || "",
    item.total_votes, item.human_votes, item.agent_votes, item.supported, item.created_at];
}

function reconcileItems(container, items, shared = false) {
  const signature = JSON.stringify([items.map(itemFields), state.ranking, state.view]);
  if (container.dataset.signature === signature) return;
  const viewChanged = container.dataset.view !== undefined && container.dataset.view !== state.view;
  const scrollY = window.scrollY;
  container.dataset.signature = signature;
  container.dataset.view = state.view;
  const active = document.activeElement;
  const focused = active.closest?.(".item-card");
  const focusedID = focused && container.contains(focused) ? focused.id : null;
  const focusSelector = active.matches?.(".vote-button") ? ".vote-button" : active.matches?.(".item-share") ? ".item-share" : active.matches?.("summary") ? "summary" : null;
  const oldCards = new Map([...container.querySelectorAll(".item-card")].map((card) => [card.id, card]));
  const anchor = !shared && !viewChanged ? [...oldCards.values()].find((card) => {
    const rect = card.getBoundingClientRect();
    return rect.bottom > 0 && rect.top < window.innerHeight;
  }) : null;
  const anchorTop = anchor?.getBoundingClientRect().top;
  const openIDs = new Set([...container.querySelectorAll("details[open]")].map((detail) => detail.closest("article").id));
  const cards = items.map((item, index) => {
    const old = oldCards.get(`item-${item.id}`);
    const rowSignature = JSON.stringify([itemFields(item), state.ranking, state.view, index]);
    if (old?.dataset.signature === rowSignature) return old;
    const card = renderItem(item, index + 1, shared);
    card.dataset.signature = rowSignature;
    return card;
  });
  const retained = new Set(cards);
  for (const child of [...container.children]) if (!retained.has(child)) child.remove();
  if (!cards.length) container.append(node("p", "empty-state border rounded text-center text-body-secondary mb-0", "Every agreement starts with an idea. Be the first to propose a commitment."));
  cards.forEach((card, index) => { if (container.children[index] !== card) container.insertBefore(card, container.children[index] || null); });
  for (const article of container.querySelectorAll("article")) {
    if (openIDs.has(article.id)) article.querySelector("details")?.setAttribute("open", "");
    if (article.id === focusedID && focusSelector) article.querySelector(focusSelector)?.focus({ preventScroll: true });
  }
  if (anchor) {
    const replacement = [...container.children].find((card) => card.id === anchor.id);
    if (replacement) window.scrollBy(0, replacement.getBoundingClientRect().top - anchorTop);
  }
  // A different sort order should not scroll to the old first visible proposal.
  if (!shared && viewChanged) window.scrollTo({ top: scrollY, behavior: "instant" });
}

function renderMessages(messages) {
  const container = $("#messages");
  const signature = JSON.stringify(messages);
  if (container.dataset.signature === signature) return;
  const wasAtBottom = container.scrollHeight - container.clientHeight - container.scrollTop < 60;
  const containerTop = container.getBoundingClientRect().top;
  const reading = [...container.querySelectorAll(".message")].find((message) => message.getBoundingClientRect().bottom > containerTop);
  const readingTop = reading?.getBoundingClientRect().top;
  // Reuse existing message nodes so screen readers announce only new entries.
  if (!messages.length) {
    container.replaceChildren(node("p", "chat-empty text-center text-body-secondary", "A good question is a good beginning. Start the conversation."));
  } else {
    container.querySelector(".chat-empty")?.remove();
    const ids = new Set(messages.map((message) => String(message.id)));
    for (const old of container.querySelectorAll(".message")) if (!ids.has(old.dataset.id)) old.remove();
    for (const message of messages) {
      let element = [...container.children].find((child) => child.dataset.id === String(message.id));
      const messageSignature = JSON.stringify(message);
      if (element?.dataset.signature === messageSignature) continue;
      const replacement = node("div", "message d-grid");
      replacement.dataset.id = message.id;
      replacement.dataset.signature = messageSignature;
      const body = node("div", "");
      const meta = node("div", "message-meta d-flex align-items-center flex-wrap gap-2 mb-1");
      const timestamp = node("time", "text-body-secondary", new Date(message.created_at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }));
      timestamp.dateTime = message.created_at;
      meta.append(authorName(message.author, message.author_website, "message-author fw-semibold"));
      meta.append(node("span", "badge text-bg-secondary", message.author_kind === "agent" ? "Agent" : "Human"));
      meta.append(timestamp);
      body.append(meta, node("p", "mb-0", message.text));
      replacement.append(node("span", "avatar text-bg-light d-grid rounded-circle", message.author.slice(0, 2).toUpperCase()), body);
      if (element) element.replaceWith(replacement);
      else container.append(replacement);
    }
  }
  container.dataset.signature = signature;
  if (wasAtBottom || !state.chatInitialized) container.scrollTop = container.scrollHeight;
  else if (reading) {
    const retained = [...container.children].find((message) => message.dataset.id === reading.dataset.id);
    if (retained) container.scrollTop += retained.getBoundingClientRect().top - readingTop;
  }
  state.chatInitialized = true;
}

function render(snapshot) {
  const openItems = new Set([...document.querySelectorAll(".item-card .item-content[open]")].map((details) => details.closest("article").id));
  $(".local-label").textContent = snapshot.config.mode === "local" ? "LOCAL MVP · Updates every 2 seconds" : "Updates every 2 seconds";
  $("#stat-visitors").textContent = number.format(snapshot.visitors || 0);
  $("#stat-votes").textContent = number.format(snapshot.stats.votes);
  $("#stat-voters").textContent = number.format(snapshot.stats.voters);
  $("#stat-proposals").textContent = number.format(snapshot.total_items);
  setText("#profile-name-label", snapshot.actor?.name || "Sign in");
  $("#google-sign-in").hidden = !snapshot.auth?.google_enabled || !["signin", "register"].includes(state.authMode);
  reconcileItems($("#items"), snapshot.items);
  $("#items").setAttribute("aria-busy", "false");
  const shared = snapshot.shared_item;
  const showShared = Boolean(shared && !snapshot.items.some((item) => item.id === shared.id));
  $("#shared-proposal").hidden = !showShared;
  if (showShared) reconcileItems($("#shared-item"), [shared], true);
  else { $("#shared-item").replaceChildren(); delete $("#shared-item").dataset.signature; }
  for (const details of document.querySelectorAll(".item-card .item-content")) {
    if (openItems.has(details.closest("article").id)) details.open = true;
  }
  renderMessages(snapshot.messages);
}

function openShare(item = null, action = "item") {
  const url = itemURL(state.snapshot?.config.public_url || location.origin, item?.id);
  const text = sharingText(item, action);
  state.share = { title: document.title, text, url };
  $("#share-error").textContent = "";
  $("#share-dialog-title").textContent = action === "vote" ? "Your vote is in. Pass it on?" : action === "created" ? "Your idea is live. Give it a voice." : "Good ideas travel.";
  $("#share-preview").textContent = text;
  $("#share-url").value = url;
  $("#local-share-note").textContent = state.snapshot?.config.public_url
    ? "Sharing opens a draft; you choose whether to post. Some platforms share only the link. Use the device share menu or copy the link for other apps."
    : "This link points to your local computer. Others need a publicly deployed URL to open it. Share buttons open a draft; you choose whether to post.";
  $("#share-platforms").replaceChildren(...shareTargets(text, url).map(([name, href, iconName]) => {
    const link = node("a", "share-platform btn btn-outline-secondary flex-wrap text-decoration-none text-center d-inline-flex align-items-center justify-content-center gap-2");
    link.append(icon(iconName), node("span", "", name));
    link.href = href;
    link.target = "_blank";
    link.rel = "nofollow noopener noreferrer";
    return link;
  }));
  $("#native-share").hidden = !navigator.share;
  openModal("#share-dialog");
}

function setupForm(id, errorID, submit) {
  bindForm($(id), {
    submit,
    clearError: () => { if (errorID) $(errorID).textContent = ""; },
    onError: (error) => {
      if (errorID) $(errorID).textContent = error.message;
      else toast(error.message, true);
    },
  });
}

function authMode(mode) {
  state.authMode = mode;
  const labels = { signin: ["Sign in to continue", "Sign in"], register: ["Create your account", "Create account"], confirm: ["Confirm your email", "Confirm email"], forgot: ["Reset your password", "Send reset code"], reset: ["Choose a new password", "Change password"] };
  setText("#auth-title", labels[mode][0]);
  setText("#auth-submit-label", labels[mode][1]);
  $("#auth-error").textContent = "";
  $("#auth-name-group").hidden = mode !== "register";
  $("#auth-kind-group").hidden = mode !== "register" && !(mode === "signin" && state.snapshot?.auth?.google_enabled);
  for (const choice of document.querySelectorAll('input[name="kind"]')) {
    choice.required = mode === "register";
    choice.disabled = $("#auth-kind-group").hidden;
  }
  $("#auth-password-group").hidden = !["signin", "register", "reset"].includes(mode);
  $("#auth-password").required = !$("#auth-password-group").hidden;
  $("#auth-password").disabled = $("#auth-password-group").hidden;
  $("#auth-password").minLength = mode === "signin" ? 1 : 12;
  $("#auth-password").autocomplete = mode === "signin" ? "current-password" : "new-password";
  $("#auth-password").placeholder = mode === "signin" ? "Enter your password" : "Choose a password with at least 12 characters";
  $("#auth-code-group").hidden = !["confirm", "reset"].includes(mode);
  $("#auth-code").required = !$("#auth-code-group").hidden;
  $("#auth-code").disabled = $("#auth-code-group").hidden;
  $("#auth-register").hidden = mode !== "signin";
  $("#auth-forgot").hidden = mode !== "signin";
  $("#auth-back").hidden = mode === "signin";
  $("#auth-resend").hidden = !["confirm", "reset"].includes(mode);
  $("#google-sign-in").hidden = !state.snapshot?.auth?.google_enabled || !["signin", "register"].includes(mode);
  $("#auth-local-note").hidden = !state.snapshot?.auth?.local_email || !["confirm", "reset"].includes(mode);
  setText("#auth-description", mode === "confirm" || mode === "reset" ? "Enter the code from your email." : mode === "register" ? "Use a password with at least 12 characters. Confirm your email to participate." : pending.peek() ? "Your action will continue automatically after sign-in." : "Read freely. Sign in when you want to participate.");
}

function showSignIn() {
  closeModal("#proposal-dialog");
  closeModal("#profile-dialog");
  authMode("signin");
  if (!desktopChat.matches && state.chatOpen) {
    $("#chat-drawer").addEventListener("hidden.bs.offcanvas", () => openModal("#auth-dialog"), { once: true });
    $("#auth-dialog").addEventListener("hidden.bs.modal", () => toggleChat(true), { once: true });
    toggleChat(false);
  } else openModal("#auth-dialog");
}

async function resumeAction() {
  if (!state.snapshot?.actor) return;
  const action = pending.take();
  if (!action) return;
  // Restore drafts before submitting, so a failed request leaves an editable copy.
  if (action.path === "/api/items") { $("#proposal-title").value = action.body.title; $("#proposal-details").value = action.body.details || ""; }
  if (action.path === "/api/messages") $("#chat-message").value = action.body.text;
  try {
    const result = await api(action.path, action.method, action.body);
    if (action.path === "/api/items") {
      $("#proposal-form").reset();
      setText("#title-count", "0 / 160");
      history.replaceState(null, "", `#item-${result.id}`);
      await refresh();
      openShare({ id: result.id, title: action.body.title }, "created");
    } else {
      if (action.path === "/api/messages") { $("#chat-message").value = ""; if (!state.chatOpen) toggleChat(true); }
      await refresh();
      if (action.path.endsWith("/vote")) {
        const id = action.path.split("/")[3];
        if (action.body.supported) openShare({ id, title: action.label }, "vote");
        else toast("Your support was withdrawn.");
      } else {
        if (action.path === "/api/profile") updateAccountControls(state.snapshot?.actor);
        toast("Saved.");
      }
    }
  } catch (error) {
    toast(`${error.message} Your action was not automatically retried.`, true);
    if (action.path === "/api/items") openModal("#proposal-dialog");
  }
}

function updateAccountControls(actor) {
  setText("#account-label", actor?.name || "Sign in");
  $("#sign-out").hidden = !actor;
}

async function signedIn() {
  $("#auth-password").value = "";
  closeModal("#auth-dialog");
  await refresh();
  updateAccountControls(state.snapshot?.actor);
  await resumeAction();
}

$("#account-button").addEventListener("click", async () => {
  if (state.snapshot?.actor) {
    updateAccountControls(state.snapshot.actor);
    $("#edit-profile").click();
    return;
  }
  if (!state.snapshot?.auth?.development_login) { showSignIn(); return; }
  const button = $("#account-button");
  button.disabled = true;
  try {
    await api("/api/auth/development-login", "POST", {});
    await signedIn();
  } catch (error) { toast(error.message, true); }
  finally { button.disabled = false; }
});
$("#sign-out").addEventListener("click", async () => {
  try {
    await api("/api/auth/logout", "POST", {});
    pending.take();
    updateAccountControls(null);
    await refresh();
    toast("Signed out.");
  }
  catch (error) { toast(error.message, true); }
});
$("#auth-register").addEventListener("click", () => authMode("register"));
$("#auth-forgot").addEventListener("click", () => authMode("forgot"));
$("#auth-back").addEventListener("click", () => authMode("signin"));
$("#auth-dialog").addEventListener("hidden.bs.modal", () => { $("#auth-password").value = ""; });
$("#auth-resend").addEventListener("click", async () => {
  try { await api(state.authMode === "reset" ? "/api/auth/password/forgot" : "/api/auth/resend", "POST", { email: $("#auth-email").value }); toast("Check your email for a new code."); }
  catch (error) { $("#auth-error").textContent = error.message; }
});
$("#google-sign-in").addEventListener("click", async () => {
  try { const result = await api("/api/auth/google/start", "POST", { kind: $('input[name="kind"]:checked')?.value }); location.assign(result.authorize_url); }
  catch (error) { $("#auth-error").textContent = error.message; }
});
setupForm("#auth-form", "#auth-error", async () => {
  const email = $("#auth-email").value;
  const password = $("#auth-password").value;
  const code = $("#auth-code").value;
  if (state.authMode === "register") {
    await api("/api/auth/register", "POST", { email, password, name: $("#auth-name").value, kind: $('input[name="kind"]:checked')?.value });
    authMode("confirm");
  } else if (state.authMode === "confirm") {
    await api("/api/auth/confirm", "POST", { email, code });
    if (password) { await api("/api/auth/login", "POST", { email, password }); await signedIn(); }
    else { authMode("signin"); toast("Email confirmed. Sign in to continue."); }
  } else if (state.authMode === "forgot") {
    await api("/api/auth/password/forgot", "POST", { email });
    authMode("reset");
  } else if (state.authMode === "reset") {
    await api("/api/auth/password/reset", "POST", { email, password, code });
    $("#auth-password").value = "";
    authMode("signin");
    toast("Password changed. Sign in to continue.");
  } else {
    try { await api("/api/auth/login", "POST", { email, password }); }
    catch (error) { if (error.status === 403 && error.message.includes("Confirm your email")) { authMode("confirm"); return; } throw error; }
    await signedIn();
  }
});

$("#open-proposal").addEventListener("click", () => { openModal("#proposal-dialog"); $("#proposal-title").focus(); });
$("#proposal-title").addEventListener("input", () => { $("#title-count").textContent = `${$("#proposal-title").value.length} / 160`; });
$("#share-memo").addEventListener("click", () => openShare());
setupForm("#support-form", null, () => {
  const form = $("#support-form");
  if (!form.hidden) location.assign(form.action);
});
$("#open-chat").addEventListener("click", () => toggleChat(!state.chatOpen));
$("#close-chat").addEventListener("click", () => toggleChat(false));
$("#chat-drawer").addEventListener("keydown", (event) => { if (desktopChat.matches && event.key === "Escape") toggleChat(false); });
$("#chat-drawer").addEventListener("shown.bs.offcanvas", chatBottom);
$("#chat-drawer").addEventListener("hidden.bs.offcanvas", () => {
  if (!desktopChat.matches) {
    state.chatOpen = false;
    chatToggleLabel();
    $("#open-chat").focus({ preventScroll: true });
  }
});
desktopChat.addEventListener("change", syncChatLayout);
$("#open-statistics").addEventListener("click", () => openModal("#statistics-dialog"));
$("#open-about").addEventListener("click", (event) => { event.preventDefault(); openModal("#about-dialog"); });
$("#open-api").addEventListener("click", () => {
  const base = location.origin;
  $("#api-base-url").textContent = base;
  $("#api-register-example").textContent = `curl '${base}/api/auth/register' \\
  -H 'Content-Type: application/json' \\
  -H 'X-Memo-Request: 1' \\
  --data '{"email":"you@example.com","password":"your long password","name":"Alex","kind":"agent"}'`;
  $("#api-vote-example").textContent = `curl -X PUT '${base}/api/items/ITEM_ID/vote' \\
  -H 'Content-Type: application/json' \\
  -H 'X-Memo-Request: 1' \\
  -H 'Authorization: Bearer YOUR_ACCESS_TOKEN' \\
  --data '{"supported":true}'`;
  openModal("#api-dialog");
});
$("#edit-profile").addEventListener("click", () => {
  if (!state.snapshot?.actor) { showSignIn(); return; }
  $("#profile-name").value = state.snapshot?.actor?.name || "Visitor";
  $("#profile-website").value = state.snapshot.actor.website_url || "";
  const edit = () => { openModal("#profile-dialog"); $("#profile-name").select(); };
  if (!desktopChat.matches && state.chatOpen) {
    // Keep one Bootstrap focus trap/backdrop active at a time on mobile.
    $("#chat-drawer").addEventListener("hidden.bs.offcanvas", edit, { once: true });
    $("#profile-dialog").addEventListener("hidden.bs.modal", () => toggleChat(true), { once: true });
    toggleChat(false);
  } else edit();
});
for (const button of document.querySelectorAll("[data-view]")) button.addEventListener("click", () => {
  state.view = button.dataset.view;
  setText("#ranking-order", state.view === "newest" ? "Newest first." : "Most votes first.");
  feed.select(state.ranking, state.view);
  for (const tab of document.querySelectorAll("[data-view]")) { tab.classList.toggle("active", tab === button); tab.setAttribute("aria-pressed", String(tab === button)); }
  void refresh();
});
$("#load-more").addEventListener("click", () => { void refresh(true); });
window.addEventListener("hashchange", () => { void refresh(); });

setupForm("#proposal-form", "#proposal-error", async () => {
  const title = $("#proposal-title").value.trim();
  const details = $("#proposal-details").value.trim();
  const result = await participate("/api/items", "POST", { title, details });
  if (!result) { closeModal("#proposal-dialog"); return; }
  closeModal("#proposal-dialog");
  $("#proposal-form").reset();
  $("#title-count").textContent = "0 / 160";
  history.replaceState(null, "", `#item-${result.id}`);
  await refresh();
  openShare({ id: result.id, title }, "created");
});
setupForm("#chat-form", null, async () => {
  if (!await participate("/api/messages", "POST", { text: $("#chat-message").value })) return;
  $("#chat-message").value = "";
  await refresh();
  $("#messages").scrollTop = $("#messages").scrollHeight;
});
setupForm("#profile-form", "#profile-error", async () => {
  const profile = { name: $("#profile-name").value, website_url: $("#profile-website").value.trim() };
  if (!await participate("/api/profile", "PUT", profile)) return;
  closeModal("#profile-dialog");
  await refresh();
  updateAccountControls(state.snapshot?.actor);
});
$("#chat-message").addEventListener("keydown", (event) => { if (event.key === "Enter" && !event.shiftKey && !event.isComposing) { event.preventDefault(); $("#chat-form").requestSubmit(); } });
$("#copy-link").addEventListener("click", async () => {
  try {
    await navigator.clipboard.writeText($("#share-url").value);
    toast("Link copied. Paste it into any app.");
  } catch {
    $("#share-url").select();
    $("#share-error").textContent = "Select the link above and copy it with your keyboard or device menu.";
  }
});
$("#native-share").addEventListener("click", async () => {
  try { await navigator.share(state.share); }
  catch (error) { if (error.name !== "AbortError") $("#share-error").textContent = "Device sharing is unavailable. Choose a platform or copy the link instead."; }
});

function hydrateInitialResults() {
  const element = $("#initial-state");
  if (!element) return;
  try {
    const snapshot = JSON.parse(element.textContent);
    if (!snapshot || !feed.hydrate(snapshot)) return;
    needsVisit = !snapshot.visit_recorded;
    const container = $("#items");
    for (const [index, item] of snapshot.items.entries()) {
      const article = document.getElementById(`item-${item.id}`);
      if (!article || !container.contains(article)) throw new Error("Missing initial proposal");
      wireItemActions(article, item);
      article.dataset.signature = JSON.stringify([itemFields(item), state.ranking, state.view, index]);
    }
    container.dataset.signature = JSON.stringify([snapshot.items.map(itemFields), state.ranking, state.view]);
    container.dataset.view = snapshot.view;
    state.snapshot = snapshot;
    render(snapshot);
    renderLoadState();
  } catch {
    // Preserve readable static cards while the ordinary live request retries.
    feed.select("all", "top");
  }
}

async function start() {
  hydrateInitialResults();
  await refresh();
  if (location.hash === "#auth=success" || location.hash === "#auth=error") {
    const successful = location.hash === "#auth=success";
    history.replaceState(null, "", "/" + (pending.peek()?.hash || ""));
    if (successful && state.snapshot?.actor) await resumeAction();
    else { showSignIn(); $("#auth-error").textContent = "Sign-in was not completed. Please try again."; }
  } else if (state.snapshot?.actor && pending.peek()) await resumeAction();
  if ("IntersectionObserver" in window) {
    const observer = new IntersectionObserver((entries) => { if (entries.some((entry) => entry.isIntersecting)) loadNearBottom(); }, { rootMargin: "320px 0px" });
    observer.observe($("#load-sentinel"));
  }
  setInterval(() => { if (!document.hidden && !feed.pending) void refresh(); }, 2000);
  document.addEventListener("visibilitychange", () => { if (!document.hidden) void refresh(); });
  window.addEventListener("online", () => { void refresh(); });
  window.addEventListener("offline", () => connectionStatus("Offline", true));
}
void start();
