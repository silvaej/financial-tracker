// Phone add and edit sheets (#276). input.css shows the open table row as a
// bottom sheet; this adds what CSS can't: closing from the backdrop or Escape,
// focus, and keeping the sheet above the on-screen keyboard. Loaded after
// base.html's inline script, whose ROW_SHEET, phoneLayout, closeOpenRows,
// focusableIn and trapModalTab it uses.
(function () {
  const ATTRIBUTES = ["role", "aria-modal", "aria-label", "tabindex"];
  let current = null;
  let openedBy = null;
  // Where focus goes if saving or removing took the opener with it.
  let fallback = null;

  // A selector rather than the element: saving replaces the whole page.
  function openerOf(row) {
    return row.dataset.addTrigger ? `[data-add-row="${row.id}"]` : `[onclick="toggleEditMode('${row.dataset.editing}')"]`;
  }

  function sync() {
    const row = phoneLayout.matches ? document.querySelector(ROW_SHEET) : null;
    if (row === current) return;
    const closed = current;
    current = row;
    if (closed) ATTRIBUTES.forEach((name) => closed.removeAttribute(name));
    if (row) {
      openedBy = openerOf(row);
      fallback = row.dataset.returnFocus;
      row.setAttribute("role", "dialog");
      row.setAttribute("aria-modal", "true");
      row.setAttribute("aria-label", row.dataset.sheetTitle);
      row.tabIndex = -1;
      // A field being typed in keeps focus; the just-hidden Edit button doesn't.
      const focused = document.activeElement;
      if (!(row.contains(focused) && focused.checkVisibility())) row.focus({ preventScroll: true });
      row.scrollTop = 0;
    } else if (phoneLayout.matches) {
      const focused = document.activeElement;
      const lost = !focused || focused === document.body || closed.contains(focused);
      const opener = document.querySelector(openedBy) || (fallback && document.querySelector(fallback));
      if (lost && opener) opener.focus({ preventScroll: true });
    }
  }

  // Rows open and close by class, and htmx replaces them; watching the DOM
  // covers every route in and out.
  new MutationObserver(sync).observe(document.body, {
    subtree: true,
    childList: true,
    attributes: true,
    attributeFilter: ["class"],
  });
  phoneLayout.addEventListener("change", sync);

  // The sheet's payout buttons stand in for the cell's <select> (#334).
  function syncPayoutButtons() {
    document.querySelectorAll(".payout-buttons").forEach((group) => {
      const select = group.parentElement.querySelector("select");
      group.querySelectorAll("[data-pick]").forEach((button) => {
        button.setAttribute("aria-pressed", String(button.dataset.pick === select.value));
      });
    });
  }
  document.addEventListener("click", (evt) => {
    const button = evt.target.closest(".payout-buttons [data-pick]");
    if (!button) return;
    const select = button.closest("td").querySelector("select");
    select.value = button.dataset.pick;
    select.dispatchEvent(new Event("input", { bubbles: true }));
    select.dispatchEvent(new Event("change", { bubbles: true }));
    syncPayoutButtons();
  });
  // The select only takes its old value after the reset event.
  document.addEventListener("reset", () => setTimeout(syncPayoutButtons), true);

  // Closing discards an edit like Cancel does; a new row keeps what was typed.
  document.addEventListener("click", (evt) => {
    if (evt.target.closest("[data-sheet-backdrop]")) closeOpenRows();
  });

  // Setup on phones reorders its fields in CSS, so Tab has to follow what's on
  // screen: the header, then the fields top to bottom, then the pinned footer.
  document.addEventListener("keydown", (evt) => {
    if (evt.key !== "Tab" || !phoneLayout.matches || evt.defaultPrevented) return;
    const page = document.querySelector(".expenses-lists:has(> .onboard-banner)");
    if (!page) return;
    const place = (el) => {
      const rect = el.getBoundingClientRect();
      const part = el.closest(".led-actions, .onboard-skip") ? 2 : el.closest(".onboard-banner") ? 0 : 1;
      // The footer is the submit button above Skip.
      const top = part === 2 ? Number(el.matches(".onboard-skip")) : rect.top + rect.height / 2;
      return { el, part, top, left: rect.left };
    };
    const order = focusableIn(page)
      .concat(Array.from(page.querySelectorAll(".led-actions button, .onboard-skip")).filter((el) => !el.disabled && el.checkVisibility()))
      .filter((el, i, all) => all.indexOf(el) === i && el.checkVisibility() && el.type !== "hidden")
      .map(place)
      .sort((a, b) => a.part - b.part || (Math.abs(a.top - b.top) > 8 ? a.top - b.top : a.left - b.left))
      .map((item) => item.el);
    if (!order.length) return;
    const at = order.indexOf(document.activeElement);
    const next = at === -1 ? (evt.shiftKey ? order.length - 1 : 0) : (at + (evt.shiftKey ? -1 : 1) + order.length) % order.length;
    evt.preventDefault();
    order[next].focus();
  });

  // trapModalTab only wraps from the first or last control. The sheet itself
  // holds focus when it opens, so Tab from there needs sending in too.
  function keepTabInside(evt) {
    if (evt.key !== "Tab") return;
    const focused = document.activeElement;
    if (focused !== current && current.contains(focused)) {
      trapModalTab(evt, current);
      return;
    }
    const focusable = focusableIn(current);
    if (!focusable.length) return;
    evt.preventDefault();
    focusable[evt.shiftKey ? focusable.length - 1 : 0].focus();
  }

  // Capture, to see what is open before the dialogs' own handlers close it.
  document.addEventListener(
    "keydown",
    (evt) => {
      if (!current) return;
      if (document.querySelector(".modal-overlay:not(.hidden), #qr-viewer-modal:not(.hidden)")) return;
      if (evt.key === "Escape") {
        if (!current.querySelector(".preset-popover:not(.hidden)")) closeOpenRows();
      } else {
        keepTabInside(evt);
      }
    },
    true,
  );

  // A history snapshot can hold an open sheet, with its typed values gone.
  document.body.addEventListener("htmx:historyRestore", () => {
    document.querySelectorAll("tr[aria-modal]").forEach((row) => ATTRIBUTES.forEach((name) => row.removeAttribute(name)));
    current = null;
    if (phoneLayout.matches && document.querySelector(ROW_SHEET)) closeOpenRows();
  });

  // iOS draws the keyboard over the page instead of resizing it.
  const viewport = window.visualViewport;
  function fitKeyboard() {
    const zoomed = viewport.scale > 1.01;
    const covered = zoomed ? 0 : Math.max(0, window.innerHeight - viewport.height - viewport.offsetTop);
    const root = document.documentElement.style;
    root.setProperty("--keyboard", covered + "px");
    root.setProperty("--visible-height", (zoomed ? window.innerHeight : viewport.height) + "px");
  }
  if (viewport) {
    viewport.addEventListener("resize", fitKeyboard);
    viewport.addEventListener("scroll", fitKeyboard);
    fitKeyboard();
  }
})();
