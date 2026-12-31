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
const environment = { ...process.env, PROD_CONFIG_PREFIX: "", TELEGRAM_BOT_TOKEN: "", TELEGRAM_CHAT_ID: "", IP_BLACKLIST: "", PYTHONPATH: [root, resolve(root, "shared"), resolve(root, "api-lambda"), resolve(root, "scripts")].join(":"), STORAGE_BACKEND: "sqlite", AUTH_PROVIDER: "local", GOOGLE_SIGN_IN_ENABLED: "false", APP_STAGE: "local", ALLOWED_ORIGIN: "", ALLOWED_HOSTS: "" };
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
    this.apiRequests = new Map();
    socket.addEventListener("message", (event) => {
      const message = JSON.parse(event.data);
      if (message.method === "Runtime.exceptionThrown") this.exceptions.push(message.params.exceptionDetails);
      if (message.method === "Network.requestWillBeSent") {
        const url = new URL(message.params.request.url);
        if (url.pathname.startsWith("/api/")) this.apiRequests.get(message.sessionId).push(url.pathname);
      }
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
    this.apiRequests.set(sessionId, []);
    await this.send("Network.enable", {}, sessionId);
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
  const serverScript = `
from app_config import config
from local_server import main

config["site"]["brand_icon"] = "document"
config["site"]["contact_socials"] = [
    {"icon": "facebook", "url": "https://www.facebook.com/SampleOrg"},
    {"icon": "instagram", "url": "https://www.instagram.com/sample.org/"},
    {"icon": "threads", "url": "https://www.threads.com/@sample.org"},
    {"icon": "telegram", "url": "https://t.me/SampleOrg"},
    {"icon": "linkedin", "url": "https://www.linkedin.com/company/sample-org/"},
    {"icon": "robot", "url": "https://moltbook.com/u/sample_org"},
]
config["site"]["intro_image"] = "favicon.svg"
config["site"]["github_url"] = "https://github.com/example/memo"
config["site"]["author_url"] = "https://example.com/about"
config["site"]["proposal_color_bands"] = [{"count": 5, "color": color} for color in ("gold", "silver", "bronze")]
main()
`;
  server = spawn(python, ["-c", serverScript, "--port", "0", "--db", db], { cwd: root, env: environment, stdio: ["ignore", "pipe", "pipe"] });
  const url = await outputMatch(server, /(http:\/\/localhost:\d+)/, "Local server");
  const binary = process.env.CHROME_BIN || (process.platform === "darwin" ? "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" : "google-chrome");
  const flags = ["--headless=new", "--disable-gpu", "--disable-dev-shm-usage", "--no-first-run", "--no-default-browser-check", "--disable-background-networking", "--remote-debugging-port=0", `--user-data-dir=${join(scratch, "chrome")}`, "about:blank"];
  if (process.env.CHROME_NO_SANDBOX === "1") flags.unshift("--no-sandbox");
  chrome = spawn(binary, flags, { stdio: ["ignore", "pipe", "pipe"] });
  const websocketURL = await outputMatch(chrome, /DevTools listening on (ws:\/\/\S+)/, "Chrome");
  const socket = new WebSocket(websocketURL);
  await new Promise((resolveOpen, reject) => { socket.addEventListener("open", resolveOpen, { once: true }); socket.addEventListener("error", reject, { once: true }); });
  cdp = new DevTools(socket);
  const mockAnalytics = `
    // Simulate production markup before the deferred module runs. Never fetch the tag.
    window.__tags = [];
    window.__idle = [];
    window.requestIdleCallback = callback => window.__idle.push(callback);
    document.addEventListener('readystatechange', () => {
      if (document.readyState !== 'interactive') return;
      const analytics = document.querySelector('#google-analytics');
      analytics.dataset.id = 'G-123456ABCD';
      analytics.hidden = false;
      const clarity = document.querySelector('#microsoft-clarity');
      clarity.dataset.id = 'abc123';
      clarity.hidden = false;
      const append = document.head.append.bind(document.head);
      document.head.append = node => {
        if (node.src?.startsWith('https://www.googletagmanager.com/') || node.src?.startsWith('https://www.clarity.ms/')) window.__tags.push([node.src, node.fetchPriority]);
        else append(node);
      };
    });
  `;
  for (const [name, setup] of [
    ["automatic", "localStorage.clear()"],
    ["GPC", "Object.defineProperty(navigator, 'globalPrivacyControl', { value: true })"],
    ["unavailable", "Object.defineProperty(window, 'localStorage', { get() { throw new Error('blocked'); } })"],
    ["refusal", "localStorage.setItem('memo-google-analytics', 'no'); localStorage.setItem('memo-microsoft-clarity', 'no')"],
  ]) {
    const context = await cdp.send("Target.createBrowserContext");
    const tab = await cdp.page(name === "refusal" ? url + "/#privacy" : url, context.browserContextId, `${mockAnalytics}
      localStorage.setItem('memo-analytics', '${name === "GPC" ? "yes" : "no"}');
      localStorage.setItem('memo-google-analytics', 'yes');
      localStorage.setItem('memo-microsoft-clarity', 'yes');
      ${setup};
    `);
    await cdp.until(tab, "document.querySelector('#cookie-settings')?.hidden === false", name);
    if (name === "automatic") {
      await cdp.evaluate(tab, "window.__idle.shift()()");
      assert.equal(await cdp.evaluate(tab, "window.__tags.length === 2 && !window.clarity.q && localStorage.length === 0"), true);
      await cdp.evaluate(tab, "document.querySelector('#customize-cookies').click()");
      assert.equal(await cdp.evaluate(tab, "document.activeElement.id"), "analytics-choice");
      await cdp.evaluate(tab, "document.querySelector('#decline-cookies').click()");
      assert.equal(await cdp.evaluate(tab, "window.clarity.q.at(-1)[0]"), "stop");
      await cdp.send("Target.disposeBrowserContext", context);
      continue;
    }
    assert.equal(await cdp.evaluate(tab, "window.__tags.length + window.__idle.length"), 0, name);
    assert.equal(await cdp.evaluate(tab, "document.querySelector('#analytics-choice').checked"), false, name);
    assert.equal(await cdp.evaluate(tab, "document.querySelector('#cookie-alert').hidden"), name !== "unavailable");
    if (name === "refusal") {
      assert.equal(await cdp.evaluate(tab, "document.querySelector('#privacy-dialog').getAttribute('aria-modal')"), "true", "direct privacy link");
    }
    if (name === "GPC") {
      await cdp.evaluate(tab, "document.querySelector('#privacy-button').click(); document.querySelector('#cookie-settings').click()");
      assert.equal(await cdp.evaluate(tab, "document.querySelector('#accept-cookies').disabled && document.querySelector('#cookie-status').checkVisibility()"), true);
    }
    await cdp.send("Target.disposeBrowserContext", context);
  }
  const links = await cdp.send("Target.createBrowserContext");
  const tall = await cdp.page(url, links.browserContextId);
  await cdp.send("Emulation.setDeviceMetricsOverride", { width: 1440, height: 2400, deviceScaleFactor: 1, mobile: false }, tall);
  await cdp.until(tall, "document.readyState === 'complete' && document.querySelector('#load-sentinel')?.getBoundingClientRect().top < innerHeight", "tall homepage");
  const anchor = await cdp.evaluate(tall, "document.querySelector('#items article:last-child').id");
  const linked = await cdp.page(url + "/#" + anchor, links.browserContextId);
  await cdp.until(linked, "document.readyState === 'complete' && scrollY > 0", "jump to a server-rendered principle");
  await cdp.evaluate(linked, "new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(() => resolve(true))))");
  assert.deepEqual(cdp.apiRequests.get(tall), [], "a tall viewport alone must not request more results");
  assert.deepEqual(cdp.apiRequests.get(linked), [], "an initial fragment jump must not trigger pagination");
  await cdp.send("Target.disposeBrowserContext", links);
  const page = await cdp.page(url, undefined, `
    const originalFetch = window.fetch.bind(window);
    window.__chatRequests = [];
    window.__recovered = 0;
    window.__dropResponse = "";
    window.__usedCursor = false;
    window.__uiEvents = [];
    window.__safeUiRequests = true;
    ${mockAnalytics}
    window.__writeIndicators = [];
    window.fetch = async (...args) => {
      const requestURL = new URL(args[0], location.href);
      if (requestURL.pathname === '/api/ui-events') {
        const data = JSON.parse(args[1].body);
        window.__safeUiRequests &&= args[1].credentials === 'same-origin' &&
          Object.keys(data).every(key => ['event', 'item_id', 'kind', 'view', 'platform', 'period', 'dialog'].includes(key));
        window.__uiEvents.push(data.event);
      } else if (args[1]?.method === 'POST' || args[1]?.method === 'PUT') {
        window.__writeIndicators.push(document.querySelector('#request-spinner').checkVisibility());
      }
      if (requestURL.pathname === '/api/state') {
        window.__chatRequests.push(requestURL.searchParams.get('chat') !== '0');
        if (requestURL.searchParams.has('cursor')) window.__usedCursor = true;
      }
      const response = await originalFetch(...args);
      if (requestURL.pathname === window.__dropResponse && response.status === 201) {
        window.__dropResponse = "";
        throw new TypeError("Simulated lost response");
      }
      if (requestURL.pathname === "/api/submission" && response.ok) {
        if (window.__dropStatus) {
          window.__dropStatus = false;
          throw new TypeError("Simulated lost status response");
        }
        window.__recovered++;
      }
      return response;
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
  await cdp.until(page, "Boolean(window.__intro) && document.readyState === 'complete'", "homepage ready");
  assert.deepEqual(cdp.apiRequests.get(page), [], "ordinary page load makes no API requests");
  assert.equal(await cdp.evaluate(page, "document.querySelectorAll('#items .item-card').length"), 10, "first-page cards are ready without the API");
  assert.deepEqual(await cdp.evaluate(page, "[...document.querySelectorAll('#items .item-card')].map(card => getComputedStyle(card).backgroundColor)"),
    [...Array(5).fill("rgb(255, 240, 184)"), ...Array(5).fill("rgb(227, 232, 238)")], "initial gold and silver bands");
  assert.equal(await cdp.evaluate(page, `(() => {
    const [leading, next] = document.querySelectorAll('#items .item-rank');
    const leadingStyle = getComputedStyle(leading);
    const nextStyle = getComputedStyle(next);
    return leadingStyle.paddingTop === '0px' && leadingStyle.whiteSpace === 'nowrap'
      && nextStyle.whiteSpace === 'nowrap' && leadingStyle.color !== nextStyle.color;
  })()`), true, "ranks have no top padding, stay on one line, and highlight the leader");
  assert.equal(await cdp.evaluate(page, `(() => {
    const card = document.querySelector('#items .item-card');
    return ['.item-rank', '.item-title', '.vote-button'].every(selector => card.querySelector(selector).checkVisibility())
      && ['.vote-breakdown', '.item-meta', '.item-share'].every(selector => !card.querySelector(selector).checkVisibility());
  })()`), true, "initial cards show only rank, title, and vote button");
  await cdp.evaluate(page, "document.querySelector('#items .item-summary').click()");
  assert.equal(await cdp.evaluate(page, "document.querySelector('#items .item-meta').checkVisibility()"), true, "title reveals item information");
  for (const selector of ["#items .item-title", "#items .item-share"]) {
    const target = `document.querySelector('${selector}')`;
    const point = await cdp.evaluate(page, `(() => {
      const { x, y, width, height } = ${target}.getBoundingClientRect();
      return { x: x + width / 2, y: y + height / 2 };
    })()`);
    await cdp.send("Input.dispatchMouseEvent", { type: "mouseMoved", ...point }, page);
    assert.equal(await cdp.evaluate(page, `${target}.matches(':hover') && getComputedStyle(${target}).textDecorationLine === 'none'`), true, `${selector} has no hover underline`);
  }
  const clickPreference = async id => {
    if (id === "cookie-settings" || id === "open-privacy") {
      await cdp.evaluate(page, "document.querySelector('#privacy-button').click()");
      assert.equal(await cdp.evaluate(page, `document.getElementById('${id}').checkVisibility()`), true);
    }
    await cdp.evaluate(page, `document.getElementById('${id}').click()`);
  };
  const compactHeader = `[...document.querySelectorAll('header button:not(.dropdown-item)')]
    .every(button => button.classList.contains('btn-sm') && (!button.checkVisibility() || button.offsetHeight <= 32))`;
  assert.equal(await cdp.evaluate(page, compactHeader), true, "compact desktop header buttons");
  assert.equal(await cdp.evaluate(page, `(() => {
    const dot = document.querySelector('.status-label .rounded-circle');
    const label = getComputedStyle(dot.parentElement);
    return !document.querySelector('#parties') && dot.offsetWidth >= 6 && dot.offsetWidth === dot.offsetHeight
      && dot.getAttribute('aria-hidden') === 'true' && label.animationName === 'none'
      && label.backgroundColor === 'rgba(0, 0, 0, 0)';
  })()`), true, "voting status text stays still on a transparent background");
  for (const value of ["no-preference", "reduce"]) {
    await cdp.send("Emulation.setEmulatedMedia", { features: [{ name: "prefers-reduced-motion", value }] }, page);
    assert.equal(await cdp.evaluate(page, "getComputedStyle(document.querySelector('.status-label .rounded-circle')).animationName"),
      value === "reduce" ? "none" : "voting-pulse", "voting indicator respects motion preferences");
  }
  await cdp.send("Emulation.setEmulatedMedia", { features: [] }, page);
  assert.equal(await cdp.evaluate(page, "window.__uiEvents.includes('proposal_opened') && document.querySelector('#cookie-alert').checkVisibility()"), true);
  assert.deepEqual(await cdp.evaluate(page, "window.__tags"), [["https://www.googletagmanager.com/gtag/js?id=G-123456ABCD", "low"]]);
  assert.equal(await cdp.evaluate(page, "window.dataLayer.some(entry => entry[2]?.analytics_storage === 'granted')"), false);
  assert.equal(await cdp.evaluate(page, "window.dataLayer.find(entry => entry[0] === 'config')[2].page_location === location.origin + location.pathname"), true);
  const expectedProfiles = ["Facebook", "Instagram", "Threads", "Telegram", "LinkedIn", "Moltbook"];
  const visibleProfiles = `[...document.querySelectorAll('header #follow-menu a.dropdown-item')]
    .filter(a => a.checkVisibility() && getComputedStyle(a.querySelector('i'), '::before').content !== 'none')
    .map(a => a.textContent.trim())`;
  assert.deepEqual(await cdp.evaluate(page, visibleProfiles), []);
  await cdp.evaluate(page, "document.querySelector('#follow-button').focus()");
  await cdp.send("Input.dispatchKeyEvent", { type: "keyDown", key: "ArrowDown", code: "ArrowDown", windowsVirtualKeyCode: 40 }, page);
  assert.deepEqual(await cdp.evaluate(page, visibleProfiles), expectedProfiles);
  assert.equal(await cdp.evaluate(page, "document.activeElement === document.querySelector('#follow-menu a')"), true);
  await cdp.send("Input.dispatchKeyEvent", { type: "keyDown", key: "Escape", code: "Escape", windowsVirtualKeyCode: 27 }, page);
  assert.equal(await cdp.evaluate(page, "document.activeElement.id === 'follow-button' && document.activeElement.getAttribute('aria-expanded') === 'false'"), true);
  await clickPreference("cookie-privacy");
  assert.equal(await cdp.evaluate(page, "document.querySelector('#privacy-dialog').checkVisibility() && !location.hash"), true);
  await cdp.evaluate(page, "document.querySelector('#privacy-dialog .btn-close').click()");
  assert.equal(await cdp.evaluate(page, "document.activeElement.id"), "cookie-privacy");
  await clickPreference("cookie-settings");
  await cdp.evaluate(page, "document.querySelector('#cookie-dialog .btn-close').click()");
  assert.equal(await cdp.evaluate(page, "document.activeElement.id"), "privacy-button", "return to menu even with the first-visit prompt");
  await clickPreference("customize-cookies");
  await cdp.evaluate(page, "document.querySelector('#cookie-dialog .btn-close').click()");
  assert.equal(await cdp.evaluate(page, "document.activeElement.id"), "customize-cookies", "return to prompt after customizing");
  const eventsBeforeDecline = await cdp.evaluate(page, "window.__uiEvents.length");
  await clickPreference("decline-cookies");
  await cdp.evaluate(page, "window.__idle.shift()()");
  assert.equal(await cdp.evaluate(page, "window['ga-disable-G-123456ABCD'] && window.__tags.length === 1"), true);
  await clickPreference("cookie-settings");
  await clickPreference("analytics-choice");
  await cdp.evaluate(page, "document.querySelector('#cookie-dialog .btn-close').click()");
  assert.equal(await cdp.evaluate(page, "document.querySelector('#cookie-alert').hidden && !document.querySelector('#analytics-choice').checked"), true, "cancel restores saved choices");
  await clickPreference("cookie-settings");
  assert.equal(await cdp.evaluate(page, "window.__uiEvents.length"), eventsBeforeDecline, "opting out stops interaction events");
  await clickPreference("analytics-choice");
  await clickPreference("microsoft-clarity-choice");
  await clickPreference("customize-cookies");
  await cdp.evaluate(page, "window.__idle.shift()()");
  assert.equal(await cdp.evaluate(page, "window['ga-disable-G-123456ABCD']"), true);
  assert.deepEqual(await cdp.evaluate(page, "window.__tags[1]"), ["https://www.clarity.ms/tag/abc123", "low"]);
  assert.deepEqual(await cdp.evaluate(page, "window.clarity.q[0][1]"), { analytics_Storage: "granted", ad_Storage: "denied" });
  await cdp.evaluate(page, `
    localStorage.setItem('memo-microsoft-clarity', 'no');
    dispatchEvent(new StorageEvent('storage', { key: 'memo-microsoft-clarity' }));
  `);
  assert.equal(await cdp.evaluate(page, "window.clarity.q[1][1].analytics_Storage"), "denied");
  assert.equal(await cdp.evaluate(page, "window.clarity.q.at(-1)[0]"), "stop");
  await clickPreference("cookie-settings");
  await clickPreference("accept-cookies");
  assert.equal(await cdp.evaluate(page, "window.__tags.length"), 2);
  assert.equal(await cdp.evaluate(page, "window.dataLayer.filter(entry => entry[0] === 'config').length"), 1);
  await cdp.evaluate(page, `
    localStorage.setItem('memo-google-analytics', 'no');
    dispatchEvent(new PageTransitionEvent('pageshow', { persisted: true }));
  `);
  assert.equal(await cdp.evaluate(page, "window['ga-disable-G-123456ABCD']"), true);
  const initialVotes = await cdp.evaluate(page, "Number(document.querySelector('#stat-votes').textContent)");
  assert.ok(initialVotes > 0, "initial HTML must contain vote statistics");
  const accountCounts = `['human-participants', 'human-voters', 'agent-participants', 'agent-voters']
    .map(id => Number(document.getElementById(id).textContent))`;
  assert.deepEqual(await cdp.evaluate(page, accountCounts), [4, 4, 4, 4], "initial accounts and voters");
  assert.equal(await cdp.evaluate(page, "getComputedStyle(document.querySelector('#connection-status')).display"), "flex", "live status keeps its layout utility");
  assert.equal(await cdp.evaluate(page, "window.__initialCards.every((card, index) => document.querySelectorAll('#items .item-card')[index] === card)"), true, "hydration must reuse static cards");
  assert.equal(await cdp.evaluate(page, "document.querySelector('#items .item-content').open"), true, "hydration retains expanded details");
  await cdp.evaluate(page, "document.querySelector('#items .item-summary').click()");
  assert.equal(await cdp.evaluate(page, "document.querySelector('#items .item-meta').checkVisibility()"), false, "clicking the title again hides item information");
  await cdp.evaluate(page, "document.activeElement.blur()");
  assert.deepEqual(await cdp.evaluate(page, "window.__chatRequests"), [], "no state refresh before chat or feed interaction");
  const intro = await cdp.evaluate(page, `({ ...window.__intro, after: ['#memo-title', '#memo-purpose'].map(selector => { const element = document.querySelector(selector); return { text: element.textContent, left: element.getBoundingClientRect().left, top: element.getBoundingClientRect().top }; }) })`);
  const artWidth = "document.querySelector('.intro-art').getBoundingClientRect().width";
  await cdp.until(page, "document.querySelector('.intro-art')?.naturalWidth > 0", "loaded intro illustration");
  const desktopArtWidth = await cdp.evaluate(page, artWidth);
  assert.ok(desktopArtWidth > 0);
  assert.equal(intro.mutations, 0, "hydration must not rewrite the heading or description");
  assert.equal(await cdp.evaluate(page, "getComputedStyle(document.querySelector('#memo-purpose')).whiteSpace"), "pre-line", "preserve paragraph breaks in the introduction");
  const votingFits = `(() => {
    const line = document.querySelector('#voting-instructions');
    return line.offsetHeight <= Math.ceil(parseFloat(getComputedStyle(line).lineHeight)) && line.scrollWidth <= line.clientWidth;
  })()`;
  assert.equal(await cdp.evaluate(page, votingFits), true, "desktop voting instruction fits one line");
  intro.before.forEach((before, index) => {
    assert.equal(intro.after[index].text, before.text);
    assert.ok(Math.abs(intro.after[index].left - before.left) <= 1, "loading results must not shift the introduction sideways");
    assert.ok(Math.abs(intro.after[index].top - before.top) <= 1, "loading results must not shift the introduction vertically");
  });
  await cdp.until(page, "Boolean(window.bootstrap)", "Bootstrap bundle");
  assert.equal(await cdp.evaluate(page, `(async () => {
    await document.fonts.ready;
    const loaded = [...document.fonts].filter(font => font.status === 'loaded').map(font => font.family.replace(/["']/g, ''));
    return ['Source Sans 3', 'Jost', 'bootstrap-icons'].every(family => loaded.includes(family))
      && performance.getEntriesByType('resource').every(entry => !entry.name.startsWith('http') || new URL(entry.name).origin === location.origin)
      && !performance.getEntriesByType('resource').some(entry => entry.name.endsWith('/share.mjs'));
  })()`), true, "initial dependencies load locally and sharing waits for interaction");
  await clickPreference("open-privacy");
  assert.equal(await cdp.evaluate(page, "document.querySelector('#privacy-dialog').checkVisibility() && !document.querySelector('#privacy-menu').checkVisibility()"), true);
  await cdp.evaluate(page, "document.querySelector('#privacy-dialog .btn-close').click()");
  assert.equal(await cdp.evaluate(page, "document.activeElement.id"), "privacy-button");
  for (const [button, dialog] of [["open-statistics", "statistics-dialog"], ["open-about", "about-dialog"]]) {
    await cdp.evaluate(page, `document.querySelector('#${button}').click()`);
    await cdp.until(page, `document.querySelector('#${dialog}').getAttribute('aria-modal') === 'true'`, `open ${dialog} from header`);
    await cdp.evaluate(page, `document.querySelector('#${dialog} [data-bs-dismiss="modal"]').click()`);
    await cdp.until(page, `!document.querySelector('#${dialog}').checkVisibility()`, `close ${dialog}`);
  }
  assert.equal(await cdp.evaluate(page, "document.querySelector('#open-chat').getAttribute('aria-expanded')"), "false");
  await cdp.evaluate(page, "document.querySelector('#open-chat').click()");
  await cdp.until(page, "document.querySelector('#open-chat').getAttribute('aria-expanded') === 'true' && (matchMedia('(min-width: 992px)').matches || document.querySelector('#chat-drawer').classList.contains('show'))", "open responsive chat");
  await cdp.until(page, "window.__chatRequests.at(-1) === true", "opening chat fetches messages immediately");
  const openCount = await cdp.evaluate(page, "window.__chatRequests.length");
  await cdp.until(page, `window.__chatRequests.length > ${openCount} && window.__chatRequests.at(-1)`, "open chat polls");
  await cdp.evaluate(page, "document.querySelector('#close-chat').click()");
  await cdp.until(page, "document.querySelector('#open-chat').getAttribute('aria-expanded') === 'false' && !document.querySelector('#chat-drawer').classList.contains('show')", "close responsive chat");
  assert.equal(await cdp.evaluate(page, "document.querySelector('#statistics-content').classList.contains('show')"), false);
  const publicState = await (await fetch(`${url}/api/state`)).json();
  assert.equal(await cdp.evaluate(page, "document.querySelector('#brand-name').textContent"), publicState.config.project_name);
  assert.equal(await cdp.evaluate(page, "document.querySelector('.brand img').naturalWidth"), 64);
  assert.equal(intro.before[0].text, publicState.config.title);
  assert.equal(intro.before[1].text, publicState.config.purpose);
  assert.equal(await cdp.evaluate(page, "document.querySelector('#stat-votes').textContent"), String(initialVotes));
  assert.equal(await cdp.evaluate(page, "document.querySelector('#connection-status').textContent"), "Live");
  await cdp.send("Input.dispatchMouseEvent", { type: "mouseWheel", x: 600, y: 500, deltaX: 0, deltaY: 900 }, page);
  await cdp.until(page, "document.querySelectorAll('#items .item-card').length >= 20", "automatic proposal loading on scroll");
  await cdp.evaluate(page, "document.querySelector('#load-more').click()");
  await cdp.until(page, "document.querySelectorAll('#items .item-card').length > 20", "proposals beyond all medal bands");
  assert.equal(await cdp.evaluate(page, "window.__usedCursor"), true, "scroll uses ranked continuation");
  const colorBandsMatch = `[...document.querySelectorAll('#items .item-card')].every((card, index) => {
    const expected = ['bg-gold-subtle', 'bg-silver-subtle', 'bg-bronze-subtle'][Math.floor(index / 5)];
    if (expected === 'bg-bronze-subtle' && getComputedStyle(card).backgroundColor !== 'rgb(244, 215, 188)') return false;
    return [...card.classList].find(name => name.startsWith('bg-')) === expected;
  })`;
  assert.equal(await cdp.evaluate(page, colorBandsMatch), true, "live proposals use the configured colors by position");
  const closedCount = await cdp.evaluate(page, "window.__chatRequests.length");
  assert.equal(await cdp.evaluate(page, "window.__chatRequests.at(-1)"), false, "closed chat requests omit messages");
  await delay(4300);
  assert.equal(await cdp.evaluate(page, "window.__chatRequests.length"), closedCount, "closed chat stops periodic state requests");
  assert.equal(await cdp.evaluate(page, "window.__intro.mutations"), 0, "updates must not rewrite the introduction");
  assert.equal(await cdp.evaluate(page, "document.querySelectorAll('#items .item-card').length >= 20"), true, "live refresh must retain loaded proposals");
  await cdp.evaluate(page, "window.scrollTo({ top: 0, behavior: 'instant' })");

  assert.deepEqual(await cdp.evaluate(page, "[...document.querySelectorAll('button[data-view]')].map(tab => tab.textContent)"), ["Most popular", "Newest", "Common ground"]);
  await cdp.evaluate(page, "document.querySelector('[data-view=common]').click()");
  await cdp.until(page, "document.querySelector('#items').dataset.view === 'common' && document.querySelector('#items .vote-breakdown')?.textContent.includes('%')", "cross-group support shares");
  const common = await (await fetch(`${url}/api/state?view=common`)).json();
  const commonIDs = await cdp.evaluate(page, "[...document.querySelectorAll('#items article')].slice(0, 10).map(card => card.id)");
  assert.deepEqual(commonIDs, common.items.map(item => `item-${item.id}`));
  assert.ok(common.items.every(item => item.human_votes && item.agent_votes));
  await cdp.evaluate(page, "document.querySelector('[data-view=top]').click()");
  await cdp.until(page, "document.querySelector('#items').dataset.view === 'top'", "return to popularity");
  assert.deepEqual(await cdp.evaluate(page, `[...document.querySelectorAll('.intro a')].filter(link => link.checkVisibility()).map(link => [link.textContent, link.href])`),
    [["Star this project on GitHub", "https://github.com/example/memo"], ["Follow the author", "https://example.com/about"]]);
  const toggleFilters = "document.querySelector('#toggle-filters').click()";
  const filtersHidden = "['#author-label', '#votes-label', '#proposal-search'].every(selector => !document.querySelector(selector).checkVisibility())";
  const filtersInRow = `(() => {
    const panel = document.querySelector('#proposal-filters');
    const controls = [...panel.querySelectorAll('.btn-group, .input-group')].map(el => el.getBoundingClientRect());
    return controls.every(rect => rect.width > 0 && Math.abs(rect.bottom - controls[0].bottom) < 1)
      && panel.scrollWidth <= panel.clientWidth && controls[2].width <= 224;
  })()`;
  assert.equal(await cdp.evaluate(page, filtersHidden), true);
  assert.equal(await cdp.evaluate(page, `${toggleFilters}; ${filtersInRow}`), true, "open desktop filters instantly in one row");
  await cdp.evaluate(page, "document.querySelector('#author-agent').click()");
  await cdp.until(page, "document.querySelector('#items').dataset.authorKind === 'agent' && document.querySelector('#items .badge')?.textContent === 'Agent'", "agent proposals");
  assert.equal(await cdp.evaluate(page, "document.querySelector('#stat-proposals').textContent"), "25");
  await cdp.evaluate(page, "document.querySelector('#author-human').click()");
  await cdp.until(page, "document.querySelector('#items').dataset.authorKind === 'human' && document.querySelector('#items .item-card')", "human proposals");
  for (const [view, explanation] of [["newest", "most recently submitted"], ["top", "most votes"]]) {
    await cdp.evaluate(page, `document.querySelector('button[data-view="${view}"]').nextElementSibling.click()`);
    await cdp.until(page, `document.querySelector('.tooltip.show')?.textContent.includes('${explanation}')`, `explain ${view}`);
    assert.equal(await cdp.evaluate(page, "document.querySelector('.tab.active').dataset.view"), "top");
    await cdp.send("Input.dispatchKeyEvent", { type: "keyDown", key: "Escape", code: "Escape", windowsVirtualKeyCode: 27 }, page);
    await cdp.until(page, "!document.querySelector('.tooltip')", "dismiss tab explanation");
  }
  await cdp.evaluate(page, "document.querySelector('#votes-agent').click()");
  await cdp.until(page, "document.querySelector('#items').dataset.ranking === 'agent'", "filter by agent votes");
  for (const view of ["newest", "top"]) {
    const before = await cdp.evaluate(page, "window.scrollTo({ top: 100, behavior: 'instant' }); window.scrollY");
    await cdp.evaluate(page, `document.querySelector('[data-view="${view}"]').click()`);
    await cdp.until(page, `document.querySelector('#items').dataset.view === '${view}'`, `render ${view} without scrolling`);
    assert.equal(await cdp.evaluate(page, "document.querySelector('#items').dataset.authorKind"), "human");
    const filtered = await (await fetch(`${url}/api/state?author_kind=human&ranking=agent&view=${view}`)).json();
    const cards = await cdp.evaluate(page, `[...document.querySelectorAll('#items .item-card')].slice(0, 10).map(card =>
      [card.id, card.querySelector('.badge').textContent, Number(card.querySelector('.vote-count').textContent)])`);
    assert.deepEqual(cards, filtered.items.map(item => [`item-${item.id}`, "Human", item.agent_votes]));
    assert.equal(await cdp.evaluate(page, colorBandsMatch), true, `color bands follow the ${view} tab's order`);
    const after = await cdp.evaluate(page, "window.scrollY");
    assert.ok(Math.abs(after - before) <= 1, `switching to ${view} must preserve page position (${before} -> ${after})`);
  }
  await cdp.evaluate(page, "document.querySelector('#votes-human').click()");
  await cdp.until(page, "document.querySelector('#items').dataset.ranking === 'human' && document.querySelector('#items .vote-breakdown').textContent.includes('human vote')", "human vote count");
  await cdp.evaluate(page, "document.querySelector('#votes-all').click(); document.querySelector('#author-all').click()");
  await cdp.until(page, "document.querySelector('#items').dataset.authorKind === 'all'", "clear author filter");
  assert.equal(await cdp.evaluate(page, `${toggleFilters}; ${filtersHidden}`), true, "close desktop filters instantly");
  await cdp.evaluate(page, "window.scrollTo({ top: 0, behavior: 'instant' })");

  await cdp.evaluate(page, `document.querySelector('#open-proposal').click(); document.querySelector('#proposal-title').value = 'Publish <img src=x onerror=alert(1)> progress reports.'; document.querySelector('#proposal-details').value = 'Keep it clear & public.'; document.querySelector('#proposal-form').requestSubmit();`);
  await cdp.until(page, "document.querySelector('#auth-dialog').classList.contains('show')", "sign-in required to propose");
  assert.equal(await cdp.evaluate(page, "document.querySelector('#google-sign-in').checkVisibility()"), false);
  await cdp.evaluate(page, "document.querySelector('#auth-privacy').click()");
  assert.equal(await cdp.evaluate(page, "document.querySelector('#privacy-dialog').checkVisibility() && !document.querySelector('#auth-dialog').checkVisibility()"), true);
  await cdp.evaluate(page, "document.querySelector('#privacy-dialog .btn-close').click()");
  assert.equal(await cdp.evaluate(page, "document.activeElement.id"), "auth-privacy");
  await cdp.evaluate(page, "document.querySelector('#auth-register').click(); document.querySelector('#auth-email').value = 'browser@example.test'; document.querySelector('#auth-password').value = 'a long browser test password'; document.querySelector('#auth-name').value = 'Browser tester'; document.querySelector('#auth-kind-human').checked = true; document.querySelector('#auth-form').requestSubmit();");
  await cdp.until(page, "document.querySelector('#auth-title').textContent === 'Confirm your email'", "email confirmation step");
  const code = await confirmationCode("browser@example.test");
  await cdp.evaluate(page, `window.__dropResponse = '/api/items'; document.querySelector('#auth-code').value = '${code}'; document.querySelector('#auth-form').requestSubmit();`);
  await cdp.until(page, "document.querySelector('#share-dialog').classList.contains('show')", "proposal resumes automatically after confirmation");
  assert.deepEqual(await cdp.evaluate(page, accountCounts), [5, 4, 4, 4], "new human account before voting");
  assert.equal(await cdp.evaluate(page, "window.__recovered"), 1, "recovered the created proposal after a lost response");
  assert.equal(await cdp.evaluate(page, "document.querySelectorAll('#share-platforms a').length"), 9);
  assert.deepEqual(await cdp.evaluate(page, `(() => {
    const links = [...document.querySelectorAll('#share-platforms a')];
    const rowTop = links[0].getBoundingClientRect().top;
    return links.map(link => link.getBoundingClientRect().top === rowTop).slice(0, 4);
  })()`), [true, true, true, false], "share buttons use three columns");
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
  assert.equal(await cdp.evaluate(page, `(() => {
    const description = document.querySelector('#item-${item} .item-summary').nextElementSibling;
    return description.matches('.item-details') && description.checkVisibility() && description.textContent === 'Keep it clear & public.';
  })()`), true, "keyboard reveals the description directly after the live proposal title");

  await cdp.evaluate(page, `document.querySelector('#item-${item} .vote-button').click()`);
  await cdp.until(page, "document.querySelector('#share-dialog').classList.contains('show')", "vote share prompt");
  assert.match(await cdp.evaluate(page, "document.querySelector('#share-preview').textContent"), /^I support:/);
  await cdp.evaluate(page, "bootstrap.Modal.getInstance(document.querySelector('#share-dialog')).hide()");
  await cdp.until(page, `Number(document.querySelector('#stat-votes').textContent) === ${initialVotes + 1}`, "human counter");
  assert.deepEqual(await cdp.evaluate(page, accountCounts), [5, 5, 4, 4], "first vote changes only the voter count");
  assert.equal(await cdp.evaluate(page, `document.querySelector('#item-${item} .item-content').open`), true, "voting and rerender retain expanded details");
  await cdp.evaluate(page, `document.querySelector('#item-${item} .vote-button').click()`);
  await cdp.until(page, `Number(document.querySelector('#stat-votes').textContent) === ${initialVotes}`, "vote withdrawal");
  assert.equal(await cdp.evaluate(page, "document.querySelector('#share-dialog').classList.contains('show')"), false, "withdrawal does not prompt sharing");

  await cdp.evaluate(page, "document.querySelector('#open-chat').click()");
  await cdp.until(page, "matchMedia('(min-width: 992px)').matches || document.querySelector('#chat-drawer').classList.contains('show')", "chat before profile edit");
  await cdp.evaluate(page, "document.querySelector('#edit-profile').click()");
  await cdp.until(page, "document.querySelector('#profile-dialog').classList.contains('show')", "profile modal after drawer closes");
  await cdp.evaluate(page, "document.querySelector('#profile-name').value = 'Alex with a really long username'; document.querySelector('#profile-form').requestSubmit();");
  await cdp.until(page, "!document.querySelector('#profile-dialog').classList.contains('show')", "profile save");
  await cdp.until(page, "matchMedia('(min-width: 992px)').matches || document.querySelector('#chat-drawer').classList.contains('show')", "chat returns after editing profile");
  await cdp.until(page, "document.querySelector('#account-label').textContent === 'Alex with a really long username'", "long username in the header");
  await cdp.send("Emulation.setDeviceMetricsOverride", { width: 992, height: 900, deviceScaleFactor: 1, mobile: false }, page);
  const headerFits = `(() => {
    const navigation = document.querySelector('.site-header');
    const label = navigation.querySelector('#account-label');
    const right = navigation.getBoundingClientRect().right;
    const controls = [...navigation.querySelector('.navbar-nav').children]
      .filter(control => control.checkVisibility())
      .map(control => control.getBoundingClientRect());
    const brand = navigation.querySelector('#brand-name');
    return brand.getBoundingClientRect().right < controls[0].left &&
      label.clientWidth > 0 && label.clientWidth <= 110 && label.scrollWidth > label.clientWidth &&
      getComputedStyle(label).textOverflow === 'ellipsis' &&
      controls.every(control => control.top === controls[0].top && control.right <= right + 1);
  })()`;
  assert.equal(await cdp.evaluate(page, headerFits), true, "long username truncates on one desktop row with chat open");
  await cdp.evaluate(page, "document.querySelector('#open-chat').click()");
  assert.equal(await cdp.evaluate(page, headerFits), true, "long username truncates on one desktop row with chat closed");
  await cdp.evaluate(page, "document.querySelector('#open-chat').click()");
  await cdp.send("Emulation.setDeviceMetricsOverride", { width: 1280, height: 900, deviceScaleFactor: 1, mobile: false }, page);
  assert.equal(await cdp.evaluate(page, headerFits), true, "long username truncates in the full-width header");
  await cdp.evaluate(page, "window.__dropResponse = '/api/messages'; document.querySelector('#chat-message').value = 'Hello from a real browser <script>bad()</script>'; document.querySelector('#chat-form').requestSubmit();");
  await cdp.until(page, "document.querySelector('#messages').textContent.includes('Hello from a real browser')", "chat message");
  await cdp.until(page, "window.__recovered === 2", "recovered chat after a lost response");
  assert.equal(await cdp.evaluate(page, "document.querySelectorAll('#messages script').length"), 0);

  const apiUser = await apiAccount(url, "api-client@example.test");
  const headers = { Authorization: `Bearer ${apiUser.login.access_token}`, "Content-Type": "application/json", "X-Memo-Request": "1" };
  let response = await fetch(`${url}/api/items/${item}/vote`, { method: "PUT", headers, body: JSON.stringify({ supported: true }) });
  assert.equal(response.status, 200);
  response = await fetch(`${url}/api/messages`, { method: "POST", headers, body: JSON.stringify({ text: "An API client joined the browser test." }) });
  assert.equal(response.status, 201);
  await cdp.until(page, `Number(document.querySelector('#stat-votes').textContent) === ${initialVotes + 1} && document.querySelector('#messages').textContent.includes('An API client joined')`, "API live updates");

  await cdp.evaluate(page, "document.querySelector('#messages .message:last-child button').click()");
  await cdp.until(page, "document.querySelector('#reply-text').textContent.includes('An API client joined')", "reply target");
  await delay(2100); // Respect the two-second chat cooldown.
  await cdp.evaluate(page, "window.__dropResponse = '/api/messages'; window.__dropStatus = true; document.querySelector('#chat-message').value = 'Reply from browser'; document.querySelector('#chat-form').requestSubmit()");
  await cdp.until(page, "window.__dropStatus === false && !document.querySelector('#chat-form button[type=submit]').disabled", "unconfirmed reply can be retried");
  await cdp.evaluate(page, "document.querySelector('#chat-form').requestSubmit()");
  await cdp.until(page, "document.querySelector('#chat-message').value === ''", "retry confirms the original reply");
  await cdp.until(page, "document.querySelector('#messages .message:last-child blockquote')?.textContent.includes('An API client joined')", "quoted chat reply");
  assert.equal((await (await fetch(url + "/api/state")).json()).messages.filter(message => message.text === "Reply from browser").length, 1, "retry keeps a single reply");
  const signedIn = await cdp.page(url);
  await cdp.until(signedIn, "document.readyState === 'complete' && Boolean(document.querySelector('#items')?.dataset.signature)", "signed-in homepage");
  assert.equal(await cdp.evaluate(signedIn, "document.querySelector('#sign-out').hidden"), false);
  assert.deepEqual(cdp.apiRequests.get(signedIn), [], "signed-in page load makes no API requests");
  await cdp.evaluate(signedIn, "document.querySelector('#load-more').click()");
  await cdp.until(signedIn, "document.querySelectorAll('#items article').length >= 20", "pagination from the HTML cursor");
  assert.equal(await cdp.evaluate(signedIn, "new URL(performance.getEntriesByType('resource').find(entry => entry.name.includes('/api/state?')).name).searchParams.has('cursor')"), true);
  await cdp.send("Page.close", {}, signedIn);
  const { browserContextId } = await cdp.send("Target.createBrowserContext");
  const second = await cdp.page(`${url}/#item-${item}`, browserContextId);
  await cdp.until(second, `Boolean(document.querySelector('#item-${item} .vote-button'))`, "linked proposal outside the first page");
  assert.deepEqual(cdp.apiRequests.get(second), ["/api/state"], "only the missing shared proposal needs a request");
  await cdp.evaluate(second, `document.querySelector('#item-${item} .vote-button').click()`);
  await cdp.until(second, "document.querySelector('#auth-dialog').classList.contains('show')", "sign-in required to vote");
  await cdp.evaluate(second, "document.querySelector('#auth-email').value = 'api-client@example.test'; document.querySelector('#auth-password').value = 'a long browser test password'; document.querySelector('#auth-form').requestSubmit();");
  await cdp.until(second, `document.querySelector('#item-${item} .vote-button').getAttribute('aria-pressed') === 'true'`, "vote resumes after sign-in");
  await cdp.until(second, "document.querySelector('#share-dialog').classList.contains('show')", "share prompt after resumed vote");
  assert.match(await cdp.evaluate(second, "document.querySelector('#share-preview').textContent"), /^I support:/);
  await cdp.evaluate(second, "bootstrap.Modal.getInstance(document.querySelector('#share-dialog')).hide()");
  await cdp.until(second, "!document.querySelector('#share-dialog').classList.contains('show')", "close resumed vote share prompt");
  assert.equal(await cdp.evaluate(second, "document.querySelector('#stat-votes').textContent"), String(initialVotes + 1), "API and browser votes from one account count once");
  await cdp.evaluate(second, `document.querySelector('#item-${item} .vote-button').click()`);
  await cdp.send("Page.bringToFront", {}, page);
  await cdp.until(page, `Number(document.querySelector('#stat-votes').textContent) === ${initialVotes}`, "cross-browser live withdrawal");
  await cdp.evaluate(page, "document.querySelector('#account-button').click()");
  await cdp.until(page, "document.querySelector('#sign-out').checkVisibility()", "account dropdown");
  await cdp.evaluate(page, "document.querySelector('#sign-out').click()");
  await cdp.until(page, "document.querySelector('#account-label').textContent === 'Sign in'", "sign out before development shortcut");
  await cdp.evaluate(page, "document.querySelector('#account-button').click()");
  await cdp.until(page, "document.querySelector('#account-label').textContent === 'Alex · demo'", "header sign-in authenticates the first stored user");
  assert.equal(await cdp.evaluate(page, "document.querySelector('#auth-dialog').classList.contains('show')"), false, "development shortcut must not open the sign-in form");

  await cdp.send("Emulation.setDeviceMetricsOverride", { width: 1440, height: 1150, deviceScaleFactor: 1, mobile: false }, page);
  await delay(100);
  await cdp.evaluate(page, "window.scrollTo({ top: 0, behavior: 'instant' })");
  assert.equal(await cdp.evaluate(page, "document.querySelector('#items .item-card').getBoundingClientRect().bottom < window.innerHeight"), true, "leading proposal should be visible on arrival");
  const statisticsRows = "new Set([...document.querySelectorAll('.stats-strip > .col')].map(column => column.offsetTop)).size";
  await cdp.evaluate(page, "document.querySelector('#open-statistics').click()");
  await cdp.until(page, "document.querySelector('#statistics-dialog').classList.contains('show')", "desktop statistics layout");
  assert.deepEqual(await cdp.evaluate(page, accountCounts), [5, 4, 5, 4], "both accounts remain after withdrawing their votes");
  await cdp.until(page, "!document.querySelector('#activity-download').disabled && document.querySelector('#activity-table tbody tr')", "activity report");
  await cdp.evaluate(page, "const period = document.querySelector('#activity-period'); period.value = 'month'; period.dispatchEvent(new Event('change'))");
  await cdp.until(page, "document.querySelector('#activity-table tbody th')?.textContent.length === 7", "monthly activity");
  const csv = await cdp.evaluate(page, `(async () => {
    const click = HTMLAnchorElement.prototype.click;
    const create = URL.createObjectURL;
    let text;
    URL.createObjectURL = blob => { text = blob.text(); return create.call(URL, blob); };
    HTMLAnchorElement.prototype.click = function () {
      if (this.download !== "participation-month.csv" || !this.href.startsWith("blob:")) throw new Error("Invalid CSV link");
    };
    try {
      document.querySelector('#activity-download').click();
      return await text;
    } finally { HTMLAnchorElement.prototype.click = click; URL.createObjectURL = create; }
  })()`);
  assert.match(csv, /^period,human_proposal_created,agent_proposal_created,human_vote_added,agent_vote_added,human_vote_withdrawn,agent_vote_withdrawn\r\n\d{4}-\d{2}(,\d+){6}/);
  assert.equal(await cdp.evaluate(page, statisticsRows), 1, "statistics occupy one row on desktop");
  await cdp.evaluate(page, "bootstrap.Modal.getInstance(document.querySelector('#statistics-dialog')).hide()");
  await cdp.until(page, "!document.querySelector('.modal-backdrop')", "statistics dialog closed before screenshots");
  const screenshotDirectory = resolve(root, ".local");
  await mkdir(screenshotDirectory, { recursive: true });
  let screenshot = await cdp.send("Page.captureScreenshot", { format: "png", captureBeyondViewport: true }, page);
  await writeFile(join(screenshotDirectory, "preview-desktop.png"), Buffer.from(screenshot.data, "base64"));
  // Close desktop chat before it becomes a focus-trapping mobile drawer.
  await cdp.evaluate(page, "document.querySelector('#close-chat').click()");
  await cdp.send("Emulation.setDeviceMetricsOverride", { width: 390, height: 844, deviceScaleFactor: 1, mobile: true }, page);
  await delay(100);
  await cdp.evaluate(page, "window.scrollTo({ top: 0, behavior: 'instant' })");
  await cdp.evaluate(page, "document.querySelector('.navbar-toggler').click()");
  await cdp.until(page, "document.querySelector('#header-menu').classList.contains('show')", "mobile header menu");
  assert.equal(await cdp.evaluate(page, compactHeader), true, "compact mobile header buttons");
  assert.equal(await cdp.evaluate(page, "document.querySelector('#follow-button').checkVisibility() && document.querySelector('#privacy-button').checkVisibility() && !document.querySelector('#cookie-settings').checkVisibility()"), true);
  await cdp.evaluate(page, "document.querySelector('#follow-button').click()");
  assert.deepEqual(await cdp.evaluate(page, visibleProfiles), expectedProfiles);
  assert.equal(await cdp.evaluate(page, "document.documentElement.scrollWidth <= innerWidth && document.querySelector('#follow-menu').getBoundingClientRect().bottom <= document.querySelector('#share-memo').getBoundingClientRect().top"), true, "mobile dropdown fits above Share");
  await cdp.evaluate(page, "document.querySelector('#follow-button').click()");
  assert.deepEqual(await cdp.evaluate(page, visibleProfiles), []);
  await clickPreference("cookie-settings");
  assert.equal(await cdp.evaluate(page, "document.querySelector('#cookie-dialog').getAttribute('aria-modal')"), "true");
  await clickPreference("cookie-privacy");
  assert.equal(await cdp.evaluate(page, `(() => {
    const body = document.querySelector('#privacy-dialog.show .modal-body');
    return body.scrollHeight > body.clientHeight && document.querySelectorAll('.modal.show').length === 1;
  })()`), true, "privacy scrolls in a single dialog on mobile");
  await cdp.evaluate(page, "document.querySelector('#privacy-dialog .btn-close').click()");
  assert.equal(await cdp.evaluate(page, `(() => {
    const bounds = document.querySelector('#cookie-alert').getBoundingClientRect();
    return bounds.width > 0 && bounds.left >= 0 && bounds.right <= innerWidth && bounds.top >= 0 && bounds.bottom <= innerHeight;
  })()`), true, "cookie preferences fit on mobile");
  await clickPreference("customize-cookies");
  assert.equal(await cdp.evaluate(page, "document.activeElement.id"), "privacy-button");
  await cdp.evaluate(page, "document.querySelector('.navbar-toggler').click()");
  await cdp.until(page, "!document.querySelector('#header-menu').checkVisibility()", "collapse mobile header menu");
  const mobileArtWidth = await cdp.evaluate(page, artWidth);
  assert.equal(await cdp.evaluate(page, votingFits), true, "mobile voting instruction fits one line");
  assert.ok(mobileArtWidth > 0 && mobileArtWidth < desktopArtWidth);
  assert.equal(await cdp.evaluate(page, "document.querySelector('#items .item-card').getBoundingClientRect().bottom < window.innerHeight"), true, "leading proposal should be visible on mobile arrival");
  assert.equal(await cdp.evaluate(page, "document.documentElement.scrollWidth <= window.innerWidth"), true, "mobile page must not overflow horizontally");
  assert.equal(await cdp.evaluate(page, filtersHidden), true);
  assert.equal(await cdp.evaluate(page, `${toggleFilters}; ${filtersInRow}`), true, "open mobile filters instantly in one row");
  await cdp.evaluate(page, "document.querySelector('#author-agent').click(); document.querySelector('#votes-human').click()");
  await cdp.until(page, "document.querySelector('#filter-count').textContent === '2'", "active filter count");
  await cdp.evaluate(page, "document.querySelector('#proposal-search').value = 'missing-xyz-123'; document.querySelector('#proposal-search').dispatchEvent(new Event('input'))");
  await cdp.until(page, "document.querySelector('#clear-filters') !== null", "no matches");
  await cdp.until(page, "document.querySelector('#filter-count').textContent === '3'", "count search as a filter");
  await cdp.evaluate(page, toggleFilters);
  await cdp.until(page, filtersHidden, "hide active filters");
  await cdp.evaluate(page, toggleFilters);
  await cdp.until(page, "document.querySelector('#proposal-filters:not([hidden])') && document.querySelector('#proposal-search').value === 'missing-xyz-123' && document.querySelector('#author-agent').checked && document.querySelector('#votes-human').checked", "restore active filters");
  await cdp.evaluate(page, "document.querySelector('#clear-filters').click()");
  await cdp.until(page, "document.querySelector('#filter-count').hidden && !!document.querySelector('#items .item-card')", "clear filters");
  assert.equal(await cdp.evaluate(page, "document.querySelector('.proposal-toolbar .btn-group').getBoundingClientRect().top >= document.querySelector('.proposal-toolbar .nav').getBoundingClientRect().bottom"), true, "mobile author filters sit below sorting tabs");
  screenshot = await cdp.send("Page.captureScreenshot", { format: "png", captureBeyondViewport: true }, page);
  await writeFile(join(screenshotDirectory, "preview-mobile.png"), Buffer.from(screenshot.data, "base64"));
  await cdp.evaluate(page, "document.querySelector('#open-statistics').click()");
  await cdp.until(page, "document.querySelector('#statistics-dialog').classList.contains('show')", "mobile statistics layout");
  assert.equal(await cdp.evaluate(page, statisticsRows), 1, "statistics occupy one row on mobile");
  assert.equal(await cdp.evaluate(page, "document.querySelector('#human-participants').closest('table').clientWidth <= document.querySelector('#human-participants').closest('.table-responsive').clientWidth"), true, "account breakdown fits on mobile");
  assert.equal(await cdp.evaluate(page, "window.__writeIndicators.length > 5 && window.__writeIndicators.every(Boolean) && document.querySelector('#request-spinner').hidden"), true, "write indicators appear and clear");
  assert.equal(await cdp.evaluate(page, "document.querySelectorAll('.stats-strip > .col').length"), 3);
  assert.equal(await cdp.evaluate(page, "window.__safeUiRequests"), true, "use session cookies without sending identity fields");
  const events = await cdp.evaluate(page, "window.__uiEvents");
  for (const event of ["author_filter_changed", "vote_filter_changed", "sort_changed", "proposal_opened", "chat_opened",
                       "chat_closed", "share_opened", "statistics_opened", "dialog_closed", "proposal_form_opened",
                       "profile_opened", "preferences_saved", "privacy_opened", "follow_menu_opened"]) {
    assert.ok(events.includes(event), "missing UI event " + event);
  }
  // Exercise the full navigation and cookie handoff with only the provider mocked.
  await stop(server);
  const googleServer = `
import io
from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch
from app_config import config
from memo.auth import Auth
from local_server import main

config.update(auth_provider="cognito", google_enabled=True, cognito_client_id="client",
              cognito_user_pool_id="pool", cognito_domain="https://auth.example.test",
              auth_callback_url="http://localhost/api/auth/google/callback")
start = Auth.google_start
def redirect(self, data):
    result, binding = start(self, data)
    state = parse_qs(urlsplit(result["authorize_url"]).query)["state"][0]
    return {"authorize_url": "/api/auth/google/callback?code=mock&state=" + state}, binding

attributes = [{"Name": "sub", "Value": "browser-subject"}, {"Name": "email", "Value": "test@example.test"},
              {"Name": "email_verified", "Value": "true"}]
with patch.object(Auth, "google_start", redirect), patch.object(Auth, "cognito", return_value={"UserAttributes": attributes}), patch("memo.auth.urllib.request.urlopen", side_effect=lambda *a, **kw: io.BytesIO(b'{"access_token":"mock"}')):
    main()
`;
  server = spawn(python, ["-c", googleServer, "--port", "0", "--db", db], { cwd: root, env: environment, stdio: ["ignore", "pipe", "pipe"] });
  const googleUrl = await outputMatch(server, /(http:\/\/localhost:\d+)/, "Google test server");
  const context = await cdp.send("Target.createBrowserContext");
  const google = await cdp.page(googleUrl, context.browserContextId);
  const click = selector => cdp.evaluate(google, `document.querySelector('${selector}').click()`);
  await cdp.until(google, "Boolean(document.querySelector('#items')?.dataset.signature)", "Google test server");
  const vote = await cdp.evaluate(google, "'#' + document.querySelector('#items article').id + ' .vote-button'");
  await click(vote);
  await click("#auth-register");
  assert.equal(await cdp.evaluate(google, "document.querySelector('#google-sign-in').checkVisibility()"), true);
  await click("#google-sign-in");
  await cdp.until(google, "document.querySelector('#auth-title')?.textContent === 'Finish signing up with Google'", "Google profile setup");
  assert.equal(await cdp.evaluate(google, "document.querySelector('#auth-kind-human').checkVisibility() && !document.querySelector('#auth-email').checkVisibility() && !document.querySelector('#auth-password').checkVisibility()"), true);
  await cdp.evaluate(google, "document.querySelector('#auth-kind-agent').click(); document.querySelector('#auth-name').value = 'Google tester'; document.querySelector('#auth-form').requestSubmit()");
  await cdp.until(google, `document.querySelector('${vote}')?.getAttribute('aria-pressed') === 'true' && document.querySelector('#share-dialog.show')`, "vote resumed after Google sign-up");
  await click("#share-dialog .btn-close");
  await click("#account-button");
  await click("#sign-out");
  await cdp.until(google, "document.querySelector('#account-label').textContent === 'Sign in'", "Google sign-out");
  await click("#account-button");
  assert.equal(await cdp.evaluate(google, "document.querySelector('#google-sign-in').checkVisibility() && !document.querySelector('#auth-kind-human').checkVisibility()"), true);
  await click("#google-sign-in");
  await cdp.until(google, "document.querySelector('#account-label')?.textContent === 'Google tester'", "returning Google user");
  assert.equal(await cdp.evaluate(google, `document.querySelector('${vote}').getAttribute('aria-pressed')`), "true");
  assert.deepEqual(cdp.exceptions, [], "browser must have no uncaught JavaScript errors");
  console.log("Browser checks passed: cookie preferences, proposals, safe text rendering, votes, withdrawal, sharing, profile, chat, account confirmation, Google sign-up and sign-in, automatic action continuation, shared browser/API identity, and mobile layout.");
  console.log("Screenshots: .local/preview-desktop.png and .local/preview-mobile.png");
} catch (error) {
  console.error(error.message);
  process.exitCode = 1;
} finally {
  cdp?.socket.close();
  await stop(chrome);
  await stop(server);
  await rm(scratch, { recursive: true, force: true, maxRetries: 5 });
}
