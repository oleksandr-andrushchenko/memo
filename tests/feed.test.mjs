import assert from "node:assert/strict";
import test from "node:test";
import { LiveFeed } from "../static/feed.mjs";

function catalog(size = 35) {
  return Array.from({ length: size }, (_, index) => ({
    id: String(index).padStart(5, "0"), human_votes: size - index, agent_votes: index,
    total_votes: size, created_at: "2026-10-26T00:00:00Z", supported: false,
  }));
}

function snapshot(items, { ranking, view, offset, limit }, messages = []) {
  const key = ranking === "all" ? "total_votes" : `${ranking}_votes`;
  const sorted = [...items].sort((a, b) => b[key] - a[key] || a.id.localeCompare(b.id));
  return { items: sorted.slice(offset, offset + limit).map((item) => ({ ...item })),
    total_items: items.length, has_more: offset + limit < items.length,
    offset, limit, ranking, view, messages };
}

test("scrolling loads more and live refresh updates the entire loaded list and chat", async () => {
  const items = catalog();
  const messages = [];
  const feed = new LiveFeed(async (options) => snapshot(items, options, [...messages]));
  assert.equal((await feed.refresh()).items.length, 10);
  assert.equal((await feed.loadMore()).items.length, 20);
  items[25].human_votes = 99;
  items[25].supported = true;
  messages.push({ id: "new", text: "Live message" });
  const updated = await feed.refresh();
  assert.equal(updated.items.length, 20, "refresh must retain the loaded window");
  assert.equal(updated.items[0].id, items[25].id);
  assert.equal(updated.items[0].supported, true);
  assert.equal(updated.messages[0].text, "Live message");
  await feed.loadMore();
  const last = await feed.loadMore();
  assert.equal(last.items.length, 35);
  assert.equal(new Set(last.items.map((item) => item.id)).size, 35);
  assert.equal(last.has_more, false);
  assert.equal(await feed.loadMore(), null);
});

test("late responses cannot overwrite a newly selected ranking", async () => {
  const requests = [];
  const feed = new LiveFeed((options) => new Promise((resolve) => requests.push({ options, resolve })));
  const old = feed.refresh();
  feed.select("agent", "top");
  const current = feed.refresh();
  requests[1].resolve(snapshot(catalog(), requests[1].options));
  const selected = await current;
  requests[0].resolve(snapshot(catalog(), requests[0].options));
  assert.equal(await old, null);
  assert.equal(feed.snapshot, selected);
  assert.equal(feed.snapshot.ranking, "agent");
  assert.equal(feed.pending, false);
});

test("overlapping scroll callbacks load only one batch", async () => {
  let finish;
  const feed = new LiveFeed(async (options) => snapshot(catalog(), options));
  await feed.refresh();
  feed.fetchSnapshot = (options) => new Promise((resolve) => { finish = () => resolve(snapshot(catalog(), options)); });
  const next = feed.loadMore();
  assert.equal(await feed.loadMore(), null);
  assert.equal(feed.limit, 20);
  finish();
  assert.equal((await next).items.length, 20);
});

test("a failed load retains existing rows and retries the same batch", async () => {
  const fetch = async (options) => snapshot(catalog(), options);
  const feed = new LiveFeed(fetch);
  const original = await feed.refresh();
  feed.fetchSnapshot = async () => { throw new Error("Offline"); };
  await assert.rejects(feed.loadMore(), /Offline/);
  assert.equal(feed.snapshot, original);
  assert.equal(feed.limit, 10);
  assert.equal(feed.pending, false);
  assert.ok(feed.loadError);
  feed.fetchSnapshot = fetch;
  assert.equal((await feed.loadMore()).items.length, 20);
  assert.equal(feed.loadError, null);
});

test("changing views resets scrolling depth; a newer refresh wins over an older poll", async () => {
  const requests = [];
  const feed = new LiveFeed(async (options) => snapshot(catalog(), options));
  await feed.refresh();
  await feed.loadMore();
  feed.select("human", "all");
  assert.equal(feed.limit, 10);
  feed.fetchSnapshot = (options) => new Promise((resolve) => requests.push({ options, resolve }));
  const oldPoll = feed.refresh();
  const postVote = feed.refresh();
  const items = catalog();
  items[0].human_votes += 1;
  requests[1].resolve(snapshot(items, requests[1].options));
  await postVote;
  requests[0].resolve(snapshot(catalog(), requests[0].options));
  assert.equal(await oldPoll, null);
  assert.equal(feed.snapshot.items[0].human_votes, 36);
});

test("large loaded windows use bounded responses, deduplicate, and keep global order", async () => {
  const requests = [];
  const items = catalog(1500);
  const feed = new LiveFeed(async (options) => { requests.push(options); return snapshot(items, options); }, 1000);
  await feed.refresh();
  const loaded = await feed.loadMore();
  assert.deepEqual(requests.slice(1).map(({ offset, limit }) => [offset, limit]), [[0, 1000], [1000, 1000]]);
  assert.equal(loaded.items.length, 1500);
  assert.equal(loaded.has_more, false);
  assert.equal(loaded.items[1499].id, "01499");
});

test("an outdated API cannot cause an endless automatic loading loop", async () => {
  const feed = new LiveFeed(async () => ({ items: catalog(10), total_items: 30 }));
  await assert.rejects(feed.refresh(), /API needs updating/);
  assert.equal(feed.pending, false);
  assert.equal(feed.snapshot, null);
});

test("static first page hydrates without fetching and other tabs load on demand", async () => {
  const items = catalog(25);
  const calls = [];
  const feed = new LiveFeed(async (options) => { calls.push(options); return snapshot(items, options); });
  feed.select("all", "top");
  const initial = snapshot(items, { ranking: "all", view: "top", offset: 0, limit: 10 });
  assert.equal(feed.hydrate(initial), true);
  assert.equal(calls.length, 0);
  assert.equal(feed.snapshot.items.length, 10);
  assert.equal((await feed.loadMore()).items.length, 20);
  assert.equal(calls.length, 1);
  assert.equal(calls[0].view, "top");
  feed.select("all", "newest");
  assert.equal(feed.snapshot, null);
  assert.equal(calls.length, 1);
  await feed.refresh();
  assert.equal(calls[1].view, "newest");
  assert.equal(calls[1].limit, 10);
  assert.equal(feed.hydrate(initial), false, "a different tab must not reuse the top snapshot");
});

test("ranked scroll follows the cursor and the next poll refreshes the full window", async () => {
  const calls = [];
  const items = catalog();
  const feed = new LiveFeed(async (options) => {
    calls.push(options);
    return { ...snapshot(items, { ...options, offset: options.cursor ? 10 : 0 }), next_cursor: "continue" };
  });
  await feed.refresh();
  assert.equal((await feed.loadMore()).items.length, 20);
  assert.equal(calls[1].cursor, "continue");
  assert.equal(calls[1].limit, 10);
  assert.equal(calls[1].offset, undefined);
  await feed.refresh();
  assert.equal(calls[2].limit, 20);
  assert.equal(calls[2].offset, 0);
});

test("Common ground retains the server order even when the second item has more votes", async () => {
  const items = catalog(2);
  items[1].total_votes = 100;
  const feed = new LiveFeed(async options => ({ ...options, items, total_items: 2, has_more: false }));
  feed.select("all", "common");
  assert.deepEqual((await feed.refresh()).items.map(item => item.id), ["00000", "00001"]);
});
