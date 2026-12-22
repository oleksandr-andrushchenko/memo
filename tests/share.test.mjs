import assert from "node:assert/strict";
import test from "node:test";
import { itemURL, sharingText, shareTargets } from "../static/share.mjs";

test("social links encode proposal text and deep links without corrupting parameters", () => {
  const text = 'I support: “A & B / progress? #yes”';
  const url = "https://memo.example/#item-abcd";
  const targets = shareTargets(text, url);
  assert.equal(targets.length, 9);
  const telegram = new URL(targets.find(([name]) => name === "Telegram")[1]);
  assert.equal(telegram.searchParams.get("text"), text);
  assert.equal(telegram.searchParams.get("url"), url);
  const bluesky = new URL(targets.find(([name]) => name === "Bluesky")[1]);
  assert.equal(bluesky.searchParams.get("text"), `${text}\n${url}`);
  for (const [, href] of targets) assert.ok(["https:", "mailto:"].includes(new URL(href).protocol));
});

test("proposal and vote shares have stable item links and accurate wording", () => {
  assert.equal(itemURL("https://memo.example/#old", "abcd"), "https://memo.example/#item-abcd");
  assert.equal(itemURL("https://memo.example/#old"), "https://memo.example/");
  assert.match(sharingText({ title: "Open reports" }, "vote"), /^I support:/);
  assert.match(sharingText({ title: "Open reports" }, "created"), /^I proposed:/);
  assert.match(sharingText(null, "item", { title: "How should humans and AI live together?", project_name: "Human–AI Memorandum" }), /How should humans and AI live together.*Human–AI Memorandum/);
});
