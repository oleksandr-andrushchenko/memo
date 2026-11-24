// Dependency-free Chrome DevTools smoke tests against an isolated local database.
import assert from "node:assert/strict";
import { spawn, execFileSync } from "node:child_process";
import { once } from "node:events";
import { mkdtemp, mkdir, rm, writeFile, readdir, readFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { resolve, join } from "node:path";
import { fileURLToPath } from "node:url";
import { setTimeout as delay } from "node:timers/promises";

const root = fileURLToPath(new URL("../", import.meta.url));
const python = process.env.PYTHON || "python3";
const environment = { ...process.env, PYTHONPATH: resolve(root, "shared"), STORAGE_BACKEND: "sqlite", AUTH_PROVIDER: "local", GOOGLE_SIGN_IN_ENABLED: "false", APP_STAGE: "local", ALLOWED_ORIGIN: "", ALLOWED_HOSTS: "" };
const scratch = await mkdtemp(join(tmpdir(), "memo-browser-"));
const db = join(scratch, "test.sqlite3");
environment.EMAIL_FILES_DIR = join(scratch, "emails");
let server;
let chrome;
let cdp;


async function confirmationCode(email) {
  for (const filename of await readdir(environment.EMAIL_FILES_DIR)) {
    const message = await readFile(join(environment.EMAIL_FILES_DIR, filename), "utf8");
    if (message.includes(`To: ${email}`)) return message.match(/confirmation code is: ([0-9]{6})/)[1];
  }
  throw new Error("Confirmation email not found");
}

async function apiAccount(url, email) {
  const credentials = { email, password: "a long browser test password", kind: "agent" };
  const request = async (path, body) => {
    const response = await fetch(url + path, { method: "POST", headers: { "Content-Type": "application/json", "X-Memo-Request": "1" }, body: JSON.stringify(body) });
    assert.equal(response.status, 200);
    return response.json();
  };
  await request("/api/auth/register", credentials);
  await request("/api/auth/confirm", { email, code: await confirmationCode(email) });
  return { credentials, login: await request("/api/auth/login", credentials) };
}

function outputMatch(child, pattern, label) {
  return new Promise((resolveMatch, reject) => {
    let output = "";
    const timer = setTimeout(() => reject(new Error(`${label} did not start in time.\n${output}`)), 15000);
    const accept = (chunk) => {
      output = (output + chunk.toString()).slice(-12000);
      const match = output.match(pattern);
      if (match) { clearTimeout(timer); resolveMatch(match[1]); }
    };
    child.stdout.on("data", accept);
    child.stderr.on("data", accept);
    child.once("error", (error) => { clearTimeout(timer); reject(new Error(`${label}: ${error.message}`)); });
    child.once("exit", (code) => { clearTimeout(timer); reject(new Error(`${label} exited (${code}).\n${output}`)); });
  });
}

class DevTools {
  constructor(socket) {
    this.socket = socket;
    this.serial = 0;
    this.pending = new Map();
    this.exceptions = [];
    socket.addEventListener("message", (event) => {
      const message = JSON.parse(event.data);
      if (message.method === "Runtime.exceptionThrown") this.exceptions.push(message.params.exceptionDetails);
      const request = this.pending.get(message.id);
      if (!request) return;
      clearTimeout(request.timer);
      this.pending.delete(message.id);
      if (message.error) request.reject(new Error(message.error.message));
      else request.resolve(message.result);
    });
  }

  send(method, params = {}, sessionId) {
    return new Promise((resolveResult, reject) => {
      const id = ++this.serial;
      const timer = setTimeout(() => { this.pending.delete(id); reject(new Error(`DevTools timed out: ${method}`)); }, 12000);
      this.pending.set(id, { resolve: resolveResult, reject, timer });
      this.socket.send(JSON.stringify({ id, method, params, ...(sessionId ? { sessionId } : {}) }));
    });
  }

  async page(url, browserContextId, initScript) {
    const { targetId } = await this.send("Target.createTarget", { url: "about:blank", ...(browserContextId ? { browserContextId } : {}) });
    const { sessionId } = await this.send("Target.attachToTarget", { targetId, flatten: true });
    await this.send("Runtime.enable", {}, sessionId);
    await this.send("Page.enable", {}, sessionId);
    if (initScript) {
      await this.send("Emulation.setDeviceMetricsOverride", { width: 1280, height: 900, deviceScaleFactor: 1, mobile: false }, sessionId);
      await this.send("Page.addScriptToEvaluateOnNewDocument", { source: initScript }, sessionId);
    }
    await this.send("Page.navigate", { url }, sessionId);
    return sessionId;
  }

  async evaluate(session, expression) {
    const result = await this.send("Runtime.evaluate", { expression, awaitPromise: true, returnByValue: true, userGesture: true }, session);
    if (result.exceptionDetails) throw new Error(result.exceptionDetails.exception?.description || result.exceptionDetails.text);
    return result.result.value;
  }

  async until(session, expression, description) {
    const deadline = Date.now() + 10000;
    while (Date.now() < deadline) {
      if (await this.evaluate(session, expression)) return;
      await delay(100);
    }
    throw new Error(`Browser check timed out: ${description}`);
  }
}

async function stop(child) {
  if (!child?.pid || child.exitCode !== null || child.signalCode !== null) return;
  const exited = once(child, "exit");
  child.kill("SIGTERM");
  await Promise.race([exited, delay(2000)]);
  if (child.exitCode === null && child.signalCode === null) { child.kill("SIGKILL"); await exited; }
}

try {
  execFileSync(python, ["-m", "memo.cli", "--db", db, "seed"], { cwd: root, env: environment });
  server = spawn(python, ["-m", "memo.server", "--port", "0", "--db", db], { cwd: root, env: environment, stdio: ["ignore", "pipe", "pipe"] });
  const url = await outputMatch(server, /(http:\/\/localhost:\d+)/, "Local server");
  const binary = process.env.CHROME_BIN || (process.platform === "darwin" ? "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" : "google-chrome");
  const flags = ["--headless=new", "--disable-gpu", "--disable-dev-shm-usage", "--no-first-run", "--no-default-browser-check", "--disable-background-networking", "--remote-debugging-port=0", `--user-data-dir=${join(scratch, "chrome")}`, "about:blank"];
  if (process.env.CHROME_NO_SANDBOX === "1") flags.unshift("--no-sandbox");
  chrome = spawn(binary, flags, { stdio: ["ignore", "pipe", "pipe"] });
  const websocketURL = await outputMatch(chrome, /DevTools listening on (ws:\/\/\S+)/, "Chrome");
  const socket = new WebSocket(websocketURL);
  await new Promise((resolveOpen, reject) => { socket.addEventListener("open", resolveOpen, { once: true }); socket.addEventListener("error", reject, { once: true }); });
  cdp = new DevTools(socket);
  const page = await cdp.page(url, undefined, `
    const originalFetch = window.fetch.bind(window);
    window.__requestedViews = [];
    let held = false;
    const gate = new Promise(resolve => { window.__releaseResults = resolve; });
    window.fetch = async (...args) => {
      const requestURL = new URL(args[0], location.href);
      if (requestURL.pathname === '/api/state') window.__requestedViews.push(requestURL.searchParams.get('view'));
      if (!held && new URL(args[0], location.href).pathname === '/api/state') {
        held = true;
        await gate;
      }
      return originalFetch(...args);
    };
    document.addEventListener('DOMContentLoaded', () => {
      window.__initialCards = [...document.querySelectorAll('#items .item-card')];
      const elements = ['#memo-title', '#memo-purpose'].map(selector => document.querySelector(selector));
      window.__intro = {
        before: elements.map(element => ({ text: element.textContent, left: element.getBoundingClientRect().left, top: element.getBoundingClientRect().top })),
        mutations: 0
      };
      for (const element of elements) new MutationObserver(records => { window.__intro.mutations += records.length; }).observe(element, { childList: true, characterData: true, subtree: true });
    });
  `);
  await cdp.until(page, "Boolean(window.__intro)", "introduction before live data");
  assert.equal(await cdp.evaluate(page, "document.querySelectorAll('#items .item-card').length"), 10, "first-page cards must exist before the results API responds");
  assert.equal(await cdp.evaluate(page, `(() => {
    const card = document.querySelector('#items .item-card');
    return ['.item-rank', '.item-title', '.vote-button'].every(selector => card.querySelector(selector).checkVisibility())
      && ['.vote-breakdown', '.item-meta', '.item-share'].every(selector => !card.querySelector(selector).checkVisibility());
  })()`), true, "initial cards show only rank, title, and vote button");
  await cdp.evaluate(page, "document.querySelector('#items .item-summary').click()");
  assert.equal(await cdp.evaluate(page, "document.querySelector('#items .item-meta').checkVisibility()"), true, "title reveals item information");
  assert.equal(await cdp.evaluate(page, "document.querySelector('#stat-votes').textContent"), "10", "initial HTML must contain vote statistics");
  await cdp.evaluate(page, "window.__releaseResults()");
  await cdp.until(page, "document.querySelector('#connection-status')?.textContent === 'Live'", "initial data");
  assert.equal(await cdp.evaluate(page, "window.__initialCards.every((card, index) => document.querySelectorAll('#items .item-card')[index] === card)"), true, "hydration and the first unchanged live response must reuse static cards");
  assert.equal(await cdp.evaluate(page, "document.querySelector('#items .item-content').open"), true, "hydration retains expanded details");
  await cdp.evaluate(page, "document.querySelector('#items .item-summary').click()");
  assert.equal(await cdp.evaluate(page, "document.querySelector('#items .item-meta').checkVisibility()"), false, "clicking the title again hides item information");
  await cdp.evaluate(page, "document.activeElement.blur()");
  assert.equal(await cdp.evaluate(page, "window.__requestedViews.every(view => view === 'top')"), true, "other tabs must not preload");
  const intro = await cdp.evaluate(page, `({ ...window.__intro, after: ['#memo-title', '#memo-purpose'].map(selector => { const element = document.querySelector(selector); return { text: element.textContent, left: element.getBoundingClientRect().left, top: element.getBoundingClientRect().top }; }) })`);
  assert.equal(intro.mutations, 0, "initial live data must not rewrite the heading or description");
  intro.before.forEach((before, index) => {
    assert.equal(intro.after[index].text, before.text);
    assert.ok(Math.abs(intro.after[index].left - before.left) <= 1, "loading results must not shift the introduction sideways");
    assert.ok(Math.abs(intro.after[index].top - before.top) <= 1, "loading results must not shift the introduction vertically");
  });
  await cdp.until(page, "Boolean(window.bootstrap)", "Bootstrap bundle");
  for (const [button, dialog] of [["open-statistics", "statistics-dialog"], ["open-about", "about-dialog"]]) {
    await cdp.evaluate(page, `document.querySelector('#${button}').click()`);
    await cdp.until(page, `document.querySelector('#${dialog}').classList.contains('show')`, `open ${dialog} from header`);
    await cdp.evaluate(page, `document.querySelector('#${dialog} [data-bs-dismiss="modal"]').click()`);
    await cdp.until(page, `!document.querySelector('#${dialog}').classList.contains('show') && !document.querySelector('.modal-backdrop')`, `close ${dialog}`);
  }
  assert.equal(await cdp.evaluate(page, "document.querySelector('#open-chat').getAttribute('aria-expanded')"), "false");
  await cdp.evaluate(page, "document.querySelector('#open-chat').click()");
  await cdp.until(page, "document.querySelector('#open-chat').getAttribute('aria-expanded') === 'true' && (matchMedia('(min-width: 992px)').matches || document.querySelector('#chat-drawer').classList.contains('show'))", "open responsive chat");
  await cdp.evaluate(page, "document.querySelector('#close-chat').click()");
  await cdp.until(page, "document.querySelector('#open-chat').getAttribute('aria-expanded') === 'false' && !document.querySelector('#chat-drawer').classList.contains('show')", "close responsive chat");
  assert.equal(await cdp.evaluate(page, "document.querySelector('#statistics-content').classList.contains('show')"), false);
  assert.match(await cdp.evaluate(page, "document.querySelector('#memo-title').textContent"), /Memorandum between/);
  assert.equal(await cdp.evaluate(page, "document.querySelector('#stat-votes').textContent"), "10");
  assert.equal(await cdp.evaluate(page, "document.querySelector('#connection-status').textContent"), "Live");
  await cdp.evaluate(page, "document.querySelector('#load-sentinel').scrollIntoView({block: 'center'})");
  await cdp.until(page, "document.querySelectorAll('#items .item-card').length >= 20", "automatic proposal loading on scroll");
  await delay(2200);
  assert.equal(await cdp.evaluate(page, "window.__intro.mutations"), 0, "polling must not rewrite the introduction");
  assert.equal(await cdp.evaluate(page, "document.querySelectorAll('#items .item-card').length >= 20"), true, "live refresh must retain loaded proposals");
  await cdp.evaluate(page, "window.scrollTo({ top: 0, behavior: 'instant' })");

  for (const view of ["newest", "all", "top"]) {
    const before = await cdp.evaluate(page, "window.scrollTo({ top: 100, behavior: 'instant' }); window.scrollY");
    await cdp.evaluate(page, `document.querySelector('[data-view="${view}"]').click()`);
    await cdp.until(page, `document.querySelector('#items').dataset.view === '${view}'`, `render ${view} without scrolling`);
    const after = await cdp.evaluate(page, "window.scrollY");
    assert.ok(Math.abs(after - before) <= 1, `switching to ${view} must preserve page position (${before} -> ${after})`);
  }
  await cdp.evaluate(page, "window.scrollTo({ top: 0, behavior: 'instant' })");

  await cdp.evaluate(page, `document.querySelector('#open-proposal').click(); document.querySelector('#proposal-title').value = 'Publish <img src=x onerror=alert(1)> progress reports.'; document.querySelector('#proposal-details').value = 'Keep it clear & public.'; document.querySelector('#proposal-form').requestSubmit();`);
  await cdp.until(page, "document.querySelector('#auth-dialog').classList.contains('show')", "sign-in required to propose");
  await cdp.evaluate(page, "document.querySelector('#auth-register').click(); document.querySelector('#auth-email').value = 'browser@example.test'; document.querySelector('#auth-password').value = 'a long browser test password'; document.querySelector('#auth-name').value = 'Browser tester'; document.querySelector('#auth-kind-human').checked = true; document.querySelector('#auth-form').requestSubmit();");
  await cdp.until(page, "document.querySelector('#auth-title').textContent === 'Confirm your email'", "email confirmation step");
  const code = await confirmationCode("browser@example.test");
  await cdp.evaluate(page, `document.querySelector('#auth-code').value = '${code}'; document.querySelector('#auth-form').requestSubmit();`);
  await cdp.until(page, "document.querySelector('#share-dialog').classList.contains('show')", "proposal resumes automatically after confirmation");
  assert.equal(await cdp.evaluate(page, "document.querySelectorAll('#share-platforms a').length"), 9);
  assert.match(await cdp.evaluate(page, "document.querySelector('#share-preview').textContent"), /^I proposed:/);
  const item = await cdp.evaluate(page, "document.querySelector('#share-url').value.split('#item-')[1]");
  assert.match(item, /^[a-f0-9]{32}$/);
  assert.equal(await cdp.evaluate(page, `document.querySelector('#item-${item} .item-content').open`), false, "new proposals start collapsed");
  await cdp.evaluate(page, "bootstrap.Modal.getInstance(document.querySelector('#share-dialog')).hide()");
  assert.equal(await cdp.evaluate(page, "document.querySelectorAll('#items img').length"), 0, "proposal text must not execute as HTML");
  await cdp.until(page, "!document.querySelector('.modal-backdrop')", "share dialog closed before keyboard interaction");
  await cdp.evaluate(page, `document.querySelector('#item-${item} .item-summary').focus()`);
  await cdp.send("Input.dispatchKeyEvent", { type: "keyDown", key: "Enter", code: "Enter", windowsVirtualKeyCode: 13, text: "\r" }, page);
  await cdp.send("Input.dispatchKeyEvent", { type: "keyUp", key: "Enter", code: "Enter", windowsVirtualKeyCode: 13 }, page);
  assert.equal(await cdp.evaluate(page, `document.querySelector('#item-${item} .item-details').checkVisibility()`), true, "keyboard expands proposal context");

  await cdp.evaluate(page, `document.querySelector('#item-${item} .vote-button').click()`);
  await cdp.until(page, "document.querySelector('#share-dialog').classList.contains('show')", "vote share prompt");
  assert.match(await cdp.evaluate(page, "document.querySelector('#share-preview').textContent"), /^I support:/);
  await cdp.evaluate(page, "bootstrap.Modal.getInstance(document.querySelector('#share-dialog')).hide()");
  await cdp.until(page, "document.querySelector('#stat-votes').textContent === '11'", "human counter");
  assert.equal(await cdp.evaluate(page, `document.querySelector('#item-${item} .item-content').open`), true, "voting and rerender retain expanded details");
  await cdp.evaluate(page, `document.querySelector('#item-${item} .vote-button').click()`);
  await cdp.until(page, "document.querySelector('#stat-votes').textContent === '10'", "vote withdrawal");
  assert.equal(await cdp.evaluate(page, "document.querySelector('#share-dialog').classList.contains('show')"), false, "withdrawal does not prompt sharing");

  await cdp.evaluate(page, "document.querySelector('#open-chat').click()");
  await cdp.until(page, "matchMedia('(min-width: 992px)').matches || document.querySelector('#chat-drawer').classList.contains('show')", "chat before profile edit");
  await cdp.evaluate(page, "document.querySelector('#edit-profile').click()");
  await cdp.until(page, "document.querySelector('#profile-dialog').classList.contains('show')", "profile modal after drawer closes");
  await cdp.evaluate(page, "document.querySelector('#profile-name').value = 'Browser tester'; document.querySelector('#profile-form').requestSubmit();");
  await cdp.until(page, "!document.querySelector('#profile-dialog').classList.contains('show')", "profile save");
  await cdp.until(page, "matchMedia('(min-width: 992px)').matches || document.querySelector('#chat-drawer').classList.contains('show')", "chat returns after editing profile");
  await cdp.evaluate(page, "document.querySelector('#chat-message').value = 'Hello from a real browser <script>bad()</script>'; document.querySelector('#chat-form').requestSubmit();");
  await cdp.until(page, "document.querySelector('#messages').textContent.includes('Hello from a real browser')", "chat message");
  assert.equal(await cdp.evaluate(page, "document.querySelectorAll('#messages script').length"), 0);

  const apiUser = await apiAccount(url, "api-client@example.test");
  const headers = { Authorization: `Bearer ${apiUser.login.access_token}`, "Content-Type": "application/json", "X-Memo-Request": "1" };
  let response = await fetch(`${url}/api/items/${item}/vote`, { method: "PUT", headers, body: JSON.stringify({ supported: true }) });
  assert.equal(response.status, 200);
  response = await fetch(`${url}/api/messages`, { method: "POST", headers, body: JSON.stringify({ text: "An API client joined the browser test." }) });
  assert.equal(response.status, 201);
  await cdp.until(page, "document.querySelector('#stat-votes').textContent === '11' && document.querySelector('#messages').textContent.includes('An API client joined')", "API live updates");

  const { browserContextId } = await cdp.send("Target.createBrowserContext");
  const second = await cdp.page(`${url}/#item-${item}`, browserContextId);
  await cdp.until(second, "document.querySelector('#connection-status')?.textContent === 'Live'", "second participant");
  await cdp.evaluate(second, `document.querySelector('#item-${item} .vote-button').click()`);
  await cdp.until(second, "document.querySelector('#auth-dialog').classList.contains('show')", "sign-in required to vote");
  await cdp.evaluate(second, "document.querySelector('#auth-email').value = 'api-client@example.test'; document.querySelector('#auth-password').value = 'a long browser test password'; document.querySelector('#auth-form').requestSubmit();");
  await cdp.until(second, `document.querySelector('#item-${item} .vote-button').getAttribute('aria-pressed') === 'true'`, "vote resumes after sign-in");
  await cdp.until(second, "document.querySelector('#share-dialog').classList.contains('show')", "share prompt after resumed vote");
  assert.match(await cdp.evaluate(second, "document.querySelector('#share-preview').textContent"), /^I support:/);
  await cdp.evaluate(second, "bootstrap.Modal.getInstance(document.querySelector('#share-dialog')).hide()");
  await cdp.until(second, "!document.querySelector('#share-dialog').classList.contains('show')", "close resumed vote share prompt");
  assert.equal(await cdp.evaluate(second, "document.querySelector('#stat-votes').textContent"), "11", "API and browser votes from one account count once");
  await cdp.evaluate(second, `document.querySelector('#item-${item} .vote-button').click()`);
  await cdp.send("Page.bringToFront", {}, page);
  await cdp.until(page, "document.querySelector('#stat-votes').textContent === '10'", "cross-browser live withdrawal");
  await cdp.evaluate(page, "document.querySelector('#sign-out').click()");
  await cdp.until(page, "document.querySelector('#account-label').textContent === 'Sign in'", "sign out before development shortcut");
  await cdp.evaluate(page, "document.querySelector('#account-button').click()");
  await cdp.until(page, "document.querySelector('#account-label').textContent === 'Alex · demo'", "header sign-in authenticates the first stored user");
  assert.equal(await cdp.evaluate(page, "document.querySelector('#auth-dialog').classList.contains('show')"), false, "development shortcut must not open the sign-in form");

  await cdp.send("Emulation.setDeviceMetricsOverride", { width: 1440, height: 1150, deviceScaleFactor: 1, mobile: false }, page);
  await delay(100);
  await cdp.evaluate(page, "window.scrollTo({ top: 0, behavior: 'instant' })");
  assert.equal(await cdp.evaluate(page, "document.querySelector('#items .item-card').getBoundingClientRect().bottom < window.innerHeight"), true, "leading proposal should be visible on arrival");
  const screenshotDirectory = resolve(root, ".local");
  await mkdir(screenshotDirectory, { recursive: true });
  let screenshot = await cdp.send("Page.captureScreenshot", { format: "png", captureBeyondViewport: true }, page);
  await writeFile(join(screenshotDirectory, "preview-desktop.png"), Buffer.from(screenshot.data, "base64"));
  await cdp.send("Emulation.setDeviceMetricsOverride", { width: 390, height: 844, deviceScaleFactor: 1, mobile: true }, page);
  await delay(100);
  await cdp.evaluate(page, "window.scrollTo({ top: 0, behavior: 'instant' })");
  assert.equal(await cdp.evaluate(page, "document.querySelector('#items .item-card').getBoundingClientRect().bottom < window.innerHeight"), true, "leading proposal should be visible on mobile arrival");
  assert.equal(await cdp.evaluate(page, "document.documentElement.scrollWidth <= window.innerWidth"), true, "mobile page must not overflow horizontally");
  screenshot = await cdp.send("Page.captureScreenshot", { format: "png", captureBeyondViewport: true }, page);
  await writeFile(join(screenshotDirectory, "preview-mobile.png"), Buffer.from(screenshot.data, "base64"));
  assert.deepEqual(cdp.exceptions, [], "browser must have no uncaught JavaScript errors");
  console.log("Browser checks passed: proposals, safe text rendering, votes, withdrawal, sharing, profile, chat, account confirmation, automatic action continuation, shared browser/API identity, and mobile layout.");
  console.log("Screenshots: .local/preview-desktop.png and .local/preview-mobile.png");
} catch (error) {
  console.error(error.message);
  process.exitCode = 1;
} finally {
  cdp?.socket.close();
  await stop(chrome);
  await stop(server);
  await rm(scratch, { recursive: true, force: true });
}
