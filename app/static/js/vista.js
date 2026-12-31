// Vantage Vista: the space switcher, the New Vista dialog, copying an invite
// link and the split forms. Everything is delegated, since htmx replaces the
// pages these live in. Loaded after base.html's inline script, whose
// openModal/closeModal/isModalOpen/trapModalTab helpers it reuses.
(function () {
  const byId = (id) => document.getElementById(id);
  const amount = (input) => Number(window.bareMoney(input.value)) || 0;
  const money = (value) =>
    window.CURRENCY_SYMBOL + value.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });

  function closeSpaces() {
    const menu = byId("space-menu");
    if (menu && isModalOpen(menu)) closeModal(menu);
  }

  function closeNewVista() {
    const modal = byId("new-vista-modal");
    if (!modal || !isModalOpen(modal)) return;
    // Once created, the switcher on this page is out of date.
    if (modal.querySelector(".vista-ready")) location.reload();
    else closeModal(modal);
  }

  // What the owner's default-split form adds up to, and whether it can be sent.
  function syncSplit(form) {
    const kind = form.elements.kind.value;
    form.querySelectorAll("[data-kind]").forEach((button) => {
      button.setAttribute("aria-pressed", String(button.dataset.kind === kind));
    });
    form.querySelectorAll("[data-panel]").forEach((panel) => {
      panel.classList.toggle("hidden", !panel.dataset.panel.split(" ").includes(kind));
    });
    const inputs = (prefix) => Array.from(form.querySelectorAll(`input[name^="${prefix}_"]`));
    let ready = kind !== form.dataset.current;
    if (kind === "percent" || kind === "fixed") {
      const values = inputs(kind).map(amount);
      const total = values.reduce((sum, value) => sum + value, 0);
      const out = form.querySelector(`[data-total="${kind}"]`);
      const monthly = Number(form.dataset.monthly);
      let ok;
      if (kind === "percent") {
        ok = Math.round(total * 100) === 10000;
        const each = values.map((value) => money((monthly * value) / 100));
        const last = each.pop();
        out.textContent = ok
          ? `Total 100% · ${each.length ? each.join(", ") + " and " : ""}${last}`
          : `Total ${Math.round(total * 100) / 100}%. It has to be 100%.`;
      } else {
        ok = total >= monthly && total > 0;
        out.textContent = ok ? `Covers ${money(monthly)} a month` : `${money(monthly - total)} short of ${money(monthly)} a month`;
      }
      out.classList.toggle("text-rust", !ok);
      // Sending the same kind again with other numbers is a change too.
      ready = ok && (ready || inputs(kind).some((input) => input.value !== input.defaultValue));
    }
    const send = form.querySelector(".vista-send");
    if (send) send.classList.toggle("hidden", !ready);
  }

  function copy(button) {
    const done = () => {
      button.textContent = "Copied";
      setTimeout(() => (button.textContent = "Copy"), 1500);
    };
    const select = () => button.parentElement.querySelector("input").select();
    if (navigator.clipboard) navigator.clipboard.writeText(button.dataset.copyText).then(done, select);
    else {
      select();
      if (document.execCommand("copy")) done();
    }
  }

  document.addEventListener("click", (evt) => {
    const target = evt.target;
    if (target.closest(".js-space-trigger")) {
      openModal(byId("space-menu"));
      return;
    }
    if (target.id === "space-menu") closeSpaces();
    if (target.closest(".js-new-vista")) {
      closeSpaces();
      openModal(byId("new-vista-modal"));
      byId("new-vista-name")?.focus();
      return;
    }
    if (target.id === "new-vista-modal" || target.closest(".js-close-new-vista")) closeNewVista();

    const split = target.closest("[data-split]");
    if (split) {
      const form = split.closest("form");
      form.elements.split.value = split.dataset.split;
      form.querySelectorAll("[data-split]").forEach((button) => button.setAttribute("aria-pressed", String(button === split)));
      form.querySelector(".vista-hint").textContent = split.dataset.hint;
    }

    const kind = target.closest("[data-kind]");
    if (kind) {
      const form = kind.closest("form");
      form.elements.kind.value = kind.dataset.kind;
      syncSplit(form);
    }

    const copyButton = target.closest(".js-copy-invite");
    if (copyButton) copy(copyButton);

    document.querySelectorAll(".vista-menu[open]").forEach((menu) => {
      if (!menu.contains(target) || target.closest(".vista-menu-list")) menu.open = false;
    });
  });

  document.addEventListener("input", (evt) => {
    if (evt.target.id === "new-vista-name") {
      evt.target.form.querySelector('[type="submit"]').disabled = !evt.target.value.trim();
    }
    const form = evt.target.closest(".vista-split-form");
    if (form) syncSplit(form);
  });

  document.addEventListener("keydown", (evt) => {
    const open = [byId("space-menu"), byId("new-vista-modal")].find((el) => el && isModalOpen(el));
    if (!open) return;
    if (evt.key === "Escape") {
      closeSpaces();
      closeNewVista();
    } else trapModalTab(evt, open);
  });

  const syncAll = () => document.querySelectorAll(".vista-split-form").forEach(syncSplit);
  document.body.addEventListener("htmx:afterSettle", syncAll);
  syncAll();
})();
