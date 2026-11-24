import assert from "node:assert/strict";
import test from "node:test";
import { PendingActions } from "../static/auth.mjs";

function storage() {
  const values = new Map();
  return { getItem: (key) => values.get(key) || null, setItem: (key, value) => values.set(key, value), removeItem: (key) => values.delete(key) };
}

test("a pending vote survives redirect state and is consumed exactly once", () => {
  const store = storage();
  const pending = new PendingActions(store, () => 1000);
  const id = "a".repeat(32);
  pending.save("PUT", `/api/items/${id}/vote`, { supported: true }, "A useful proposal", `#item-${id}`);
  const reloaded = new PendingActions(store, () => 2000);
  assert.equal(reloaded.peek().body.supported, true);
  assert.equal(reloaded.take().hash, `#item-${id}`);
  assert.equal(reloaded.take(), null);
});

test("drafts survive sign-in but credentials and arbitrary API mutations are never queued", () => {
  const pending = new PendingActions(storage(), () => 1000);
  pending.save("POST", "/api/items", { title: "A proposal", details: "Draft context" });
  assert.equal(pending.peek().body.details, "Draft context");
  assert.throws(() => pending.save("POST", "/api/auth/login", { email: "a@example.test", password: "secret" }));
  assert.throws(() => pending.save("POST", "/api/items", { title: "Draft", password: "secret" }));
});

test("expired or invalid pending state cannot replay an action", () => {
  const store = storage();
  const pending = new PendingActions(store, () => 1000);
  pending.save("POST", "/api/messages", { text: "A draft" });
  assert.equal(new PendingActions(store, () => 4000000).take(), null);
  store.setItem("memo.pending-action", "invalid JSON");
  assert.equal(pending.take(), null);
});

test("blocked storage preserves a same-page action without breaking sign-in", () => {
  const pending = new PendingActions(() => { throw new Error("Storage denied"); }, () => 1000);
  pending.save("POST", "/api/messages", { text: "A retained draft" });
  assert.equal(pending.take().body.text, "A retained draft");
  assert.equal(pending.take(), null);
});

test("pending actions expire after fifteen minutes and preserve explicit withdrawal", () => {
  const store = storage();
  const pending = new PendingActions(store, () => 1000);
  pending.save("PUT", `/api/items/${"a".repeat(32)}/vote`, { supported: false });
  assert.equal(new PendingActions(store, () => 900999).peek().body.supported, false);
  assert.equal(new PendingActions(store, () => 901001).take(), null);
});

test("malformed saved action types cannot execute or persist credentials", () => {
  const pending = new PendingActions(storage(), () => 1000);
  for (const body of [{}, { supported: "false" }, { supported: null }, { supported: true, password: "secret" }]) {
    assert.throws(() => pending.save("PUT", `/api/items/${"a".repeat(32)}/vote`, body));
  }
  for (const body of [{ title: {} }, { title: "A proposal", details: [] }, { title: "x".repeat(161) }]) {
    assert.throws(() => pending.save("POST", "/api/items", body));
  }
});
