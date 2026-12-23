/* Run: node crm/test_mobile_patient_fixes.js. Synthetic DOM/transport only. */
"use strict";
const assert = require("node:assert/strict"), fs = require("node:fs"), path = require("node:path"), vm = require("node:vm"), test = require("node:test");
const agenda = fs.readFileSync(path.join(__dirname, "templates/crm/agenda_mobile.html"), "utf8").replace(/\r\n/g, "\n");
// Reuse only the existing synthetic helper definitions; do not register or alter
// any of the original tests. No browser, filesystem fixture DB or network.
let helpers = fs.readFileSync(path.join(__dirname, "test_mobile_pwa_panels.js"), "utf8");
helpers = helpers.slice(0, helpers.indexOf("for (const company of companies)"));
assert(helpers.includes("bridge = true, incomplete = false"));
helpers = helpers.replace("bridge = true, incomplete = false", "bridge = true, directory = null, incomplete = false")
  .replace("if (bridge) window.clinicalPwaPanels = {hydrate: (panel, data) => hydrated.push({panel, data})};", "if (bridge) window.clinicalPwaPanels = {hydrate: (panel, data) => hydrated.push({panel, data}), ...(directory ? {directory, deferred:directory.deferred} : {})};")
  .replace("const window = new Target();", "Object.setPrototypeOf(document,Target.prototype);document.handlers=new Map(); const window = new Target();");
const helperModule = {exports: {}};
vm.runInNewContext(helpers + "\nmodule.exports={fixture,Element,Target,flush};", {require, __dirname, module: helperModule, URL, console});
const {fixture, Element, Target, flush} = helperModule.exports;
Target.prototype.dispatchEvent = function(event) {this.dispatch(event.type, event);};
Element.prototype.closest = function(selector) {
  for (let node = this; node; node = node.parentNode) {
    if (selector[0] === "." && ((node.className || "").split(/\s+/).includes(selector.slice(1)) || node.classList.contains(selector.slice(1)))) return node;
  }
  return null;
};

function contactFixture({guard = true, abort = true} = {}) {
  const names = [{id: 1, nombre: "Synthetic A"}, {id: 2, nombre: "Synthetic B"}];
  const nodes = Object.fromEntries(["patientDialog", "patientForm", "mobilePatientPicker", "id_paciente", "mobilePatientSearch", "mobilePatientResults", "mobilePatientSelected", "mobilePatientClear", "mobilePatientsData", "editor"].map(id => [id, new Element("div", {id})]));
  const select = nodes.id_paciente; select.options = []; select.add = option => select.options.push(option); select.value = "";
  nodes.mobilePatientPicker.dataset.searchUrl = "/authorized/patients/search/";
  nodes.mobilePatientResults.parentNode = nodes.mobilePatientPicker;
  nodes.mobilePatientsData.textContent = JSON.stringify(names);
  nodes.editor.classList.add("open");
  const document = new Target(), window = new Target(), requests = [], timers = new Map(), observers = [];
  let nextTimer = 0;
  const setTimer = (callback, delay) => {const id = ++nextTimer; timers.set(id, {callback, delay}); return id;};
  document.getElementById = id => nodes[id] || null;
  document.createElement = tag => new Element(tag);
  document.activeElement = nodes.mobilePatientSearch;
  window.location = {origin: "https://synthetic.invalid"};
  const env = {window, document, editor: nodes.editor, mobileMediaOnDemand: guard,
    setTimeout: setTimer, clearTimeout: id => timers.delete(id), URL,
    Event: class {constructor(type, properties) {this.type = type; Object.assign(this, properties);}},
    Option: class {constructor(text, value) {this.textContent = text; this.value = String(value); this.dataset = {};}},
    escapeHtml: value => String(value || ""),
    MutationObserver: class {constructor(callback) {observers.push(callback);} observe() {}},
    fetch: (url, options) => new Promise((resolve, reject) => requests.push({url, options, resolve, reject})),
    ...(abort ? {AbortController: class {constructor() {this.signal = {aborted: false};} abort() {this.signal.aborted = true;}}} : {}),
  };
  const start = agenda.indexOf("  const patientDialog="), end = agenda.indexOf("  function escapeHtml(value)", start);
  assert(start > 0 && end > start);
  vm.runInNewContext(agenda.slice(start, end) + "\nthis.api={searchPatients,choosePatient,hidePatientResults,renderPatientResults,rows:()=>mobilePatients};", env);
  return {env, api: env.api, nodes, requests, timers, window, document,
    async type(value) {nodes.mobilePatientSearch.value = value; env.api.searchPatients(); await this.tick(220);},
    async tick(delay) {for (const [id, timer] of [...timers]) if (timer.delay === delay) {timers.delete(id); timer.callback();} await flush();},
    async reply(index, patients) {requests[index].resolve({ok: true, json: () => Promise.resolve({results: patients})}); await flush();},
    close() {nodes.editor.classList.remove("open"); for (const observer of observers) observer([{oldValue: "sheet open"}]);},
    names() {return nodes.mobilePatientResults.children.map(button => button.innerHTML);},
  };
}
for (const abort of [true, false]) {
  test("appointment autocomplete rejects late A after B, abort=" + abort, async () => {
    const e = contactFixture({abort});
    await e.type("Synthetic A"); await e.type("Synthetic B");
    await e.reply(1, [{id: 2, nombre: "Synthetic B latest"}]);
    await e.reply(0, [{id: 3, nombre: "Synthetic A obsolete"}]);
    assert(e.names().every(value => value.includes("latest")));
    assert.equal(e.api.rows().some(row => row.id === 3), false);
    if (abort) assert.equal(e.requests[0].options.signal.aborted, true);
  });
  test("selection invalidates late results without changing the selected option, abort=" + abort, async () => {
    const e = contactFixture({abort}); await e.type("Synthetic A");
    e.api.choosePatient({id: 2, nombre: "Synthetic B selected"});
    await e.reply(0, [{id: 3, nombre: "Synthetic A obsolete"}]);
    assert.equal(e.nodes.id_paciente.value, "2"); assert.equal(e.nodes.id_paciente.options[0].textContent, "Synthetic B selected");
    assert.equal(e.nodes.mobilePatientSearch.value, "Synthetic B selected");
    assert.equal(e.nodes.mobilePatientResults.classList.contains("show"), false);
  });
}
test("an in-progress pointer choice cannot be replaced by network or lazy hydration", async () => {
  const e = contactFixture(); await e.type("Synthetic A");
  const button = e.nodes.mobilePatientResults.children[0];
  e.nodes.mobilePatientResults.dispatch("pointerdown", {target: button});
  await e.reply(0, [{id: 3, nombre: "Replacement"}]);
  e.api.renderPatientResults([{id: 4, nombre: "Lazy replacement"}]);
  assert.equal(e.nodes.mobilePatientResults.children[0], button);
  button.dispatch("click"); assert.equal(e.nodes.id_paciente.value, "1");
});
test("closed editor does not reopen results even after reopening before a late reply", async () => {
  const e = contactFixture({abort: false}); await e.type("Synthetic A");
  e.close(); e.nodes.editor.classList.add("open"); await e.reply(0, [{id: 3, nombre: "Obsolete"}]);
  assert.equal(e.nodes.mobilePatientResults.classList.contains("show"), false);
});
test("clear, outside-hide and pagehide invalidate pending searches", async () => {
  for (const action of ["clear", "hide", "pagehide"]) {
    const e = contactFixture({abort: false}); await e.type("Synthetic A");
    if (action === "clear") {e.nodes.mobilePatientSearch.value = ""; e.api.searchPatients();}
    if (action === "hide") e.api.hidePatientResults();
    if (action === "pagehide") {e.window.dispatch("pagehide"); e.window.dispatch("pageshow");}
    await e.reply(0, [{id: 3, nombre: "Obsolete"}]);
    assert(e.names().every(value => !value.includes("Obsolete")));
    assert.equal(e.api.rows().some(row => row.id === 3), false);
  }
});
test("opening a different panel invalidates appointment search without any form POST", async () => {
  const e = contactFixture(); await e.type("Synthetic A"); e.window.dispatch("clinical-pwa-panel-open", {detail: {id: "pacientes-app"}});
  await e.reply(0, [{id: 3, nombre: "Obsolete"}]);
  assert.equal(e.nodes.mobilePatientResults.classList.contains("show"), false);
  assert(e.requests.every(row => row.options.method === undefined));
});
test("outside the four-company guard the original autocomplete behavior is unchanged", async () => {
  const e = contactFixture({guard: false}); await e.type("Synthetic A"); await e.type("Synthetic B");
  await e.reply(1, [{id: 2, nombre: "New"}]); await e.reply(0, [{id: 3, nombre: "Old legacy"}]);
  assert(e.names().some(value => value.includes("Old legacy")));
  assert.equal(e.requests[0].options.signal, undefined);
});

function directoryFixture({abort = true, company = "hospital_mia", deferred = true} = {}) {
  const snapshot = {q: "", filter: "todos", favorites: []}, calls = [];
  const directory = {deferred, snapshot: () => snapshot, begin: reset => calls.push({kind: "begin", reset}),
    hydrate: (data, append) => calls.push({kind: "hydrate", data, append}), failed: () => calls.push({kind: "failed"})};
  const e = fixture(company, {directory, abort});
  return {...e, snapshot, calls,
    async change(values) {Object.assign(snapshot, values); e.window.dispatch("clinical-pwa-patients-change"); await e.tick();},
    more() {e.window.dispatch("clinical-pwa-patients-more");},
  };
}
function page(pageNumber = 1, total = 550, ids = [1, 2], totalAll = 550) {
  const more = pageNumber * 40 < total;
  return {patients: ids.map(id => ({id, nombre: "Synthetic " + id, agenda_paciente_id: 10000 + id, no_agendar: id === 2})),
    total, total_all: totalAll, page: pageNumber, page_size: 40, has_more: more, next_page: more ? pageNumber + 1 : null, recent_ids: [1, 2]};
}
for (const company of ["hospital_mia", "medical_spa", "luque_aestetic", "serviciosmedicos"]) {
  test(company + ": paged directory stays on its guarded original app path", async () => {
    const e = directoryFixture({company}); e.open("pacientes-app"); await flush();
    assert.equal(new URL(e.requests[0].url).pathname, "/" + company + "/agenda/app/");
    e.respond(0, "patients", page()); await flush(); assert.equal(e.calls.at(-1).kind, "hydrate");
  });
}
test("full directory opts into bounded reads while keeping names and favorite ids out of URLs", async () => {
  const e = directoryFixture(); e.open("pacientes-app"); await flush();
  const url = new URL(e.requests[0].url);
  assert.equal(url.searchParams.get("directory"), "1"); assert.equal(url.searchParams.get("page_size"), "40");
  e.respond(0, "patients", page()); await flush();
  await e.change({q: "Synthetic José", filter: "favoritos", favorites: ["2", "500"]});
  const request = e.requests[1]; assert(!request.url.includes("Jos") && !request.url.includes("500"));
  assert.equal(request.options.headers["X-Clinica-Panel-Query"], encodeURIComponent("Synthetic José"));
  assert.equal(request.options.headers["X-Clinica-Patient-Favorites"], "2,500");
});
test("older matching patients beyond320 are accepted and all550 can be paginated", async () => {
  const e = directoryFixture(); e.open("pacientes-app"); await flush();
  for (let number = 1; number <= 14; number++) {
    const first = (number - 1) * 40 + 1, ids = Array.from({length: Math.min(40, 551 - first)}, (_, index) => first + index);
    e.respond(number - 1, "patients", page(number, 550, ids)); await flush();
    if (number < 14) {e.more(); e.more(); await flush(); assert.equal(e.requests.length, number + 1);}
  }
  assert.equal(e.calls.filter(call => call.kind === "hydrate").flatMap(call => call.data.patients).length, 550);
  await e.change({q: "older exact"}); e.respond(14, "patients", page(1, 1, [549])); await flush();
  assert.equal(e.calls.at(-1).data.patients[0].id, 549); assert.equal(e.calls.at(-1).append, false);
});
test("query/filter changes reject stale directory responses without AbortController", async () => {
  const e = directoryFixture({abort: false}); e.open("pacientes-app"); await flush();
  await e.change({q: "Newest", filter: "restringidos"});
  e.respond(1, "patients", page(1, 1, [500])); await flush();
  e.respond(0, "patients", page()); await flush();
  const hydrated = e.calls.filter(call => call.kind === "hydrate"); assert.equal(hydrated.length, 1); assert.equal(hydrated[0].data.patients[0].id, 500);
});
test("each existing filter is sent without inventing a new permission or payment request", async () => {
  const e = directoryFixture(); e.open("pacientes-app"); await flush(); e.respond(0, "patients", page()); await flush();
  for (const filter of ["recientes", "cita", "alertas", "restringidos", "favoritos", "frecuentes", "todos"]) {
    await e.change({filter, favorites: filter === "favoritos" ? ["1"] : []});
    const index = e.requests.length - 1; assert.equal(new URL(e.requests[index].url).searchParams.get("patient_filter"), filter);
    e.respond(index, "patients", page(1, 1, [1])); await flush();
  }
  assert(e.requests.every(request => request.options.method === "GET"));
});
test("directory errors preserve the query and retry only on explicit action", async () => {
  const e = directoryFixture(); e.open("pacientes-app"); await flush(); e.requests[0].reject(new Error("offline")); await flush();
  assert.equal(e.calls.at(-1).kind, "failed"); e.open("pacientes-app"); await flush(); assert.equal(e.requests.length, 1);
  e.document.getElementById("pwa-lazy-status-patients").children[0].dispatch("click"); await flush();
  assert.equal(e.requests.length, 2); e.respond(1, "patients", page()); await flush(); assert.equal(e.calls.at(-1).kind, "hydrate");
});
test("late next pages cannot reopen a hidden/suspended directory after a new query", async () => {
  const e = directoryFixture({abort: false}); e.open("pacientes-app"); await flush(); e.respond(0, "patients", page()); await flush();
  e.more(); await flush(); e.window.dispatch("pagehide"); e.respond(1, "patients", page(2)); await flush();
  assert.equal(e.calls.filter(call => call.kind === "hydrate").length, 1);
  e.window.dispatch("pageshow"); await flush(); assert.equal(e.requests.length, 2);
});
test("company/path changes discard an old directory read before touching identity cache", async () => {
  const e = directoryFixture({company: "serviciosmedicos"}); e.open("pacientes-app"); await flush();
  e.window.location.pathname = "/medical_spa/agenda/app/";
  e.respond(0, "patients", page()); await flush(); assert.equal(e.calls.some(call => call.kind === "hydrate"), false);
});
test("POST-error patient-only mode leaves eager invoice filtering and every other reader untouched", async () => {
  const e = directoryFixture({deferred: false});
  e.list.innerHTML = "Original eager invoice rows";
  e.editor.classList.add("open"); e.window.dispatch("pageshow"); await flush(); assert.equal(e.requests.length, 0);
  for (const id of ["factura-app", "productos-app", "facturas-app", "editor"]) {e.open(id); await flush();}
  assert.equal(e.requests.length, 0); assert.equal(e.search.dataset.invoiceSearchReady, undefined);
  assert.equal(e.list.innerHTML, "Original eager invoice rows");
  for (const panel of Object.values(e.panels)) panel.classList.toggle("active", panel.id === "pacientes-app");
  e.document.dispatch("click", {target: {closest: () => true}}); await e.frame();
  assert.equal(e.requests.length, 1); assert.equal(new URL(e.requests[0].url).searchParams.get("pwa_panel"), "patients");
  e.respond(0, "patients", page(1, 1, [549])); await flush();
  assert.equal(e.calls.at(-1).data.patients[0].id, 549);
  assert.equal(e.list.innerHTML, "Original eager invoice rows"); assert.equal(e.search.dataset.invoiceSearchReady, undefined);
});
for (const mutate of [data => {data.patients = [null];}, data => {data.recent_ids = ["wrong"];}, data => {data.page_size = 320;}, data => {data.has_more = false;}, data => {data.extra = true;}]) {
  test("malformed directory envelopes do not hydrate cached patient identities", async () => {
    const e = directoryFixture(); e.open("pacientes-app"); await flush(); const data = page(); mutate(data);
    e.respond(0, "patients", data); await flush(); assert.equal(e.calls.some(call => call.kind === "hydrate"), false);
    assert.equal(e.calls.at(-1).kind, "failed");
  });
}
for (const deferred of [true, false]) test("actual directory bridge preserves identity, bound draft/cart and favorites, deferred=" + deferred, () => {
  const list = new Element("div"), summary = new Element("span"), more = new Element("button");
  const select = new Element("select"); select.value = "10002";
  const input = new Element("input"); input.value = "Typed patient remains";
  const cart = new Map([[1, {quantity: 3, price: 27.5}]]), draft = {note: "Do not lose", account: "7", invoiceDate: "2026-12-01"};
  const env = {window: {}, document: {activeElement: null}, CustomEvent: class {}, pwaLazyPanels: deferred, patientDirectoryEnabled: true,
    patientDirectoryState: {enabled: false, ids: [], total: 0, hasMore: false, pending: false, ready: false, failed: false},
    appPatients: [{id: 999, nombre: "Created locally"}], appProducts: [], inventoryProducts: [], inventoryEditUrls: {}, mobilePatients: [],
    patientFavorites: new Set(["550", "2"]), patientFilter: "todos", patientView: "grid", visiblePatients: 16,
    appPatientSearch: {value: ""}, appPatientList: list, patientResultsSummary: summary, patientsLoadMore: more,
    pwaLoadedPanels: new Set(), recentPatientIds: new Set(), premiumPatientExperience: true, mobileMediaOnDemand: false,
    patientInput: input, patientSelect: select, quickCart: cart, draft, requestsMore: 0,
    signalPatientDirectory() {env.requestsMore++;}, filteredAppPatients() {throw new Error("Paged rows must use authoritative response ids");},
    patientCardMarkup: patient => `<article data-id="${patient.id}">${patient.nombre}</article>`,
    renderQuickProducts() {}, renderInventoryProducts() {}, updateInventorySummary() {},
  };
  const renderStart = agenda.indexOf("  const renderAppPatients=()=>{"), renderEnd = agenda.indexOf("  appPatientSearch?.addEventListener", renderStart);
  const bridgeStart = agenda.indexOf("  if(pwaLazyPanels||patientDirectoryEnabled){\n    const mergePanelRows"), bridgeEnd = agenda.indexOf("  if(appRecovery)appRecovery.markFeaturesReady();", bridgeStart);
  const moreSource = agenda.split("\n").find(line => line.includes('patientsLoadMore?.addEventListener("click"'));
  vm.runInNewContext(agenda.slice(renderStart, renderEnd) + agenda.slice(bridgeStart, bridgeEnd) + moreSource + "\nthis.render=renderAppPatients;", env);
  assert.equal(env.window.clinicalPwaPanels.deferred, deferred);
  const directory = env.window.clinicalPwaPanels.directory, beforeCart = JSON.stringify([...cart]), beforeDraft = JSON.stringify(draft);
  directory.begin(true);
  directory.hydrate(page(1, 550, Array.from({length: 40}, (_, index) => index + 1)), false);
  assert.equal(summary.textContent, "550 pacientes"); assert.equal((list.innerHTML.match(/<article/g) || []).length, 16);
  more.dispatch("click"); assert.equal((list.innerHTML.match(/<article/g) || []).length, 32); assert.equal(env.requestsMore, 0);
  more.dispatch("click"); assert.equal(env.requestsMore, 1);
  directory.begin(false); directory.hydrate(page(2, 550, Array.from({length: 40}, (_, index) => index + 41)), true);
  assert.equal((list.innerHTML.match(/<article/g) || []).length, 48);
  assert.equal(env.appPatients.find(patient => patient.id === 2).no_agendar, true);
  assert.equal(env.appPatients.find(patient => patient.id === 2).agenda_paciente_id, 10002);
  directory.begin(true); directory.hydrate(page(1, 1, [550]), false);
  assert.match(list.innerHTML, /data-id="550"/); assert(!list.innerHTML.includes('data-id="1"'));
  assert.equal(select.value, "10002"); assert.equal(input.value, "Typed patient remains");
  assert.equal(JSON.stringify([...cart]), beforeCart); assert.equal(JSON.stringify(draft), beforeDraft);
  assert(env.appPatients.some(patient => patient.id === 999));
  env.patientFilter = "favoritos";
  assert.deepEqual(Array.from(directory.snapshot().favorites), ["2", "550"]);
});
