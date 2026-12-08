(function () {
    "use strict";

    const typeSelector = "[data-document-type]";
    const numberSelector = "[data-document-number]";
    const numericTypes = new Set(["cc", "dni", "rtn"]);

    function numberFor(type) {
        if (!type.form || !type.name || !type.name.endsWith("tipo_id")) return null;
        const name = type.name.slice(0, -"tipo_id".length) + "identidad";
        return Array.from(type.form.querySelectorAll(numberSelector)).find(input => input.name === name) || null;
    }

    function update(type) {
        const number = numberFor(type);
        if (!number) return;
        const originalValue = number.getAttribute("data-document-original-value");
        const originalType = number.getAttribute("data-document-original-type");
        const unchangedLegacy = originalValue !== null && number.value === originalValue && type.value === originalType;
        const numeric = numericTypes.has(type.value) && !unchangedLegacy;

        number.setAttribute("inputmode", numeric ? "numeric" : "text");
        if (numeric) number.setAttribute("pattern", "[0-9]*");
        else number.removeAttribute("pattern");
        number.setAttribute("placeholder", numeric ? "Solo números, sin guiones" : "Puede incluir letras y números");
    }

    function initialize(scope) {
        if (scope.matches && scope.matches(typeSelector)) update(scope);
        if (scope.querySelectorAll) scope.querySelectorAll(typeSelector).forEach(update);
    }

    function start() {
        initialize(document);
        document.addEventListener("change", event => {
            if (event.target.matches && event.target.matches(typeSelector)) update(event.target);
        });
        document.addEventListener("input", event => {
            const number = event.target;
            if (!number.matches || !number.matches(numberSelector) || !number.form) return;
            number.form.querySelectorAll(typeSelector).forEach(type => {
                if (numberFor(type) === number) update(type);
            });
        });
        document.addEventListener("reset", event => {
            window.setTimeout(() => initialize(event.target), 0);
        }, true);
        if (window.MutationObserver && document.documentElement) {
            new window.MutationObserver(records => {
                records.forEach(record => record.addedNodes.forEach(node => {
                    if (node.nodeType === 1) initialize(node);
                }));
            }).observe(document.documentElement, {childList: true, subtree: true});
        }
    }

    if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start, {once: true});
    else start();
})();
