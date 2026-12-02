"use strict";
// Evaluate the actual Django-rendered scripts, with no browser or network API.
const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");
const payloads = JSON.parse(fs.readFileSync(0, "utf8"));
let checks = 0;
const eq = (actual, expected, message) => { assert.deepEqual(actual, expected, message); checks += 1; };
const ok = (value, message) => { assert.ok(value, message); checks += 1; };

class Target {
  constructor() { this.handlers = new Map(); }
  addEventListener(name, callback, options) {
    if (!this.handlers.has(name)) this.handlers.set(name, []);
    this.handlers.get(name).push({callback, options});
  }
  dispatch(name, values = {}) {
    const event = {prevented: false, stopped: false, preventDefault() { this.prevented = true; },
      stopPropagation() { this.stopped = true; }, ...values};
    for (const handler of this.handlers.get(name) || []) handler.callback(event);
    return event;
  }
}
class Element extends Target {
  constructor(tag, attrs = {}, parent = null) {
    super(); this.tagName = tag.toUpperCase(); this.attrs = {...attrs}; this.parentElement = parent;
    this.children = []; if (parent) parent.children.push(this);
    const classes = new Set((attrs.class || "").split(/\s+/).filter(Boolean));
    this.classMutations = [];
    this.classList = {contains: value => classes.has(value), add: value => {
      this.classMutations.push({operation: "add", value}); classes.add(value);
    }, remove: value => {
      this.classMutations.push({operation: "remove", value}); classes.delete(value);
    }, toggle: (value, force) => {
        this.classMutations.push({operation: "toggle", value});
        if (force === undefined ? !classes.has(value) : force) classes.add(value); else classes.delete(value);
      }};
    this.pauses = 0; this.loads = 0;
  }
  getAttribute(name) { return this.attrs[name] === undefined ? null : this.attrs[name]; }
  setAttribute(name, value) { this.attrs[name] = String(value); }
  hasAttribute(name) { return Object.hasOwn(this.attrs, name); }
  removeAttribute(name) { delete this.attrs[name]; }
  contains(target) { for (; target; target = target.parentElement) if (target === this) return true; return false; }
  matches(selector) {
    return selector.split(",").some(part => {
      part = part.trim();
      if (part.startsWith(".")) return part.slice(1).split(".").every(name => this.classList.contains(name));
      const attribute = part.match(/^\[([^=\]]+)(?:=['"]?([^'"\]]+)['"]?)?\]$/);
      if (attribute) return attribute[2] === undefined ? this.hasAttribute(attribute[1]) : this.getAttribute(attribute[1]) === attribute[2];
      return this.tagName === part.toUpperCase();
    });
  }
  closest(selector) { for (let element = this; element; element = element.parentElement) if (element.matches(selector)) return element; return null; }
  querySelectorAll(selector) {
    const result = [];
    const visit = element => { for (const child of element.children) { if (child.matches(selector)) result.push(child); visit(child); } };
    visit(this); return result;
  }
  pause() { this.pauses += 1; }
  load() { this.loads += 1; }
}

function contextFor() {
  const document = new Target();
  const root = new Element("body");
  document.hidden = false;
  document.querySelectorAll = selector => root.querySelectorAll(selector);
  const window = new Target();
  for (const target of [document, window]) {
    for (const key of ["fetch", "localStorage", "sessionStorage", "caches", "XMLHttpRequest"]) {
      Object.defineProperty(target, key, {get() { throw new Error("Forbidden transport/storage access: " + key); }});
    }
  }
  const context = vm.createContext({window, document, Element, URL, console});
  return {context, document, window, root};
}

function gestureEnvironment(payload, missing = "") {
  const env = contextFor();
  const {context, document, window, root} = env;
  const surface = new Element("main", payload.surface, root);
  const calendar = new Element("section", {id: "agenda-app", class: "active"}, surface);
  const content = new Element("div", {}, calendar);
  const strip = new Element("nav", {...payload.strip, "data-day-strip-swipe": ""}, calendar);
  const dayLink = new Element("a", {href: "?vista=dia&fecha=2026-11-28"}, strip);
  const outside = new Element("div", {}, surface);
  let now = 10000;
  let href = "https://testserver/" + payload.company + "/agenda/app/?fecha=2026-11-29&app=agenda#agenda-app";
  const navigations = [];
  let throwNavigation = false;
  const location = {origin: "https://testserver"};
  for (const method of ["reload", "replace", "assign"]) {
    location[method] = () => { throw new Error("Unexpected reload/alternate navigation: " + method); };
  }
  Object.defineProperty(location, "href", {get: () => href, set: value => {
    if (throwNavigation) throw new Error("Synthetic navigation failure");
    navigations.push(value); href = value;
  }});
  window.location = location;
  let modal = null;
  document.getElementById = id => id === "agenda-app" && missing !== "calendar" ? calendar : null;
  document.querySelector = selector => {
    if (selector === "[data-mobile-calendar-swipe]") return missing === "surface" ? null : surface;
    if (selector === ".sheet.open,dialog[open]") return modal;
    throw new Error("Unexpected document selector: " + selector);
  };
  context.Date = {now: () => now};
  vm.runInContext(payload.gestures, context, {timeout: 1000});
  const touch = (x, y, id = 7) => ({clientX: x, clientY: y, identifier: id});
  const start = (target = content, x = 200, y = 150, id = 7) => surface.dispatch("touchstart", {target, touches: [touch(x, y, id)]});
  const end = (target = content, x = 90, y = 150, id = 7) => surface.dispatch("touchend", {target, touches: [], changedTouches: [touch(x, y, id)]});
  return {...env, surface, calendar, strip, content, dayLink, outside, navigations, touch, start, end,
    advance: delta => { now += delta; }, modal: value => { modal = value; },
    failNavigation: value => { throwNavigation = value; },
    swipe(target = content, dx = -110, dy = 0) { start(target); end(target, 200 + dx, 150 + dy); }};
}

function testGestures(payload) {
  let e = gestureEnvironment(payload);
  const expectedNext = new URL(payload.surface["data-next-url"], e.window.location.href).href;
  e.calendar.classList.remove("active"); e.swipe(); eq(e.navigations.length, 0, "Inicio is not a calendar gesture surface");
  e.calendar.classList.add("active"); e.swipe(); eq(e.navigations, [expectedNext], "Horizontal calendar gesture preserves real date/filter URL");
  e.swipe(); eq(e.navigations.length, 1, "Cooldown stops duplicate touchend navigation");
  e.advance(1201); e.swipe(e.content, 110); eq(e.navigations.length, 2, "Cooldown expires without disabling controls");

  e = gestureEnvironment(payload);
  e.start(); e.surface.dispatch("touchmove", {touches: [e.touch(190, 190)]}); e.end();
  eq(e.navigations.length, 0, "Vertical scrolling cancels stale coordinates");
  const controls = [new Element("button", {}, e.calendar), new Element("input", {}, e.calendar),
    new Element("select", {}, e.calendar), new Element("textarea", {}, e.calendar),
    new Element("summary", {}, e.calendar), new Element("span", {role: "button"}, e.calendar),
    new Element("span", {contenteditable: "true"}, e.calendar), new Element("a", {}, e.calendar),
    new Element("span", {}, new Element("form", {}, e.calendar)), e.outside];
  for (const target of controls) { e.start(); e.start(target); e.end(target); }
  eq(e.navigations.length, 0, "Button/date/select/form taps cannot finish an earlier swipe");
  e.start(); e.surface.dispatch("touchcancel"); e.end(); eq(e.navigations.length, 0, "touchcancel clears tracking");
  e.start(); e.end(e.content, 90, 150, 9); eq(e.navigations.length, 0, "Unrelated finger identifier is ignored");
  e.start(); e.surface.dispatch("touchmove", {touches: [e.touch(190, 150), e.touch(180, 140, 8)]}); e.end();
  eq(e.navigations.length, 0, "Multitouch cancels tracking");
  e.start(); e.advance(1501); e.end(); eq(e.navigations.length, 0, "A slow scroll does not become navigation");
  e.start(); e.advance(-10); e.end(); eq(e.navigations.length, 0, "Clock reversal is safe");
  e.modal({}); e.swipe(); eq(e.navigations.length, 0, "Open sheet prevents calendar navigation");
  e.modal(null); e.start(); e.modal({}); e.end(); eq(e.navigations.length, 0, "Sheet opening during gesture cancels navigation");
  e.modal(null); e.start(); e.calendar.classList.remove("active"); e.end();
  eq(e.navigations.length, 0, "Leaving Agenda during gesture prevents navigation");

  e = gestureEnvironment(payload);
  const stripNext = new URL(payload.strip["data-next-url"], e.window.location.href).href;
  e.swipe(e.dayLink, -55); eq(e.navigations, [stripNext], "Day-strip swipe uses its real date URL");
  ok(!e.strip.classList.contains("is-dragging"), "Dragging class is released");
  const syntheticClick = e.surface.dispatch("click", {target: e.dayLink});
  ok(syntheticClick.prevented && syntheticClick.stopped, "Only trailing synthetic date-link click is suppressed");
  e.start(e.dayLink); e.end(e.dayLink, 200, 150);
  ok(!e.surface.dispatch("click", {target: e.dayLink}).prevented, "A deliberate date tap remains usable");
  e.advance(1300); e.swipe(e.dayLink, -55); e.advance(601);
  ok(!e.surface.dispatch("click", {target: e.dayLink}).prevented, "Click suppression expires");
  e.advance(1300); e.swipe(e.dayLink, -55);
  ok(!e.surface.dispatch("click", {target: e.content}).prevented, "Clicks outside strip remain usable");

  for (const [target, name] of [["window", "pageshow"], ["window", "pagehide"], ["document", "visibilitychange"]]) {
    e = gestureEnvironment(payload); e.swipe(e.dayLink); e.start(e.dayLink);
    e[target].dispatch(name); e.end(e.dayLink);
    eq(e.navigations.length, 1, name + " resets pending gesture");
    ok(!e.surface.dispatch("click", {target: e.dayLink}).prevented, name + " resets click suppression");
    e.swipe(); eq(e.navigations.length, 2, name + " releases cooldown after iOS lifecycle event");
  }
  for (const bad of ["https://other.invalid/private", "javascript:alert(1)", "http://["]) {
    e = gestureEnvironment(payload); e.surface.setAttribute("data-next-url", bad); e.swipe();
    eq(e.navigations.length, 0, "Unsafe/malformed navigation is rejected");
  }
  e = gestureEnvironment(payload); e.failNavigation(true); e.swipe(e.dayLink); e.failNavigation(false); e.swipe();
  eq(e.navigations.length, 1, "Navigation failure does not permanently freeze gestures");
  for (const missing of ["calendar", "surface"]) {
    e = gestureEnvironment(payload, missing); eq(e.surface.handlers.size, 0, "Missing DOM fails harmlessly");
  }
}

function testNativeDateTaps(payload) {
  let e = gestureEnvironment(payload);
  const originalHref = e.dayLink.getAttribute("href");
  e.start(e.dayLink);
  e.end(e.dayLink, 200, 150);
  eq(e.strip.classMutations, [], "Stationary date taps must not mutate DOM classes");
  eq(e.navigations.length, 0, "Native date tap is not replaced by scripted navigation");
  let click = e.surface.dispatch("click", {target: e.dayLink});
  ok(!click.prevented && !click.stopped, "First date-link click keeps its native browser action");
  eq(e.dayLink.getAttribute("href"), originalHref, "Native date URL is unchanged");

  for (const [dx, dy] of [[-47, 0], [47, 3], [0, 11]]) {
    e = gestureEnvironment(payload);
    e.start(e.dayLink);
    e.surface.dispatch("touchmove", {target: e.dayLink, touches: [e.touch(200 + dx, 150 + dy)]});
    e.end(e.dayLink, 200 + dx, 150 + dy);
    eq(e.strip.classMutations, [], "Sub-threshold finger drift keeps the strip DOM unchanged");
    eq(e.navigations.length, 0, "Sub-threshold finger drift does not navigate");
    click = e.surface.dispatch("click", {target: e.dayLink});
    ok(!click.prevented && !click.stopped, "Sub-threshold drift still allows first native date click");
  }

  e = gestureEnvironment(payload);
  e.start(e.dayLink);
  e.surface.dispatch("touchmove", {target: e.dayLink, touches: [e.touch(145, 152)]});
  ok(e.strip.classList.contains("is-dragging"), "Only a qualified horizontal move marks dragging");
  eq(e.strip.classMutations, [{operation: "add", value: "is-dragging"}], "Swipe has one deliberate drag-class mutation");
  e.surface.dispatch("touchmove", {target: e.dayLink, touches: [e.touch(140, 151)]});
  eq(e.strip.classMutations, [{operation: "add", value: "is-dragging"}], "Repeated horizontal moves do not rewrite the drag class");
  e.end(e.dayLink, 145, 152);
  eq(e.navigations.length, 1, "A real day-strip swipe still navigates exactly once");
  eq(e.strip.classMutations.map(item => item.operation), ["add", "remove"], "Real swipe releases its drag class");
  ok(!e.strip.classList.contains("is-dragging"), "No drag class remains after navigation");

  for (const cancel of ["vertical", "touchcancel"]) {
    e = gestureEnvironment(payload);
    e.start(e.dayLink);
    if (cancel === "vertical") e.surface.dispatch("touchmove", {target: e.dayLink, touches: [e.touch(203, 190)]});
    else e.surface.dispatch("touchcancel", {target: e.dayLink});
    e.end(e.dayLink, 200, 150);
    eq(e.strip.classMutations, [], cancel + " must not mutate classes for an unstarted swipe");
    eq(e.navigations.length, 0, cancel + " does not navigate");
    click = e.surface.dispatch("click", {target: e.dayLink});
    ok(!click.prevented && !click.stopped, cancel + " does not leave a suppressed date-link click");
  }
  for (const [target, event] of [["window", "pageshow"], ["window", "pagehide"], ["document", "visibilitychange"]]) {
    e = gestureEnvironment(payload);
    e.start(e.dayLink);
    e[target].dispatch(event);
    e.end(e.dayLink, 200, 150);
    eq(e.strip.classMutations, [], event + " does not mutate an untouched date strip");
    eq(e.navigations.length, 0, event + " does not reload/navigate the current date");
    click = e.surface.dispatch("click", {target: e.dayLink});
    ok(!click.prevented && !click.stopped, event + " preserves the first native date-link click");
  }
  e = gestureEnvironment(payload);
  e.start(e.dayLink);
  e.surface.dispatch("touchmove", {target: e.dayLink, touches: [e.touch(140, 150)]});
  e.surface.dispatch("touchcancel", {target: e.dayLink});
  e.end(e.dayLink, 140, 150);
  eq(e.navigations.length, 0, "Cancelling an actual swipe never navigates");
  eq(e.strip.classMutations.map(item => item.operation), ["add", "remove"], "Cancelling actual drag releases its class");
}

function testMedia(payload) {
  const e = contextFor();
  const hiddenPanel = new Element("section", {class: "mobile-app-screen"}, e.root);
  const visiblePanel = new Element("section", {class: "mobile-app-screen active"}, e.root);
  const hiddenAvatar = new Element("img", {"data-mobile-avatar-src": "/qa/hidden-avatar.jpg"}, hiddenPanel);
  const visibleAvatar = new Element("img", {"data-mobile-avatar-src": "/qa/visible-avatar.jpg"}, visiblePanel);
  const sheet = new Element("section", {class: "sheet"}, e.root);
  const photo = new Element("img", {"data-mobile-media-src": "/qa/private.jpg"}, sheet);
  const video = new Element("video", {"data-mobile-media-src": "/qa/private.mp4", preload: "none"}, sheet);
  const nativeLink = new Element("a", {href: "/qa/private.pdf"}, sheet);
  const unrelatedImage = new Element("img", {src: "/qa/logo.svg"}, visiblePanel);
  const draft = {patient: "synthetic", products: [1, 2], notes: "unsaved"};
  const draftBefore = JSON.stringify(draft);
  vm.runInContext(payload.media, e.context, {timeout: 1000});
  const api = e.window.clinicalMobileMedia;
  ok(api && typeof api.activateScope === "function", "Actual controller exposes documented API");
  eq(photo.getAttribute("src"), null, "Hidden clinical image never activates at startup");
  eq(video.getAttribute("src"), null, "Hidden clinical video never activates at startup");
  eq(hiddenAvatar.getAttribute("src"), null, "Hidden patient avatar never activates at startup");
  eq(visibleAvatar.getAttribute("src"), "/qa/visible-avatar.jpg", "Only visible patient avatar activates");
  api.activateScope(sheet); eq(photo.getAttribute("src"), null, "Explicit activation still respects hidden sheet");
  sheet.classList.add("open"); api.activateScope(sheet);
  eq(photo.getAttribute("src"), "/qa/private.jpg", "Opening authorized detail activates photo");
  eq(video.getAttribute("src"), "/qa/private.mp4", "Opening authorized detail activates video");
  api.deactivateScope(sheet); sheet.classList.remove("open");
  eq(photo.getAttribute("src"), null, "Closing detail releases decoded image");
  eq(video.getAttribute("src"), null, "Closing detail unloads video URL");
  eq(video.pauses, 1, "Closing detail stops playback"); eq(video.loads, 1, "Closing detail releases video resource");
  eq(nativeLink.getAttribute("href"), "/qa/private.pdf", "Original document link is not changed");
  eq(unrelatedImage.getAttribute("src"), "/qa/logo.svg", "Unrelated branding is untouched");
  visiblePanel.classList.remove("active"); api.deactivateScope(visiblePanel);
  hiddenPanel.classList.add("active"); api.activateScope(hiddenPanel);
  eq(visibleAvatar.getAttribute("src"), null, "Leaving patient panel unloads its avatar");
  eq(hiddenAvatar.getAttribute("src"), "/qa/hidden-avatar.jpg", "Entering patient panel activates avatar");
  e.document.hidden = true; e.document.dispatch("visibilitychange");
  eq(hiddenAvatar.getAttribute("src"), null, "Background iPhone releases deferred resources");
  e.document.hidden = false; e.document.dispatch("visibilitychange");
  eq(hiddenAvatar.getAttribute("src"), "/qa/hidden-avatar.jpg", "Foreground restores only visible resources");
  e.window.dispatch("pagehide"); eq(hiddenAvatar.getAttribute("src"), null, "pagehide releases resources");
  e.window.dispatch("pageshow"); eq(hiddenAvatar.getAttribute("src"), "/qa/hidden-avatar.jpg", "pageshow restores visible resources");
  eq(JSON.stringify(draft), draftBefore, "Optional media never alters unsaved clinical/form work");
}

for (const payload of payloads) { testNativeDateTaps(payload); testGestures(payload); testMedia(payload); }
process.stdout.write(JSON.stringify({companies: payloads.map(item => item.company), checks, transports: 0}));
