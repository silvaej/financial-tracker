// The Andy page (#352). The check form is one element: a card beside the
// conversation from 768px up, a bottom sheet below that. Everything is
// delegated, since htmx swaps the page in and out.
(function () {
  const phone = window.matchMedia("(max-width: 767px)");
  let openedBy = null;

  const page = () => document.getElementById("andy-page");
  const checkForm = () => document.getElementById("andy-check-form");
  const openDialog = () => document.querySelector(".andy-dialog.is-open .andy-dialog-box, .andy.is-checking .andy-check");

  // The request held back until the user agrees to chat.
  let heldMessage = null;

  function lastTurns() {
    const said = [...document.querySelectorAll("#andy-thread [data-andy-said]")];
    return said.slice(-6).map((turn) => ({ role: turn.dataset.andySaid, text: turn.textContent.trim() }));
  }

  document.addEventListener("htmx:configRequest", (evt) => {
    if (evt.detail.elt.id === "andy-chat-form") evt.detail.parameters.history = JSON.stringify(lastTurns());
  });

  document.addEventListener("htmx:confirm", (evt) => {
    const form = evt.detail.elt;
    if (form.id !== "andy-chat-form" || form.dataset.consented === "true") return;
    evt.preventDefault();
    heldMessage = evt.detail.issueRequest;
    open("consent", form.querySelector('button[type="submit"]'));
  });

  document.addEventListener("htmx:afterRequest", (evt) => {
    const elt = evt.detail.elt;
    if (!evt.detail.successful) return;
    if (elt.id === "andy-consent-form") {
      const chat = document.getElementById("andy-chat-form");
      chat.dataset.consented = "true";
      close();
      if (heldMessage) heldMessage(true);
      heldMessage = null;
    } else if (elt.id === "andy-chat-form") {
      elt.reset();
    }
  });

  // Saving a setting re-renders the page. A chat isn't stored anywhere, so the
  // conversation on screen is carried over, with its newest card worked out again.
  let carried = null;
  document.addEventListener("htmx:beforeSwap", (evt) => {
    const thread = document.getElementById("andy-thread");
    const replacing = evt.detail.target && evt.detail.target.id === "andy-page";
    carried = replacing && thread && thread.querySelector("[data-andy-said]") ? [...thread.childNodes] : null;
  });
  document.addEventListener("htmx:afterSwap", () => {
    const thread = document.getElementById("andy-thread");
    if (!carried || !thread) return;
    const cards = ".andy-answer, .andy-month";
    const old = carried.flatMap((node) => (node.matches && node.matches(cards) ? [node] : [])).pop();
    const fresh = thread.querySelector(cards);
    if (old && fresh) carried[carried.indexOf(old)] = fresh;
    thread.replaceChildren(...carried);
    carried = null;
  });

  function syncSubmit() {
    const form = checkForm();
    if (!form) return;
    const button = form.querySelector('button[type="submit"]');
    const price = form.elements.price.value.trim();
    const ready = form.elements.name.value.trim() && window.isMoneyAmount(price) && Number(window.bareMoney(price)) > 0;
    button.disabled = button.hasAttribute("data-andy-blocked") || !ready || !form.elements.channel_id.value;
  }

  function close() {
    const andy = page();
    if (!andy) return;
    andy.classList.remove("is-checking");
    andy.querySelectorAll(".andy-dialog.is-open").forEach((dialog) => dialog.classList.remove("is-open"));
    const check = andy.querySelector(".andy-check");
    check.removeAttribute("role");
    check.removeAttribute("aria-modal");
    if (openedBy && openedBy.isConnected) openedBy.focus({ preventScroll: true });
    openedBy = null;
  }

  function open(what, button) {
    close();
    openedBy = button;
    if (what !== "check") {
      const dialog = page().querySelector(`[data-andy-dialog="${what}"]`);
      // A cancelled choice is forgotten.
      const dialogForm = dialog.querySelector("form");
      if (dialogForm) dialogForm.reset();
      dialog.classList.add("is-open");
      const first =
        dialog.querySelector("input:checked") || dialog.querySelector("input:not([type=hidden]), button, a");
      if (first) first.focus();
      return;
    }
    const form = checkForm();
    form.reset();
    // badges.js redraws the picked account's badge from this.
    form.elements.channel_id.dispatchEvent(new Event("change", { bubbles: true }));
    syncSubmit();
    if (phone.matches) {
      page().classList.add("is-checking");
      const check = page().querySelector(".andy-check");
      check.setAttribute("role", "dialog");
      check.setAttribute("aria-modal", "true");
    }
    form.elements.name.focus();
  }

  document.addEventListener("click", (evt) => {
    const button = evt.target.closest("[data-andy-open]");
    if (button) open(button.dataset.andyOpen, button);
    else if (evt.target.closest("[data-andy-close]")) close();
  });

  document.addEventListener("input", (evt) => {
    if (evt.target.form && evt.target.form.id === "andy-check-form") syncSubmit();
  });

  document.addEventListener("keydown", (evt) => {
    const dialog = openDialog();
    if (!dialog) return;
    if (evt.key === "Escape") close();
    // trapModalTab is base.html's.
    else if (evt.key === "Tab") trapModalTab(evt, dialog);
  });

  document.body.addEventListener("htmx:afterSettle", (evt) => {
    const form = checkForm();
    if (!form) return;
    if (evt.detail.target && evt.detail.target.id === "andy-thread") {
      const thread = evt.detail.target;
      thread.querySelectorAll(".andy-start").forEach((start) => start.remove());
      // Only the newest answer goes along when a setting is saved.
      const answers = thread.querySelectorAll(".andy-answer, .andy-month");
      answers.forEach((answer, i) => {
        if (i < answers.length - 1) answer.querySelectorAll(".andy-state").forEach((input) => input.remove());
      });
      close();
      form.reset();
      form.elements.channel_id.dispatchEvent(new Event("change", { bubbles: true }));
      const asked = thread.querySelectorAll("[data-andy-turn]");
      if (asked.length) asked[asked.length - 1].scrollIntoView({ block: "start", behavior: "smooth" });
      // "Can I afford…" typed into the chat opens the purchase form.
      const wants = thread.querySelector("[data-andy-wants-check]");
      if (wants) {
        wants.removeAttribute("data-andy-wants-check");
        open("check", null);
      }
    }
    syncSubmit();
  });

  phone.addEventListener("change", close);
})();
