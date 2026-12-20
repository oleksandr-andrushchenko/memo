// Keep only explicit user actions across sign-in, never credentials.
export class PendingActions {
  constructor(storage = () => globalThis.sessionStorage, clock = Date.now) {
    this.storage = storage;
    this.clock = clock;
    this.key = "memo.pending-action";
    this.memory = null;
  }
  access() { return typeof this.storage === "function" ? this.storage() : this.storage; }
  save(method, path, body, label = "", hash = "") {
    const action = { method, path, body, label: String(label).slice(0, 160), hash: /^#item-[a-f0-9]{32}$/.test(hash) ? hash : "", at: this.clock() };
    if (!this.valid(action)) throw new Error("Unsupported pending action");
    // Some browsers deny storage access entirely. Same-page sign-in still works.
    this.memory = JSON.stringify(action);
    try { this.access()?.setItem(this.key, this.memory); } catch { /* Use the in-memory draft. */ }
  }
  valid(action) {
    if (!action || !action.body || typeof action.body !== "object" || Array.isArray(action.body)
        || !Number.isFinite(action.at) || this.clock() - action.at > 15 * 60 * 1000 || action.at > this.clock() + 1000
        || typeof action.label !== "string" || action.label.length > 160
        || (action.hash !== "" && !/^#item-[a-f0-9]{32}$/.test(action.hash))) return false;
    const text = (value, max) => typeof value === "string" && value.length > 0 && value.length <= max;
    let keys;
    if (action.method === "POST" && action.path === "/api/items" && text(action.body.title, 160)
        && (action.body.details === undefined || typeof action.body.details === "string" && action.body.details.length <= 1000)) keys = ["title", "details"];
    else if (action.method === "POST" && action.path === "/api/messages" && text(action.body.text, 500)
        && (action.body.reply_to === undefined || Number.isSafeInteger(action.body.reply_to) && action.body.reply_to > 0
          || typeof action.body.reply_to === "string" && /^\d{16}#[a-f0-9]{32}$/.test(action.body.reply_to))) keys = ["text", "reply_to"];
    else if (action.method === "PUT" && /^\/api\/items\/[a-f0-9]{32}\/vote$/.test(action.path)
        && typeof action.body.supported === "boolean") keys = ["supported"];
    else if (action.method === "PUT" && action.path === "/api/profile" && text(action.body.name, 32)
        && (action.body.website_url === undefined || typeof action.body.website_url === "string" && action.body.website_url.length <= 2048)) keys = ["name", "website_url"];
    else return false;
    return Object.keys(action.body).every((key) => keys.includes(key));
  }
  clear() {
    this.memory = null;
    try { this.access()?.removeItem(this.key); } catch { /* Storage may be unavailable. */ }
  }
  peek() {
    let saved = this.memory;
    try { saved = this.access()?.getItem(this.key) ?? saved; } catch { /* Use the in-memory draft. */ }
    try { const action = JSON.parse(saved); if (this.valid(action)) return action; } catch { /* Discard invalid state. */ }
    this.clear();
    return null;
  }
  take() { const action = this.peek(); this.clear(); return action; }
}
