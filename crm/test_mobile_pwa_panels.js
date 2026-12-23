/* Run: node crm/test_mobile_pwa_panels.js. Synthetic DOM and transport only. */
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const template = fs.readFileSync(path.join(__dirname, "templates/crm/mobile_pwa_panels.html"), "utf8");
const agenda = fs.readFileSync(path.join(__dirname, "templates/crm/agenda_mobile.html"), "utf8").replace(/\r\n/g, "\n");
const companies = ["hospital_mia", "medical_spa", "luque_aestetic", "serviciosmedicos"];

class Target {
  constructor() { this.handlers = new Map(); }
  addEventListener(name, callback) {
    if (!this.handlers.has(name)) this.handlers.set(name, []);
    this.handlers.get(name).push(callback);
  }
  dispatch(name, extra = {}) {
    const event = {type: name, target: this, ...extra};
    for (const callback of this.handlers.get(name) || []) callback(event);
  }
}
class Element extends Target {
  constructor(tag = "div", attrs = {}) {
    super(); this.tagName = tag.toUpperCase(); this.attrs = {...attrs}; this.children = [];
    this.style = {}; this.dataset = {}; this.hidden = false; this.value = ""; this._html = ""; this._text = "";
    this.rectTop = 10000;
    const classes = new Set((attrs.class || "").split(/\s+/).filter(Boolean));
    this.classList = {contains: name => classes.has(name), add: name => classes.add(name),
      remove: name => classes.delete(name), toggle: (name, force) => {
        if (force === undefined ? !classes.has(name) : force) classes.add(name); else classes.delete(name);
      }};
  }
  get id() { return this.attrs.id || ""; }
  set id(value) { this.attrs.id = value; }
  get className() { return this.attrs.class || ""; }
  set className(value) { this.attrs.class = value; }
  setAttribute(name, value) { this.attrs[name] = String(value); }
  appendChild(child) { child.parentNode = this; this.children.push(child); return child; }
  insertBefore(child, sibling) {
    const index = this.children.indexOf(sibling);
    if (index < 0) throw new Error("Missing synthetic sibling");
    child.parentNode = this; this.children.splice(index, 0, child); return child;
  }
  set innerHTML(value) {
    this._html = value; this._text = ""; this.children = [];
    // Real browsers clear a select's options/selection when its HTML is replaced.
    if (this.tagName === "SELECT") this.value = "";
  }
  get innerHTML() { return this._html; }
  set textContent(value) { this._text = String(value); this.children = []; this._html = ""; }
  get textContent() { return this._text; }
  matches(selector) {
    if (selector.startsWith("#")) return this.id === selector.slice(1);
    if (selector.startsWith(".")) return selector.slice(1).split(".").every(name => this.classList.contains(name));
    const attr = selector.match(/^\[([^\]]+)\]$/);
    return attr ? Object.hasOwn(this.attrs, attr[1]) : this.tagName.toLowerCase() === selector;
  }
  querySelectorAll(selector) {
    const result = [];
    const visit = parent => parent.children.forEach(child => { if (child.matches(selector)) result.push(child); visit(child); });
    visit(this); return result;
  }
  querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
  insertAdjacentHTML(position, value) { assert.equal(position, "beforeend"); this._html += value; }
  getBoundingClientRect() { return {top: this.rectTop}; }
}
const flush = async () => { for (let count = 0; count < 16; count += 1) await Promise.resolve(); };
function fixture(company = "hospital_mia", {initial = "inicio-app", abort = true, observer = true, bridge = true, incomplete = false} = {}) {
  const root = new Element("main");
  const panels = {};
  for (const id of ["inicio-app", "pacientes-app", "factura-app", "productos-app", "facturas-app", "agenda-app"])
    panels[id] = root.appendChild(new Element("section", {id, class: "mobile-app-screen" + (id === initial ? " active" : "")}));
  const patientList = panels["pacientes-app"].appendChild(new Element("div", {id: "appPatientList"}));
  const productList = panels["factura-app"].appendChild(new Element("div", {id: "quickProductResults"}));
  const stockList = panels["productos-app"].appendChild(new Element("div", {id: "inventoryProductList"}));
  const editor = root.appendChild(new Element("section", {id: "editor", class: initial === "editor" ? "open" : ""}));
  const picker = editor.appendChild(new Element("div", {id: "mobilePatientPicker"}));
  const invoicePanel = panels["facturas-app"];
  const search = invoicePanel.appendChild(new Element("div", {"data-mobile-invoice-search": ""}));
  search.hidden = true;
  const input = search.appendChild(new Element("input", {id: "mobileInvoiceSearch"}));
  const count = search.appendChild(new Element("span", {id: "mobileInvoiceSearchCount"}));
  const empty = incomplete ? null : search.appendChild(new Element("div", {"data-invoice-search-empty": ""}));
  const list = invoicePanel.appendChild(new Element("div", {class: "mobile-invoices-list"}));
  const document = {getElementById: id => root.querySelector("#" + id),
    createElement: tag => new Element(tag), querySelector: selector => root.querySelector(selector)};
  const window = new Target();
  window.location = {origin: "https://synthetic.invalid", pathname: "/" + company + "/agenda/app/"};
  for (const method of ["reload", "replace", "assign"]) window.location[method] = () => { throw new Error("Forbidden navigation: " + method); };
  for (const key of ["history", "localStorage", "sessionStorage", "caches"]) Object.defineProperty(window, key, {get() { throw new Error("Forbidden storage/history: " + key); }});
  window.innerHeight = 800;
  let timerNumber = 0;
  const timers = new Map(), frames = [], requests = [], hydrated = [], observed = [];
  window.setTimeout = (callback, delay) => { const id = ++timerNumber; timers.set(id, {callback, delay}); return id; };
  window.clearTimeout = id => timers.delete(id);
  window.requestAnimationFrame = callback => { frames.push(callback); };
  if (bridge) window.clinicalPwaPanels = {hydrate: (panel, data) => hydrated.push({panel, data})};
  const context = vm.createContext({window, document, URL, console,
    fetch: (url, options) => new Promise((resolve, reject) => requests.push({url, options, resolve, reject})),
    ...(abort ? {AbortController: class {
      constructor() { this.signal = {aborted: false}; }
      abort() { this.signal.aborted = true; }
    }} : {}),
    ...(observer ? {IntersectionObserver: class {
      constructor(callback) { this.callback = callback; }
      observe(element) { observed.push({element, callback: this.callback}); }
    }} : {}),
  });
  const source = template.match(/<script id="mobilePwaLazyPanels">([\s\S]*?)<\/script>/)[1]
    .replace('{{ empresa.slug|escapejs }}', company)
    .replace('{{ pwa_panel_url|escapejs }}', "/" + company + "/agenda/app/?fecha=2026-12-01&vista=mes#agenda-app");
  const run = () => vm.runInContext(source, context, {timeout: 1000});
  run();
  function open(id) {
    for (const panel of Object.values(panels)) panel.classList.toggle("active", panel.id === id);
    if (id === "editor") editor.classList.add("open");
    window.dispatch("clinical-pwa-panel-open", {detail: {id}});
  }
  function respond(index, panel, data, options = {}) {
    const record = requests[index];
    assert.ok(record, "A matching synthetic request must exist");
    record.resolve({ok: options.ok !== false, url: options.url || record.url,
      headers: {get: () => options.type || "application/json; charset=utf-8"},
      json: () => Promise.resolve(options.envelope || {ok: true, company, panel, data})});
  }
  return {root, panels, editor, picker, patientList, productList, stockList, window, document, context,
    search, input, count, empty, list, timers, frames, requests, hydrated, observed, run, open, respond,
    async tick(delay = 220) { for (const [id, timer] of [...timers]) if (timer.delay === delay) { timers.delete(id); timer.callback(); } await flush(); },
    async frame() { const callbacks = frames.splice(0); callbacks.forEach(callback => callback()); await flush(); },
    async type(value) { input.value = value; input.dispatch("input"); await this.tick(); },
    nearEnd() { if (observed[0]) { observed[0].element.rectTop = 0; observed[0].callback([{isIntersecting: true}]); }
      else { invoicePanel.children.find(child => child.attrs["aria-hidden"] === "true").rectTop = 0; window.dispatch("scroll"); } },
  };
}
function invoiceData(page = 1, total = 2, html = "<article>synthetic invoice</article>", totalAll = total) {
  const more = page * 25 < total;
  return {html, total, total_all: totalAll, page, page_size: 25, has_more: more, next_page: more ? page + 1 : null};
}
function validData(panel) {
  if (panel === "patients") return {patients: [{id: 2, nombre: "Synthetic Patient"}]};
  if (panel === "products") return {products: [{id: 3, nombre: "Synthetic Product"}]};
  if (panel === "contacts") return {contacts: [{id: 2, nombre: "Synthetic Patient"}]};
  return {inventory_products: [{id: 3, existencia: "5.000"}], inventory_edit_urls: {3: "/protected/edit/3/"}};
}

for (const company of companies) {
  test(company + ": Inicio and Citas do not fetch hidden directories or invoice rows", async () => {
    const e = fixture(company); await flush();
    assert.equal(e.requests.length, 0);
    e.open("agenda-app"); await flush();
    assert.equal(e.requests.length, 0);
    assert.equal(e.search.dataset.invoiceSearchReady, "1");
    assert.equal(e.search.handlers.get("input"), undefined);
  });
  test(company + ": each mapped panel hydrates once without duplicate in-flight reads", async () => {
    const e = fixture(company);
    const mapping = [["pacientes-app", "patients"], ["factura-app", "products"], ["productos-app", "inventory"], ["editor", "contacts"]];
    for (const [id, panel] of mapping) {
      const index = e.requests.length;
      e.open(id); e.open(id); await flush();
      assert.equal(e.requests.length, index + 1);
      const url = new URL(e.requests[index].url);
      assert.equal(url.pathname, "/" + company + "/agenda/app/");
      assert.equal(url.search, "?pwa_panel=" + panel);
      assert.equal(url.hash, "");
      assert.equal(e.requests[index].options.method, "GET");
      assert.equal(e.requests[index].options.cache, "no-store");
      assert.equal(e.requests[index].options.credentials, "same-origin");
      e.respond(index, panel, validData(panel)); await flush();
      assert.equal(e.hydrated.at(-1).panel, panel);
      e.open(id); await flush(); assert.equal(e.requests.length, index + 1);
    }
  });
  test(company + ": direct invoice deep link requests only its first page", async () => {
    const e = fixture(company, {initial: "facturas-app"}); await flush();
    assert.equal(e.requests.length, 1);
    assert.equal(new URL(e.requests[0].url).searchParams.get("pwa_panel"), "invoices");
    e.respond(0, "invoices", invoiceData()); await flush();
    assert.equal(e.list.innerHTML, "<article>synthetic invoice</article>");
    assert.equal(e.count.textContent, "2 facturas en esta empresa");
    e.run(); e.open("facturas-app"); await flush(); assert.equal(e.requests.length, 1);
    assert.equal(e.input.handlers.get("input").length, 1);
  });
}
test("detects a directly opened editor without fetching other directories", async () => {
  const e = fixture("hospital_mia", {initial: "editor"}); await flush();
  assert.equal(e.requests.length, 1);
  assert.equal(new URL(e.requests[0].url).searchParams.get("pwa_panel"), "contacts");
});
test("the products panel does not trigger lots, stock or contacts", async () => {
  const e = fixture(); e.open("factura-app"); await flush();
  assert.equal(e.requests.length, 1);
  e.respond(0, "products", validData("products")); await flush();
  assert.deepEqual(e.hydrated.map(row => row.panel), ["products"]);
});
test("unsupported companies and missing closure bridge remain inert", async () => {
  const unrelated = fixture("other_company", {initial: "facturas-app"}); await flush();
  assert.equal(unrelated.requests.length, 0);
  assert.equal(unrelated.window.clinicalPwaLazyPanels, undefined);
  const missing = fixture("hospital_mia", {bridge: false, initial: "facturas-app"}); await flush();
  assert.equal(missing.requests.length, 0);
  assert.equal(missing.search.dataset.invoiceSearchReady, undefined);
});
test("an incomplete search toolbar does not request or hijack invoice filtering", async () => {
  const e = fixture("hospital_mia", {incomplete: true, initial: "facturas-app"}); await flush();
  assert.equal(e.requests.length, 0);
  assert.equal(e.search.dataset.invoiceSearchReady, undefined);
});
test("invoice customer search is sent only in an encoded header, never a URL or history", async () => {
  const e = fixture(); e.open("facturas-app"); await flush();
  e.respond(0, "invoices", invoiceData(1, 30)); await flush();
  await e.type("  Synthetic José González  ");
  const request = e.requests[1], url = new URL(request.url);
  assert.deepEqual([...url.searchParams.keys()], ["pwa_panel", "page", "page_size"]);
  assert.equal(request.options.headers["X-Clinica-Panel-Query"], encodeURIComponent("Synthetic José González"));
  assert.ok(!request.url.includes("Synthetic") && !request.url.includes("Jos") && !request.url.includes("q="));
  e.respond(1, "invoices", invoiceData(1, 1, "<article>matching row beyond first page</article>", 30)); await flush();
  assert.equal(e.count.textContent, "1 de 30 facturas");
  assert.match(e.list.innerHTML, /beyond first page/);
});
test("rapid searches discard late replies without relying on AbortController", async () => {
  const e = fixture("hospital_mia", {abort: false}); e.open("facturas-app"); await flush();
  e.respond(0, "invoices", invoiceData()); await flush();
  await e.type("Synthetic First"); await e.type("Synthetic Second");
  e.respond(2, "invoices", invoiceData(1, 1, "second", 7)); await flush();
  e.respond(1, "invoices", invoiceData(1, 1, "first", 7)); await flush();
  assert.equal(e.list.innerHTML, "second"); assert.equal(e.count.textContent, "1 de 7 facturas");
});
test("search changes abort old read and never resubmit invoice forms", async () => {
  const e = fixture(); e.open("facturas-app"); await flush();
  await e.type("Synthetic First"); assert.equal(e.requests[0].options.signal.aborted, true);
  e.respond(0, "invoices", invoiceData(1, 2, "stale")); await flush();
  assert.equal(e.list.innerHTML, "");
  e.respond(1, "invoices", invoiceData(1, 1, "current", 2)); await flush();
  assert.equal(e.list.innerHTML, "current"); assert.ok(e.requests.every(row => row.options.method === "GET"));
});
test("pagination appends unchanged server rows and deduplicates concurrent triggers", async () => {
  const e = fixture(); e.open("facturas-app"); await flush();
  e.respond(0, "invoices", invoiceData(1, 51, "page-one")); await flush();
  e.nearEnd(); e.nearEnd(); await flush(); assert.equal(e.requests.length, 2);
  assert.equal(new URL(e.requests[1].url).searchParams.get("page"), "2");
  e.respond(1, "invoices", invoiceData(2, 51, "page-two")); await flush();
  assert.equal(e.list.innerHTML, "page-onepage-two");
  await e.frame(); assert.equal(e.requests.length, 3);
  e.respond(2, "invoices", invoiceData(3, 51, "page-three")); await flush();
  await e.frame(); e.nearEnd(); await flush();
  assert.equal(e.requests.length, 3);
  assert.equal(e.list.innerHTML, "page-onepage-twopage-three");
});
test("older page replies cannot contaminate a newer customer query", async () => {
  const e = fixture("hospital_mia", {abort: false}); e.open("facturas-app"); await flush();
  e.respond(0, "invoices", invoiceData(1, 40, "old first")); await flush();
  e.nearEnd(); await flush(); await e.type("Synthetic New");
  e.respond(2, "invoices", invoiceData(1, 1, "new query only", 40)); await flush();
  e.respond(1, "invoices", invoiceData(2, 40, "old second")); await flush();
  assert.equal(e.list.innerHTML, "new query only");
});
test("no-match and empty-company messages retain original semantics", async () => {
  const e = fixture(); e.open("facturas-app"); await flush();
  e.respond(0, "invoices", invoiceData(1, 0, "original empty-company message")); await flush();
  await e.type("Synthetic Absent"); e.respond(1, "invoices", invoiceData(1, 0, "", 0)); await flush();
  assert.equal(e.empty.hidden, true); assert.equal(e.count.textContent, "0 de 0 facturas");
  await e.type("Synthetic Other"); e.respond(2, "invoices", invoiceData(1, 0, "", 12)); await flush();
  assert.equal(e.empty.hidden, false); assert.equal(e.count.textContent, "0 de 12 facturas");
});
test("a failed page is retried explicitly, with no automatic loop or false zero", async () => {
  const e = fixture(); e.open("facturas-app"); await flush();
  e.requests[0].reject(new Error("Synthetic offline")); await flush();
  assert.match(e.count.textContent, /No se pudieron/); e.open("facturas-app"); e.nearEnd(); await flush();
  assert.equal(e.requests.length, 1);
  const notice = e.panels["facturas-app"].children.find(child => child.attrs.role === "status");
  notice.children[0].dispatch("click"); await flush(); assert.equal(e.requests.length, 2);
  e.respond(1, "invoices", invoiceData()); await flush(); assert.match(e.count.textContent, /^2 facturas/);
});
test("failed next-page retry preserves already visible PDF/detail rows", async () => {
  const e = fixture(); e.open("facturas-app"); await flush();
  const original = '<article><a href="/protected/pdf/">PDF</a><a href="/protected/detail/">Detalle</a></article>';
  e.respond(0, "invoices", invoiceData(1, 26, original)); await flush();
  e.nearEnd(); await flush(); e.requests[1].reject(new Error("Synthetic failure")); await flush();
  assert.equal(e.list.innerHTML, original); e.nearEnd(); await flush(); assert.equal(e.requests.length, 2);
  const notice = e.panels["facturas-app"].children.find(child => child.attrs.role === "status");
  notice.children[0].dispatch("click"); await flush();
  assert.equal(new URL(e.requests[2].url).searchParams.get("page"), "2");
});
for (const invalid of ["foreign-company", "foreign-panel", "html-response", "failed-status", "unknown-key", "foreign-url", "oversized-patients", "malformed-row"]) {
  test("directory rejects " + invalid + " and exposes only explicit read-only retry", async () => {
    const e = fixture(); e.open("pacientes-app"); await flush();
    const data = validData("patients"), options = {};
    if (invalid === "foreign-company") options.envelope = {ok: true, company: "medical_spa", panel: "patients", data};
    if (invalid === "foreign-panel") options.envelope = {ok: true, company: "hospital_mia", panel: "contacts", data};
    if (invalid === "html-response") options.type = "text/html";
    if (invalid === "failed-status") options.ok = false;
    if (invalid === "unknown-key") data.unexpected = true;
    if (invalid === "foreign-url") options.url = "https://foreign.invalid/";
    if (invalid === "oversized-patients") data.patients = Array.from({length: 321}, (_, id) => ({id}));
    if (invalid === "malformed-row") data.patients = [null];
    e.respond(0, "patients", data, options); await flush();
    assert.equal(e.hydrated.length, 0);
    e.open("pacientes-app"); await flush(); assert.equal(e.requests.length, 1);
    const notice = e.document.getElementById("pwa-lazy-status-patients");
    assert.match(notice.textContent, /se conservan/); notice.children[0].dispatch("click"); await flush();
    assert.equal(e.requests.length, 2); assert.equal(e.requests[1].options.method, "GET");
    e.respond(1, "patients", validData("patients")); await flush(); assert.equal(e.hydrated.length, 1);
  });
}
test("timeouts stop an in-flight read and permit explicit retry only", async () => {
  const e = fixture(); e.open("pacientes-app"); await flush(); await e.tick(15000);
  assert.equal(e.requests[0].options.signal.aborted, true);
  assert.equal(e.hydrated.length, 0); e.open("pacientes-app"); await flush(); assert.equal(e.requests.length, 1);
  e.respond(0, "patients", validData("patients")); await flush(); assert.equal(e.hydrated.length, 0);
});
test("pagehide invalidates late directory/invoice replies; pageshow resumes missing data only", async () => {
  const e = fixture("serviciosmedicos", {abort: false}); e.open("pacientes-app"); await flush();
  e.window.dispatch("pagehide"); e.respond(0, "patients", validData("patients")); await flush();
  assert.equal(e.hydrated.length, 0); e.window.dispatch("pageshow"); await flush(); assert.equal(e.requests.length, 2);
  e.respond(1, "patients", validData("patients")); await flush();
  e.window.dispatch("pagehide"); e.window.dispatch("pageshow"); await flush(); assert.equal(e.requests.length, 2);
  e.open("facturas-app"); await flush(); e.window.dispatch("pagehide");
  e.respond(2, "invoices", invoiceData(1, 1, "obsolete page")); await flush(); assert.equal(e.list.innerHTML, "");
  e.window.dispatch("pageshow"); await flush(); assert.equal(e.requests.length, 4);
});
test("a changed company/path cannot hydrate or retry the old page", async () => {
  const e = fixture("serviciosmedicos"); e.open("pacientes-app"); await flush();
  e.window.location.pathname = "/medical_spa/agenda/app/";
  e.respond(0, "patients", validData("patients")); await flush(); assert.equal(e.hydrated.length, 0);
  e.open("productos-app"); await flush(); assert.equal(e.requests.length, 1);
});
test("older browsers can page explicitly without IntersectionObserver", async () => {
  const e = fixture("hospital_mia", {observer: false}); e.open("facturas-app"); await flush();
  e.respond(0, "invoices", invoiceData(1, 26)); await flush();
  const more = e.panels["facturas-app"].children.find(child => child.textContent === "Ver más facturas");
  assert.equal(more.hidden, false); more.dispatch("click"); await flush(); assert.equal(e.requests.length, 2);
});
test("an overlong search does not send any customer query", async () => {
  const e = fixture(); e.open("facturas-app"); await flush(); e.respond(0, "invoices", invoiceData()); await flush();
  await e.type("x".repeat(201)); assert.equal(e.requests.length, 1); assert.match(e.count.textContent, /Revisá/);
});
for (const change of [data => { data.page = 2; }, data => { data.page_size = 50; }, data => { data.has_more = true; },
  data => { data.total_all = -1; }, data => { data.q = "unexpected"; }, data => { data.html = "x".repeat(512001); }]) {
  test("malformed invoice pages never replace authorized rows", async () => {
    const e = fixture(); e.open("facturas-app"); await flush(); const data = invoiceData(); change(data);
    e.respond(0, "invoices", data); await flush(); assert.equal(e.list.innerHTML, ""); assert.match(e.count.textContent, /No se pudieron/);
  });
}
test("the actual closure bridge preserves drafts, cart prices, local products and selected patient", () => {
  const start = agenda.indexOf("  if(pwaLazyPanels||patientDirectoryEnabled){\n    const mergePanelRows");
  const end = agenda.indexOf("  if(appRecovery)appRecovery.markFeaturesReady();", start);
  assert.ok(start > 0 && end > start);
  const code = agenda.slice(start, end);
  const select = new Element("select"); select.value = "17";
  const input = new Element("input"); input.value = "Typed patient remains unchanged";
  const patientResults = new Element("div", {class: "show"});
  const drafts = {note: "unsaved clinical note", account: "4", invoiceDate: "2026-11-29", tax: "3", warehouse: "8"};
  const cart = new Map([[81, {cantidad: 3, precio: 27.5, descuento: 5}]]);
  const env = {window: {}, document: {activeElement: input}, pwaLazyPanels: true, patientDirectoryEnabled: false,
    appPatients: [{id: 999, nombre: "Created locally"}], appProducts: [{id: 81, nombre: "New local product", precio: 27.5}],
    inventoryProducts: [], inventoryEditUrls: {}, mobilePatients: [{id: 17, nombre: "Selected original"}, {id: 999, nombre: "Created locally"}],
    recentPatientIds: new Set(), pwaLoadedPanels: new Set(), patientInput: input, patientSelect: select,
    patientResults, quickCart: cart, drafts, calls: [],
    renderAppPatients() { env.calls.push("patients"); }, renderQuickProducts() { env.calls.push("products"); },
    updateInventorySummary() { env.calls.push("inventory-summary"); }, renderInventoryProducts() { env.calls.push("inventory"); },
    localPatientSearch(value) { assert.equal(value, input.value); return ["preserved search"]; },
    renderPatientResults(matches) { assert.deepEqual(matches, ["preserved search"]); env.calls.push("contacts"); },
  };
  vm.runInNewContext(code, env, {timeout: 1000});
  const beforeDrafts = JSON.stringify(drafts), beforeCart = JSON.stringify([...cart]);
  for (const panel of ["patients", "products", "inventory", "contacts"]) env.window.clinicalPwaPanels.hydrate(panel, validData(panel));
  assert.equal(input.value, "Typed patient remains unchanged"); assert.equal(select.value, "17");
  assert.equal(JSON.stringify(drafts), beforeDrafts); assert.equal(JSON.stringify([...cart]), beforeCart);
  assert.deepEqual(env.appProducts.map(row => row.id), [81, 3]);
  assert.deepEqual(env.appPatients.map(row => row.id), [999, 2]);
  assert.deepEqual(env.mobilePatients.map(row => row.id), [17, 999, 2]);
  assert.equal(env.inventoryEditUrls[3], "/protected/edit/3/");
  assert.deepEqual(env.calls, ["patients", "products", "inventory-summary", "inventory", "contacts"]);
  const manyContacts = Array.from({length: 70000}, (_, index) => ({id: 100000 + index, nombre: "Synthetic large-directory contact"}));
  env.document.activeElement = null;
  env.window.clinicalPwaPanels.hydrate("contacts", {contacts: manyContacts});
  assert.equal(env.mobilePatients.length, 70003);
  assert.equal(select.value, "17"); assert.equal(JSON.stringify([...cart]), beforeCart);
});
