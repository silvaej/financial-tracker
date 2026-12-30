// Money fields (#284): commas are added while typing, with the cursor left
// where it was. Text that isn't a plain number is left exactly as entered, for
// the server to reject: it is never cut or regrouped into another amount.
// Delegated, so fields htmx swaps in are covered, and in the capture phase, so
// it runs before anything that reads the value.
(function () {
  // What the server accepts too (app/forms.py).
  const AMOUNT = /^-?((\d+|[1-9]\d{0,2}(,\d{3})+)(\.\d{0,2})?|\.\d{1,2})$/;
  const decimalComma = new Intl.NumberFormat(navigator.language).format(1.5).includes(",");
  const before = new WeakMap();
  const isMoney = (el) => el.matches && el.matches("input[data-money]");
  const noCommas = (text) => text.replace(/,/g, "");

  // Drops commas only where they group thousands, so "12,50" stays not a number.
  window.bareMoney = (text) => (AMOUNT.test(text.trim()) ? noCommas(text) : text);
  window.isMoneyAmount = (text) => AMOUNT.test(text.trim()) && !text.trim().startsWith("-");

  // Pasted text may carry the currency symbol or outer spaces.
  function unwrap(text) {
    const trimmed = text.trim();
    const symbol = window.CURRENCY_SYMBOL;
    return symbol && trimmed.startsWith(symbol) ? trimmed.slice(symbol.length).trim() : trimmed;
  }

  function show(el, text, caret, pasted) {
    const number = pasted ? unwrap(text) : text;
    let out = text;
    let at = caret;
    if (AMOUNT.test(number) && (el.hasAttribute("data-negative") || !number.startsWith("-"))) {
      const [whole, ...decimals] = noCommas(number).split(".");
      // "0500" would become "0,500", which isn't a number.
      const grouped = /^-?0\d/.test(whole) ? whole : whole.replace(/(\d)(?=(\d{3})+$)/g, "$1,");
      out = [grouped, ...decimals].join(".");
      let digits = text.slice(0, caret).replace(/[^\d.-]/g, "").length;
      for (at = 0; digits > 0 && at < out.length; at += 1) {
        if (out[at] !== ",") digits -= 1;
      }
    }
    if (out === el.value) return;
    el.value = out;
    if (document.activeElement === el) el.setSelectionRange(at, at);
  }

  // Splits the new value into what was there before and what was just entered,
  // so only the commas already in the field are ever taken out.
  function onEdit(el, inputType) {
    const value = el.value;
    const old = before.get(el) || { value: "", start: 0, end: 0 };
    const deleting = inputType.startsWith("delete");
    const removed = old.value.length - value.length;
    let head = old.value.slice(0, deleting ? el.selectionStart : old.start);
    let tail = old.value.slice(deleting ? el.selectionStart + removed : old.end);
    let added = "";
    let caret = null;
    if (deleting && removed > 0 && head + tail === value) {
      const gone = old.value.slice(head.length, head.length + removed);
      if (AMOUNT.test(old.value)) {
        head = noCommas(head);
        tail = noCommas(tail);
        // Deleting just a comma would only bring it back, so take the digit
        // next to it as well.
        if (/^,+$/.test(gone)) {
          if (inputType.endsWith("Forward")) tail = tail.slice(1);
          else head = head.slice(0, -1);
        }
      }
    } else if (!deleting && value.length >= head.length + tail.length && value.startsWith(head) && value.endsWith(tail)) {
      added = value.slice(head.length, value.length - tail.length);
      if (AMOUNT.test(old.value)) {
        head = noCommas(head);
        tail = noCommas(tail);
      }
      // Where the comma is the decimal point, a typed one means that.
      const typed = added === "," && !/Paste|Drop/.test(inputType);
      if (decimalComma && typed && AMOUNT.test(head + "." + tail)) added = ".";
    } else {
      // Autofill or the like: judge the value as a whole.
      [head, added, tail, caret] = ["", value, "", el.selectionStart];
    }
    show(el, head + added + tail, caret ?? head.length + added.length, added.length > 1);
    fit(el);
  }

  // Desktop tables keep the sign beside a right-aligned number, so CSS needs
  // to know how wide both are (#364). Measured off to the side, which works
  // for a row that isn't open yet.
  const ruler = document.createElement("span");
  ruler.setAttribute("aria-hidden", "true");
  ruler.style.cssText = "position:absolute;left:-9999px;top:0;visibility:hidden;white-space:pre";

  function fit(el) {
    const box = el.parentElement;
    const symbol = box.querySelector(":scope > .money-symbol");
    if (!symbol || !el.closest(".led")) return;
    const style = getComputedStyle(el);
    for (const name of ["fontFamily", "fontSize", "fontWeight", "fontVariantNumeric", "letterSpacing"]) {
      ruler.style[name] = style[name];
    }
    document.body.append(ruler);
    const width = (text) => {
      ruler.textContent = text;
      return ruler.getBoundingClientRect().width + "px";
    };
    box.style.setProperty("--number-w", width(el.value || el.placeholder));
    box.style.setProperty("--symbol-w", width(symbol.textContent));
    box.classList.add("money-fitted");
    ruler.remove();
  }

  function fitAll(root) {
    if (root.matches && isMoney(root)) fit(root);
    root.querySelectorAll("input[data-money]").forEach(fit);
  }

  function remember(el) {
    before.set(el, { value: el.value, start: el.selectionStart, end: el.selectionEnd });
  }

  document.addEventListener("compositionstart", (evt) => {
    if (isMoney(evt.target)) remember(evt.target);
  }, true);
  document.addEventListener("beforeinput", (evt) => {
    if (!isMoney(evt.target) || evt.isComposing) return;
    // Undo replays edits against text this script has since rewritten, which
    // can leave a different amount, so it is turned off here.
    if (evt.inputType.startsWith("history")) evt.preventDefault();
    else remember(evt.target);
  }, true);
  document.addEventListener("input", (evt) => {
    if (isMoney(evt.target) && !evt.isComposing) onEdit(evt.target, evt.inputType || "");
  }, true);
  document.addEventListener("compositionend", (evt) => {
    if (isMoney(evt.target)) onEdit(evt.target, "insertCompositionText");
  }, true);
  document.addEventListener("focusin", (evt) => {
    if (isMoney(evt.target)) fit(evt.target);
  });
  // Fields only take their old values after the reset event.
  document.addEventListener("reset", (evt) => setTimeout(() => fitAll(evt.target)), true);
  document.addEventListener("htmx:load", (evt) => fitAll(evt.detail.elt));
  document.addEventListener("htmx:historyRestore", () => fitAll(document));
  // The type is smaller on desktop, and the web font arrives late.
  window.matchMedia("(min-width: 768px)").addEventListener("change", () => fitAll(document));
  document.fonts.ready.then(() => fitAll(document));
  fitAll(document);
})();
