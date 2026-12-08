const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const source = fs.readFileSync(path.join(__dirname, "..", "static", "clinica", "patient_document.js"), "utf8");

function control(name, value, marker, attributes = {}) {
    const attrs = new Map(Object.entries({[marker]: "true", ...attributes}));
    return {
        nodeType: 1, name, value,
        getAttribute(name) { return attrs.has(name) ? attrs.get(name) : null; },
        setAttribute(name, value) { attrs.set(name, String(value)); },
        removeAttribute(name) { attrs.delete(name); },
        matches(selector) { return selector === `[${marker}]`; },
    };
}

function form(...controls) {
    const result = {
        nodeType: 1,
        matches() { return false; },
        querySelectorAll(selector) { return controls.filter(item => item.matches(selector)); },
    };
    controls.forEach(item => { item.form = result; });
    return result;
}

function start(...forms) {
    const handlers = new Map();
    const timers = [];
    let observer;
    const document = {
        readyState: "complete", documentElement: {},
        querySelectorAll(selector) { return forms.flatMap(item => item.querySelectorAll(selector)); },
        addEventListener(name, handler) {
            if (!handlers.has(name)) handlers.set(name, []);
            handlers.get(name).push(handler);
        },
    };
    const window = {
        setTimeout(handler) { timers.push(handler); },
        MutationObserver: class {
            constructor(callback) { observer = callback; }
            observe() {}
        },
    };
    vm.runInNewContext(source, {document, window});
    return {
        dispatch(name, target) { (handlers.get(name) || []).forEach(handler => handler({target})); },
        insert(node) { observer([{addedNodes: [node]}]); },
        flushTimers() { while (timers.length) timers.shift()(); },
    };
}

test("switching document types changes the keyboard without clearing or rewriting the number", () => {
    const type = control("tipo_id", "cc", "data-document-type");
    const number = control("identidad", "AB-000123", "data-document-number", {maxlength: "20"});
    const ui = start(form(type, number));
    assert.equal(number.getAttribute("inputmode"), "numeric");
    assert.equal(number.getAttribute("pattern"), "[0-9]*");
    for (const selected of ["pasaporte", "residente", "otro"]) {
        type.value = selected;
        ui.dispatch("change", type);
        assert.equal(number.getAttribute("inputmode"), "text");
        assert.equal(number.getAttribute("pattern"), null);
        assert.equal(number.value, "AB-000123");
        assert.equal(number.getAttribute("maxlength"), "20");
    }
    type.value = "dni";
    ui.dispatch("change", type);
    assert.equal(number.getAttribute("pattern"), "[0-9]*");
    assert.equal(number.value, "AB-000123");
});

test("prefixed controls update only their corresponding document", () => {
    const firstType = control("first-tipo_id", "pasaporte", "data-document-type");
    const firstNumber = control("first-identidad", "P000123", "data-document-number");
    const secondType = control("second-tipo_id", "dni", "data-document-type");
    const secondNumber = control("second-identidad", "000123", "data-document-number");
    const ui = start(form(firstType, firstNumber, secondType, secondNumber));
    assert.equal(firstNumber.getAttribute("pattern"), null);
    assert.equal(secondNumber.getAttribute("pattern"), "[0-9]*");
    firstType.value = "residente";
    ui.dispatch("change", firstType);
    assert.equal(firstNumber.getAttribute("inputmode"), "text");
    assert.equal(secondNumber.getAttribute("inputmode"), "numeric");
    assert.equal(firstNumber.value, "P000123");
    assert.equal(secondNumber.value, "000123");
});

test("a newly inserted appointment modal initializes its document inputs", () => {
    const ui = start();
    const type = control("tipo_id", "residente", "data-document-type");
    const number = control("identidad", "CE-000123", "data-document-number", {pattern: "[0-9]*"});
    ui.insert(form(type, number));
    assert.equal(number.getAttribute("inputmode"), "text");
    assert.equal(number.getAttribute("pattern"), null);
    assert.equal(number.value, "CE-000123");
});

test("unchanged imported numbers remain editable, while changed numeric documents regain validation", () => {
    const original = "IMPORTED-000123456789012345";
    const type = control("tipo_id", "dni", "data-document-type");
    const number = control("identidad", original, "data-document-number", {
        "data-document-original-value": original,
        "data-document-original-type": "dni",
        maxlength: "30",
    });
    const container = form(type, number);
    const ui = start(container);
    assert.equal(number.getAttribute("pattern"), null);
    number.value = "CHANGED-00123";
    ui.dispatch("input", number);
    assert.equal(number.getAttribute("pattern"), "[0-9]*");
    type.value = "pasaporte";
    ui.dispatch("change", type);
    assert.equal(number.getAttribute("pattern"), null);
    ui.dispatch("reset", container);
    type.value = "dni";
    number.value = original;
    ui.flushTimers();
    assert.equal(number.getAttribute("pattern"), null);
    assert.equal(number.getAttribute("inputmode"), "text");
    assert.equal(number.getAttribute("maxlength"), "30");
    assert.equal(number.value, original);
});
