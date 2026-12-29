// Badges inside name fields and channel or category dropdowns, and the color
// controls (#286). The dropdowns stay native <select>s with the same values;
// only a picture of the picked option's badge is laid over them. Everything is
// delegated or redone after each swap, since htmx replaces whole pages.
(function () {
  // The colors randomize picks from.
  const COLORS = [
    "#7c8a63", "#3a6ea5", "#2f6d4f", "#5a4fa0", "#c2410c", "#0ea5a5",
    "#a83f28", "#007dfe", "#00a35a", "#f7941e", "#b0447a", "#91640d",
  ];

  // Same rule as crud.badge_text_is_white.
  function whiteText(color) {
    if (!/^#[0-9a-f]{6}$/i.test(color)) return true;
    const [r, g, b] = [1, 3, 5].map((i) => {
      const c = parseInt(color.slice(i, i + 2), 16) / 255;
      return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
    });
    return 1.05 / (0.2126 * r + 0.7152 * g + 0.0722 * b + 0.05) >= 4.5;
  }

  function initials(name) {
    const words = name.split(/\s+/).filter(Boolean);
    return words.slice(0, 2).map((word) => Array.from(word)[0]).join("").toUpperCase();
  }

  // Draws, redraws or removes the badge that sits before a field.
  function draw(holder, { text, color, logo }) {
    let badge = holder.querySelector(":scope > .badge");
    holder.classList.toggle("has-badge", Boolean(logo || text));
    if (!logo && !text) {
      if (badge) badge.remove();
      return;
    }
    const tag = logo ? "IMG" : "SPAN";
    if (!badge || badge.tagName !== tag) {
      if (badge) badge.remove();
      badge = document.createElement(tag);
      // The field beside it already says what is picked.
      badge.setAttribute("aria-hidden", "true");
      holder.prepend(badge);
    }
    if (logo) {
      badge.className = "badge badge-md object-cover";
      badge.alt = "";
      if (badge.getAttribute("src") !== logo) badge.src = logo;
    } else {
      badge.className = "badge badge-md " + (whiteText(color) ? "text-white" : "text-black");
      badge.style.background = color;
      badge.textContent = text;
    }
  }

  function syncName(holder) {
    const input = holder.querySelector("input");
    const form = input.form;
    const color = form && form.elements.color;
    const preset = form && form.elements.badge_label;
    const label = holder.dataset.badgeLabel || (preset && preset.value);
    draw(holder, {
      logo: holder.dataset.badgeLogo,
      text: label || initials(input.value),
      color: color ? color.value : "",
    });
  }

  function syncSelect(select) {
    let holder = select.parentElement;
    if (!holder.classList.contains("badge-select")) {
      if (!select.querySelector("option[data-badge]")) return;
      holder = document.createElement("span");
      holder.className = "badge-select";
      select.before(holder);
      holder.append(select);
    }
    const option = select.selectedOptions[0];
    const data = option ? option.dataset : {};
    draw(holder, { logo: data.badgeLogo, text: data.badge, color: data.badgeColor });
  }

  // Presses the swatch matching the picker; a color none of them has is
  // marked on the picker instead. Every swatch stays put, so focus does too.
  function syncColors(field) {
    const current = field.querySelector('input[type="color"]').value.toLowerCase();
    const chips = Array.from(field.querySelectorAll(".color-chip"));
    field.classList.toggle("color-custom", !chips.some((chip) => chip.dataset.color === current));
    chips.forEach((chip) => {
      chip.setAttribute("aria-pressed", String(chip.dataset.color === current));
      chip.firstElementChild.style.background = chip.dataset.color;
    });
  }

  function syncAll(root) {
    const each = (selector, sync) => {
      if (root.matches && root.matches(selector)) sync(root);
      root.querySelectorAll(selector).forEach(sync);
    };
    each(".name-badge", syncName);
    each(".color-field", syncColors);
    each("select", syncSelect);
  }

  // A name or color changes its own form's badge and swatches.
  function syncFor(el) {
    if (el.tagName === "SELECT") syncSelect(el);
    else if (el.form && (el.name === "name" || el.name === "color")) {
      const holder = el.form.elements.name && el.form.elements.name.closest(".name-badge");
      if (holder) syncName(holder);
      const field = el.closest(".color-field");
      if (field) syncColors(field);
    }
  }

  document.addEventListener("input", (evt) => syncFor(evt.target));
  document.addEventListener("change", (evt) => syncFor(evt.target));
  // Fields only take their old values after the reset event.
  document.addEventListener("reset", (evt) => {
    setTimeout(() => {
      // reset() leaves hidden inputs alone, so a picked preset's label would
      // otherwise stay on the emptied form. clearPickedPreset is base.html's.
      const preset = evt.target.elements.badge_label;
      if (preset) {
        preset.value = "";
        clearPickedPreset(preset);
      }
      Array.from(evt.target.elements).forEach(syncFor);
    });
  });

  document.addEventListener("click", (evt) => {
    const button = evt.target.closest(".color-chip, .color-random");
    if (!button) return;
    const input = button.closest(".color-field").querySelector('input[type="color"]');
    const others = COLORS.filter((color) => color !== input.value.toLowerCase());
    input.value = button.dataset.color || others[Math.floor(Math.random() * others.length)];
    // As if picked: redraws here, and counts as an unsaved change.
    input.dispatchEvent(new Event("input", { bubbles: true }));
  });

  document.body.addEventListener("htmx:load", (evt) => syncAll(evt.detail.elt));
  document.body.addEventListener("htmx:historyRestore", () => syncAll(document.body));
  syncAll(document.body);
})();
