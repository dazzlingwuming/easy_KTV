// Loaded before either build. Syntax support and DOM support vary independently.
(function () {
  "use strict";

  function install(target, name, fn) {
    if (!target[name]) Object.defineProperty(target, name, { configurable: true, writable: true, value: fn });
  }

  install(String.prototype, "replaceAll", function (search, replacement) {
    if (search instanceof RegExp) {
      if (!search.global) throw new TypeError("replaceAll requires a global RegExp");
      return this.replace(search, replacement);
    }
    return this.replace(new RegExp(String(search).replace(/[.*+?^$()|[\]{}\\]/g, "\\$&"), "g"), replacement);
  });

  install(Array.prototype, "flat", function (depth) {
    var result = [];
    function append(items, level) {
      items.forEach(function (item) {
        if (Array.isArray(item) && level > 0) append(item, level - 1);
        else result.push(item);
      });
    }
    append(this, depth === undefined ? 1 : Math.floor(depth));
    return result;
  });

  install(Object, "fromEntries", function (entries) {
    var object = {};
    Array.from(entries).forEach(function (pair) {
      Object.defineProperty(object, pair[0], {
        value: pair[1], writable: true, enumerable: true, configurable: true
      });
    });
    return object;
  });

  install(Promise, "allSettled", function (items) {
    return Promise.all(Array.from(items, function (item) {
      return Promise.resolve(item).then(function (value) {
        return { status: "fulfilled", value: value };
      }, function (reason) {
        return { status: "rejected", reason: reason };
      });
    }));
  });

  install(Element.prototype, "toggleAttribute", function (name, force) {
    var present = arguments.length < 2 ? !this.hasAttribute(name) : Boolean(force);
    if (!present) this.removeAttribute(name);
    else if (!this.hasAttribute(name)) this.setAttribute(name, "");
    return present;
  });

  install(Element.prototype, "scrollTo", function (x, y) {
    var options = typeof x === "object" ? x : { left: x, top: y };
    if (options.left !== undefined) this.scrollLeft = options.left;
    if (options.top !== undefined) this.scrollTop = options.top;
  });

  // The app applies inert to the two fixed control groups on auto-hide.
  var focusable = "button, input, select, textarea, summary, a[href], [tabindex]";
  if (!("inert" in HTMLElement.prototype)) {
    var previous = new WeakMap();
    Object.defineProperty(HTMLElement.prototype, "inert", {
      get: function () { return this.hasAttribute("inert"); },
      set: function (hidden) {
        if (this.inert === Boolean(hidden)) return;
        this.toggleAttribute("inert", hidden);
        Array.from(this.querySelectorAll(focusable)).forEach(function (element) {
          if (hidden) {
            previous.set(element, element.getAttribute("tabindex"));
            element.tabIndex = -1;
            if (element === document.activeElement) element.blur();
          } else if (previous.has(element)) {
            var old = previous.get(element);
            if (old === null) element.removeAttribute("tabindex");
            else element.setAttribute("tabindex", old);
            previous.delete(element);
          }
        });
      }
    });
  }

  if (!document.createElement("dialog").showModal) {
    var backdrop = document.getElementById("dialogBackdrop");
    var stack = [];
    Array.from(document.querySelectorAll("dialog")).forEach(function (dialog) {
      dialog.setAttribute("role", "dialog");
      dialog.setAttribute("aria-modal", "true");
      dialog.showModal = function () {
        if (dialog.hasAttribute("open")) return;
        stack.push({ dialog: dialog, previous: document.activeElement });
        backdrop.hidden = false;
        dialog.classList.add("fallback-dialog");
        dialog.setAttribute("open", "");
        dialog.querySelector(focusable).focus();
      };
      dialog.close = function () {
        if (!dialog.hasAttribute("open")) return;
        var item = stack.pop();
        dialog.removeAttribute("open");
        backdrop.hidden = !stack.length;
        if (item.previous) item.previous.focus();
        dialog.dispatchEvent(new Event("close"));
      };
    });
    backdrop.addEventListener("click", function () {
      if (stack.length) stack[stack.length - 1].dialog.close();
    });
    document.addEventListener("keydown", function (event) {
      if (!stack.length) return;
      var modal = stack[stack.length - 1].dialog;
      if (event.key === "Escape") {
        event.preventDefault();
        event.stopImmediatePropagation();
        modal.close();
      } else if (event.key === "Tab") {
        var controls = Array.from(modal.querySelectorAll(focusable)).filter(function (element) {
          return !element.disabled && element.tabIndex >= 0 && element.getClientRects().length;
        });
        var first = controls[0], last = controls[controls.length - 1];
        if (first && document.activeElement === (event.shiftKey ? first : last)) {
          event.preventDefault();
          (event.shiftKey ? last : first).focus();
        }
      }
    }, true);
  }

}());
