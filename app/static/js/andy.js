// The Andy page (#352). The check form is one element: a card beside the
// conversation from 768px up, a bottom sheet below that. Everything is
// delegated, since htmx swaps the page in and out.
(function () {
  const phone = window.matchMedia("(max-width: 767px)");
  let openedBy = null;

  const page = () => document.getElementById("andy-page");
  const checkForm = () => document.getElementById("andy-check-form");
  // A dialog sits above the phone's check sheet, so it comes first.
  const openDialog = () =>
    document.querySelector(".andy-dialog.is-open .andy-dialog-box") ||
    document.querySelector(".andy.is-checking .andy-check");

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

  // --- A photo or product link on a purchase ---
  // Neither is stored. The link stays in the browser; the photo is shrunk here,
  // sent once to be read into Item and Price, and drawn from memory.

  // What is on the check form now: {photo: canvas} or {link: URL}.
  let attached = null;
  let reading = null;
  // A photo chosen before agreeing, waiting on the consent dialog.
  let heldPhoto = null;

  const attachPart = (name) => checkForm().querySelector(`.andy-${name}`);
  const consented = () => document.getElementById("andy-chat-form")?.dataset.consented === "true";

  function showAttach(part) {
    for (const name of ["attach-add", "chooser", "chip"]) attachPart(name).hidden = name !== part;
  }

  function showChip(kind, name, sub) {
    attachPart("chip").dataset.kind = kind;
    attachPart("chip-name").textContent = name;
    attachPart("chip-sub").textContent = sub;
    showAttach("chip");
  }

  function showNote(text) {
    const note = document.createElement("div");
    note.className = "andy-attach-note";
    note.setAttribute("role", "status");
    note.textContent = text;
    attachPart("attach-result").replaceChildren(note);
  }

  function clearAttachment() {
    if (reading) reading.abort();
    reading = null;
    attached = null;
    heldPhoto = null;
    if (!checkForm()) return;
    attachPart("attach-result").replaceChildren();
    attachPart("link-input").value = "";
    const picker = checkForm().querySelector(".andy-photo-input");
    if (picker) picker.value = "";
    showAttach("attach-add");
  }

  function addLink() {
    const typed = attachPart("link-input").value.trim();
    let url = null;
    try {
      url = new URL(/^[a-z][a-z0-9+.-]*:/i.test(typed) ? typed : `https://${typed}`);
    } catch {
      url = null;
    }
    if (!url || !["http:", "https:"].includes(url.protocol) || !url.hostname.includes(".")) {
      showNote("That doesn’t look like a link. Paste the whole address.");
      return;
    }
    attached = { link: url };
    showChip("link", url.hostname, "Kept with this check");
    showNote("Andy doesn’t open links. Type the item and price.");
  }

  async function shrink(file) {
    const bitmap = await createImageBitmap(file);
    const scale = Math.min(1, 1600 / Math.max(bitmap.width, bitmap.height));
    const canvas = document.createElement("canvas");
    canvas.width = Math.max(1, Math.round(bitmap.width * scale));
    canvas.height = Math.max(1, Math.round(bitmap.height * scale));
    const pen = canvas.getContext("2d");
    // JPEG has no transparency; without this it turns black.
    pen.fillStyle = "#fff";
    pen.fillRect(0, 0, canvas.width, canvas.height);
    pen.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
    bitmap.close();
    return canvas;
  }

  function fill(field, value) {
    const input = checkForm().elements[field];
    // What the user typed themselves is left alone.
    if (!value || (input.value.trim() && !input.dataset.andyFilled)) return;
    input.value = value;
    input.dispatchEvent(new Event("input", { bubbles: true }));
    input.dataset.andyFilled = "true";
  }

  async function readPhoto(file) {
    clearAttachment();
    const request = new AbortController();
    reading = request;
    showChip("photo", file.name, "Reading the photo…");
    try {
      const canvas = await shrink(file);
      const blob = await new Promise((done) => canvas.toBlob(done, "image/jpeg", 0.85));
      if (request.signal.aborted) return;
      attached = { photo: canvas };
      const body = new FormData();
      body.append("photo", blob, "photo.jpg");
      const response = await fetch("/andy/photo", {
        method: "POST",
        body,
        signal: request.signal,
        headers: {
          "HX-Request": "true",
          "X-CSRF-Token": document.querySelector('meta[name="csrf-token"]').content,
        },
      });
      const signIn = response.headers.get("HX-Redirect");
      if (signIn) {
        window.location = signIn;
        return;
      }
      if (!response.ok) throw new Error("not read");
      const html = await response.text();
      if (request.signal.aborted) return;
      attachPart("attach-result").innerHTML = html;
      const result = attachPart("attach-result").firstElementChild;
      attachPart("chip-sub").textContent = result.dataset.sub;
      fill("name", result.dataset.item);
      fill("price", result.dataset.price);
    } catch {
      if (request.signal.aborted) return;
      attachPart("chip-sub").textContent = "Nothing filled";
      showNote("I couldn’t read an item and price from that photo. Type them in.");
    }
  }

  function choosePhoto(file) {
    if (consented()) {
      readPhoto(file);
      return;
    }
    heldPhoto = file;
    // Over the check form, not in place of it.
    const dialog = page().querySelector('[data-andy-dialog="consent"]');
    dialog.classList.add("is-open");
    dialog.querySelector('button[type="submit"]').focus();
  }

  // The photo or link, as shown with the question it was sent with.
  function bubblePart() {
    if (!attached) return null;
    if (attached.link) {
      const anchor = document.createElement("a");
      anchor.className = "andy-link andy-attached";
      anchor.href = attached.link.href;
      anchor.target = "_blank";
      anchor.rel = "noopener noreferrer";
      anchor.setAttribute("hx-boost", "false");
      anchor.textContent = attached.link.hostname;
      return anchor;
    }
    const canvas = attached.photo;
    canvas.className = "andy-attached andy-thumb";
    canvas.setAttribute("role", "img");
    canvas.setAttribute("aria-label", "Your photo");
    return canvas;
  }

  document.addEventListener("click", (evt) => {
    const button = evt.target.closest("[data-andy-attach]");
    if (!button) return;
    const act = button.dataset.andyAttach;
    if (act === "open") {
      showAttach("chooser");
      attachPart("chooser").querySelector("button, input:not([hidden])").focus();
    } else if (act === "pick") {
      attachPart("photo-input").click();
    } else if (act === "link") {
      addLink();
    } else {
      clearAttachment();
      attachPart("attach-add").focus();
    }
  });

  document.addEventListener("change", (evt) => {
    if (!evt.target.matches(".andy-photo-input")) return;
    const file = evt.target.files[0];
    if (file) choosePhoto(file);
  });

  document.addEventListener("keydown", (evt) => {
    // Enter in the link field adds the link; it must not send the form.
    if (evt.key === "Enter" && evt.target.matches(".andy-link-input")) {
      evt.preventDefault();
      addLink();
    }
  });

  document.addEventListener("htmx:afterRequest", (evt) => {
    const elt = evt.detail.elt;
    if (!evt.detail.successful) return;
    if (elt.id === "andy-consent-form") {
      document.getElementById("andy-chat-form").dataset.consented = "true";
      if (heldPhoto) {
        // The check form stays open behind the dialog.
        elt.closest(".andy-dialog").classList.remove("is-open");
        readPhoto(heldPhoto);
        return;
      }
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
  let kept = null;
  document.addEventListener("htmx:beforeSwap", (evt) => {
    const thread = document.getElementById("andy-thread");
    const replacing = evt.detail.target && evt.detail.target.id === "andy-page";
    carried = replacing && thread && thread.querySelector("[data-andy-said]") ? [...thread.childNodes] : null;
    const asked = replacing && thread ? thread.querySelectorAll(".andy-ask") : [];
    kept = asked.length ? asked[asked.length - 1].querySelector(".andy-attached") : null;
  });
  document.addEventListener("htmx:afterSwap", () => {
    const thread = document.getElementById("andy-thread");
    // With a chat on screen the question is carried over whole, photo included.
    if (!carried && kept && thread) thread.querySelector(".andy-ask > .min-w-0")?.prepend(kept);
    kept = null;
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
    // Declining to send a photo leaves the check form as it was.
    if (heldPhoto) {
      andy.querySelector('[data-andy-dialog="consent"]').classList.remove("is-open");
      clearAttachment();
      attachPart("attach-add").focus();
      return;
    }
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
    clearAttachment();
    form.querySelectorAll("[data-andy-filled]").forEach((input) => delete input.dataset.andyFilled);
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
    if (!evt.target.form || evt.target.form.id !== "andy-check-form") return;
    // Typing over a value read from a photo makes it the user's own.
    if (evt.isTrusted) delete evt.target.dataset.andyFilled;
    syncSubmit();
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
      const asked = thread.querySelectorAll("[data-andy-turn]");
      // The attachment goes with the question it was just sent with.
      if (evt.detail.requestConfig?.elt === form) {
        const part = bubblePart();
        const bubbles = thread.querySelectorAll(".andy-ask > .min-w-0");
        if (part && bubbles.length) bubbles[bubbles.length - 1].prepend(part);
        clearAttachment();
        form.querySelectorAll("[data-andy-filled]").forEach((input) => delete input.dataset.andyFilled);
      }
      close();
      form.reset();
      form.elements.channel_id.dispatchEvent(new Event("change", { bubbles: true }));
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
