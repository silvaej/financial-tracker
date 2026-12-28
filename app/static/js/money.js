// Money fields (#284): commas are added while typing, with the cursor left
// where it was. Delegated, so fields htmx swaps in are covered, and in the
// capture phase, so it runs before anything that reads the value.
(function () {
  const before = new WeakMap();
  const isMoney = (el) => el.matches && el.matches("input[data-money]");
  const bare = (text) => text.replace(/,/g, "");

  // Keeps digits, one decimal point with two places, and a leading minus where
  // the field allows it. `caret` moves with the characters that are kept.
  function format(el, value, caret) {
    let kept = "";
    let keptBeforeCaret = 0;
    for (let i = 0; i < value.length; i += 1) {
      const char = value[i];
      const dot = kept.indexOf(".");
      const wanted =
        (char >= "0" && char <= "9" && (dot === -1 || kept.length - dot <= 2)) ||
        (char === "." && dot === -1) ||
        (char === "-" && kept === "" && el.hasAttribute("data-negative"));
      if (!wanted) continue;
      kept += char;
      if (i < caret) keptBeforeCaret += 1;
    }
    const [whole, ...decimals] = kept.split(".");
    const text = [whole.replace(/(\d)(?=(\d{3})+$)/g, "$1,"), ...decimals].join(".");
    if (text === el.value) return;
    el.value = text;
    let at = 0;
    for (let seen = 0; seen < keptBeforeCaret; at += 1) {
      if (text[at] !== ",") seen += 1;
    }
    if (document.activeElement === el) el.setSelectionRange(at, at);
  }

  function onInput(evt) {
    const el = evt.target;
    if (!isMoney(el) || evt.isComposing) return;
    let value = el.value;
    let caret = el.selectionStart;
    const old = before.get(el);
    // Deleting just a comma would only bring it back, so take the digit next
    // to it as well.
    if (evt.inputType && evt.inputType.startsWith("delete") && old !== undefined && value !== old && bare(value) === bare(old)) {
      if (evt.inputType.endsWith("Forward")) {
        value = value.slice(0, caret) + value.slice(caret + 1);
      } else if (caret > 0) {
        value = value.slice(0, caret - 1) + value.slice(caret);
        caret -= 1;
      }
    }
    format(el, value, caret);
  }

  document.addEventListener("beforeinput", (evt) => {
    if (isMoney(evt.target)) before.set(evt.target, evt.target.value);
  }, true);
  document.addEventListener("input", onInput, true);
  document.addEventListener("compositionend", onInput, true);
})();
