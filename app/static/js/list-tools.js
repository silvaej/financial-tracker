// Client-side filtering and paging for the app's list tables, the page title
// info tooltip (#270) and the phone segmented control (#276). Loaded after base.html's inline script, whose
// openModal/closeModal/isModalOpen/trapModalTab helpers it reuses.
//
// A list is a [data-list] element holding tr[data-row] rows with data-f-*
// values, and optionally a filter button and dialog, a "no match" row, a count
// pill and a pager (see macros.html). Everything is looked up from the DOM on
// each use, never cached: htmx swaps and history restores replace the nodes.
(function () {
  const PAGE_SIZE = 10;
  const PHONE = window.matchMedia("(max-width: 767px)");

  // id -> { filters, page, keys }. Lives outside the DOM so it survives the
  // whole-page re-render every mutating route does.
  let state = new Map();
  // id -> selected value of each segmented control, kept the same way.
  let selected = new Map();
  // id -> the default each control last asked for.
  let defaults = new Map();

  function listState(id) {
    if (!state.has(id)) state.set(id, { filters: {}, page: 1, keys: null });
    return state.get(id);
  }

  const lists = () => document.querySelectorAll("[data-list]");
  const rowsOf = (list) => Array.from(list.querySelectorAll("[data-row]"));
  const fieldsOf = (list) => Array.from(list.querySelectorAll("[data-filter-field]"));

  // A range bound as a number, or null when blank or unreadable. Money bounds
  // are typed with commas.
  function bound(text) {
    const bare = window.bareMoney(text).trim();
    return bare === "" || Number.isNaN(Number(bare)) ? null : Number(bare);
  }

  function isActive(filter) {
    if (filter.type === "text") return filter.value.trim() !== "";
    if (filter.type === "chips") return filter.values.length > 0;
    return bound(filter.min) !== null || bound(filter.max) !== null;
  }

  function matches(row, filters) {
    return Object.entries(filters).every(([key, filter]) => {
      if (!isActive(filter)) return true;
      const actual = row.getAttribute("data-f-" + key) || "";
      if (filter.type === "text") {
        return actual.toLowerCase().includes(filter.value.trim().toLowerCase());
      }
      if (filter.type === "chips") return filter.values.includes(actual);
      // A row with no value (e.g. no due day) can't fall inside a range.
      if (actual === "") return false;
      const number = Number(actual);
      return number >= (bound(filter.min) ?? -Infinity) && number <= (bound(filter.max) ?? Infinity);
    });
  }

  // Drops chip selections whose option is gone after a re-render (say the last
  // expense of a channel was deleted), so no filter stays on with no chip to
  // switch it off.
  function pruneChips(list, filters) {
    fieldsOf(list).forEach((field) => {
      const filter = filters[field.dataset.filterField];
      if (!filter || filter.type !== "chips") return;
      const offered = Array.from(field.querySelectorAll("[data-filter-value]"), (chip) => chip.dataset.filterValue);
      filter.values = filter.values.filter((value) => offered.includes(value));
    });
  }

  function renderPager(list, total, page, pages) {
    const pager = list.querySelector("[data-pager]");
    if (!pager) return;
    const first = (page - 1) * PAGE_SIZE;
    pager.querySelector("[data-pager-range]").textContent = total
      ? `${first + 1}–${Math.min(first + PAGE_SIZE, total)} of ${total}`
      : "0 of 0";
    pager.querySelector('[data-page="prev"]').disabled = page <= 1;
    const next = pager.querySelector('[data-page="next"]');
    next.disabled = page >= pages;

    const holder = next.parentElement;
    const numbered = () => Array.from(holder.querySelectorAll('[data-page]:not([data-page="prev"]):not([data-page="next"])'));
    // Add/remove rather than rebuild, so a focused page button stays focused.
    numbered().slice(pages).forEach((button) => button.remove());
    for (let n = numbered().length + 1; n <= pages; n += 1) {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "pager-btn";
      button.dataset.page = String(n);
      button.setAttribute("aria-label", "Page " + n);
      button.textContent = String(n);
      holder.insertBefore(button, next);
    }
    numbered().forEach((button) => {
      if (Number(button.dataset.page) === page) button.setAttribute("aria-current", "page");
      else button.removeAttribute("aria-current");
    });
  }

  // Grouped rows (tr[data-order]) arrive in group order for the phone's cards;
  // the desktop table keeps them in creation order.
  function arrange(list, rows) {
    if (!rows.length || !rows[0].dataset.order) return rows;
    const by = PHONE.matches ? "order" : "key";
    const sorted = [...rows].sort((a, b) => Number(a.dataset[by]) - Number(b.dataset[by]));
    // Only when out of place: moving a row drops the focus inside it.
    if (sorted.some((row, i) => row !== rows[i])) {
      const end = list.querySelector(".list-nomatch");
      const focused = document.activeElement;
      sorted.forEach((row) => end.before(row));
      if (focused !== document.body && list.contains(focused)) focused.focus({ preventScroll: true });
    }
    return sorted;
  }

  // Puts each group's header above its rows, hides it when none are showing,
  // and marks the last showing row, which closes the card.
  function renderGroups(list, rows, visible) {
    list.querySelectorAll("tr.group-head").forEach((head) => {
      const members = rows.filter((row) => row.dataset.group === head.dataset.group);
      const shown = members.filter((row) => visible.has(row));
      head.classList.toggle("list-row-hidden", !shown.length);
      if (members.length && members[0].previousElementSibling !== head) members[0].before(head);
      members.forEach((row) => row.classList.toggle("group-end", row === shown[shown.length - 1]));
    });
  }

  function render(list) {
    const current = listState(list.dataset.list);
    const rows = arrange(list, rowsOf(list));
    pruneChips(list, current.filters);
    const shown = rows.filter((row) => matches(row, current.filters));

    // A single row that wasn't there last render was just added: turn to its
    // page so it doesn't land somewhere out of sight.
    const keys = rows.map((row) => row.dataset.key);
    if (current.keys) {
      const added = keys.filter((key) => !current.keys.includes(key));
      if (added.length === 1) {
        const at = shown.findIndex((row) => row.dataset.key === added[0]);
        if (at !== -1) current.page = Math.floor(at / PAGE_SIZE) + 1;
      }
    }
    current.keys = keys;

    const pages = Math.max(1, Math.ceil(shown.length / PAGE_SIZE));
    current.page = Math.min(Math.max(1, current.page), pages);
    const start = (current.page - 1) * PAGE_SIZE;
    const visible = new Set(shown.slice(start, start + PAGE_SIZE));
    rows.forEach((row) => row.classList.toggle("list-row-hidden", !visible.has(row)));
    renderGroups(list, rows, visible);

    const activeCount = Object.values(current.filters).filter(isActive).length;
    const badge = list.querySelector("[data-filter-count]");
    if (badge) {
      badge.textContent = activeCount ? String(activeCount) : "";
      badge.classList.toggle("hidden", !activeCount);
    }
    const pill = list.querySelector("[data-list-pill]");
    if (pill) {
      pill.textContent = activeCount
        ? `${shown.length} of ${pill.dataset.total}`
        : `${pill.dataset.total} ${pill.dataset.unit}`;
    }
    const noMatch = list.querySelector(".list-nomatch");
    if (noMatch) noMatch.classList.toggle("hidden", !(rows.length && !shown.length));
    renderPager(list, shown.length, current.page, pages);

    // A search box outlives nothing: a re-render hands it its text back.
    const search = list.querySelector("[data-list-search]");
    if (search && search !== document.activeElement) search.value = current.filters[search.dataset.listSearch]?.value || "";
  }

  // --- Segmented control ----------------------------------------------------

  // Panels get a class rather than [hidden]: only the phone layout hides them.
  function renderSegments(control) {
    const id = control.dataset.segments;
    const buttons = Array.from(control.querySelectorAll("[data-segment]"));
    if (!buttons.length) return;
    const wanted = control.dataset.segmentDefault;
    if (wanted && wanted !== defaults.get(id)) selected.set(id, wanted);
    defaults.set(id, wanted);
    const values = buttons.map((button) => button.dataset.segment);
    const value = values.includes(selected.get(id)) ? selected.get(id) : values[0];
    buttons.forEach((button) => button.setAttribute("aria-pressed", String(button.dataset.segment === value)));
    document.querySelectorAll(`[data-segment-group="${id}"]`).forEach((panel) => {
      panel.classList.toggle("segment-off", panel.dataset.segmentPanel !== value);
    });
  }

  function renderAll() {
    lists().forEach(render);
    document.querySelectorAll("[data-segments]").forEach(renderSegments);
  }

  // The two layouts order and group rows differently, so a resize can leave
  // the row being added or edited on another segment or page. Follow it, or
  // its phone sheet would open out of sight.
  function revealOpenRow() {
    const row = document.querySelector(".led tr.row-editing:not(.hidden)");
    if (!row) return;
    const panel = row.closest("[data-segment-group]");
    if (panel) selected.set(panel.dataset.segmentGroup, panel.dataset.segmentPanel);
    const list = row.closest("[data-list]");
    if (!list || !row.matches("[data-row]")) return;
    render(list);
    const current = listState(list.dataset.list);
    const at = rowsOf(list)
      .filter((other) => matches(other, current.filters))
      .indexOf(row);
    if (at !== -1) current.page = Math.floor(at / PAGE_SIZE) + 1;
  }

  // --- Filter dialog --------------------------------------------------------

  const openDialog = () =>
    Array.from(document.querySelectorAll("[data-filter-dialog]")).find((dialog) => isModalOpen(dialog));

  // What the dialog's controls currently say, not yet applied.
  function readDraft(dialog) {
    const draft = {};
    dialog.querySelectorAll("[data-filter-field]").forEach((field) => {
      const type = field.dataset.filterType;
      const input = (role) => field.querySelector(`[data-filter-input="${role}"]`);
      if (type === "text") draft[field.dataset.filterField] = { type, value: input("text").value };
      else if (type === "range") draft[field.dataset.filterField] = { type, min: input("min").value, max: input("max").value };
      else {
        draft[field.dataset.filterField] = {
          type,
          values: Array.from(field.querySelectorAll('[aria-pressed="true"]'), (chip) => chip.dataset.filterValue),
        };
      }
    });
    return draft;
  }

  function writeDraft(dialog, filters) {
    dialog.querySelectorAll("[data-filter-field]").forEach((field) => {
      const filter = filters[field.dataset.filterField] || {};
      field.querySelectorAll("[data-filter-input]").forEach((input) => {
        const role = input.dataset.filterInput;
        input.value = (role === "text" ? filter.value : filter[role]) || "";
      });
      field.querySelectorAll("[data-filter-value]").forEach((chip) => {
        chip.setAttribute("aria-pressed", String((filter.values || []).includes(chip.dataset.filterValue)));
      });
    });
  }

  function countMatching(dialog) {
    const list = dialog.closest("[data-list]");
    const draft = readDraft(dialog);
    dialog.querySelector("[data-filter-matching]").textContent = rowsOf(list).filter((row) => matches(row, draft)).length;
  }

  function open(trigger) {
    const dialog = document.getElementById(trigger.dataset.filterOpen);
    if (!dialog) return;
    writeDraft(dialog, listState(dialog.closest("[data-list]").dataset.list).filters);
    countMatching(dialog);
    // Safari doesn't focus a clicked button, and openModal restores focus to
    // whatever held it.
    trigger.focus();
    openModal(dialog);
    // Not on a phone, where it would raise the keyboard over the sheet.
    const first = dialog.querySelector("[data-filter-input]");
    if (first && !PHONE.matches) first.focus();
  }

  function apply(dialog) {
    const list = dialog.closest("[data-list]");
    const current = listState(list.dataset.list);
    current.filters = readDraft(dialog);
    current.page = 1;
    render(list);
    closeModal(dialog);
  }

  // --- Phone "+ Add" bar ----------------------------------------------------

  // Opens the list's own add row, or returns to it if it is already open.
  function openAddRow(button) {
    const row = document.getElementById(button.dataset.addRow);
    if (row.classList.contains("hidden")) {
      toggleAddRow(row.id, document.getElementById(button.dataset.addTrigger));
    } else {
      row.scrollIntoView({ behavior: "smooth", block: "nearest" });
    }
  }

  // --- Events (all delegated) -----------------------------------------------

  function closeInfo(except) {
    document.querySelectorAll(".info-open").forEach((wrap) => {
      if (wrap !== except) wrap.classList.remove("info-open");
    });
  }

  document.addEventListener("click", (evt) => {
    const target = evt.target;

    // Tap/click toggle for the page description (iOS doesn't focus a button
    // on tap, so :focus alone would never show it there).
    const info = target.closest("button.info");
    const wrap = info ? info.parentElement : target.closest(".info-wrap");
    closeInfo(wrap);
    if (info) wrap.classList.toggle("info-open");

    const segment = target.closest("[data-segment]");
    if (segment) {
      const control = segment.closest("[data-segments]");
      selected.set(control.dataset.segments, segment.dataset.segment);
      renderSegments(control);
      return;
    }

    const add = target.closest("[data-add-row]");
    if (add) {
      openAddRow(add);
      return;
    }

    const trigger = target.closest("[data-filter-open]");
    if (trigger) {
      open(trigger);
      return;
    }

    const dialog = target.closest("[data-filter-dialog]");
    if (dialog) {
      if (target === dialog || target.closest("[data-filter-close]")) {
        closeModal(dialog);
        return;
      }
      if (target.closest("[data-filter-apply]")) {
        apply(dialog);
        return;
      }
      const chip = target.closest("[data-filter-value]");
      if (chip) chip.setAttribute("aria-pressed", String(chip.getAttribute("aria-pressed") !== "true"));
      if (target.closest("[data-filter-reset]")) writeDraft(dialog, {});
      countMatching(dialog);
      return;
    }

    const list = target.closest("[data-list]");
    if (!list) return;
    const current = listState(list.dataset.list);
    if (target.closest("[data-filter-clear]")) {
      current.filters = {};
      current.page = 1;
      render(list);
      // The button just clicked is now hidden.
      const button = list.querySelector("[data-filter-open]");
      if (button) button.focus();
      return;
    }
    const pageButton = target.closest("[data-page]");
    if (pageButton) {
      const page = pageButton.dataset.page;
      if (page === "prev") current.page -= 1;
      else if (page === "next") current.page += 1;
      else current.page = Number(page);
      render(list);
    }
  });

  document.addEventListener("input", (evt) => {
    const dialog = evt.target.closest("[data-filter-dialog]");
    if (dialog) countMatching(dialog);
    const search = evt.target.closest("[data-list-search]");
    if (search) {
      const list = search.closest("[data-list]");
      const current = listState(list.dataset.list);
      current.filters[search.dataset.listSearch] = { type: "text", value: search.value };
      current.page = 1;
      render(list);
    }
  });

  document.addEventListener("keydown", (evt) => {
    if (evt.key === "Escape" && document.activeElement && document.activeElement.matches("button.info")) {
      document.activeElement.blur();
    }
    if (evt.key === "Escape") closeInfo();

    const dialog = openDialog();
    if (!dialog) return;
    if (evt.key === "Escape") closeModal(dialog);
    else if (evt.key === "Enter" && evt.target.matches("[data-filter-input]")) {
      evt.preventDefault();
      apply(dialog);
    } else trapModalTab(evt, dialog);
  });

  // --- htmx -----------------------------------------------------------------

  // Only nav links swap #page-content, so that's a move to another page:
  // forget filters, page numbers and selected segments.
  function onSwap(evt) {
    const target = evt.detail && evt.detail.target;
    if (evt.type === "htmx:afterSwap" && target && target.id === "page-content") {
      state = new Map();
      selected = new Map();
      defaults = new Map();
    }
    renderAll();
  }
  document.body.addEventListener("htmx:afterSwap", onSwap);
  document.body.addEventListener("htmx:afterSettle", onSwap);

  // Back/Forward replays cached HTML without firing afterSwap/afterSettle. The
  // snapshot may hold hidden rows or an open dialog, so reset both.
  document.body.addEventListener("htmx:historyRestore", () => {
    state = new Map();
    selected = new Map();
    defaults = new Map();
    document.querySelectorAll("[data-filter-dialog]").forEach((dialog) => {
      dialog.classList.add("hidden");
      dialog.classList.remove("flex");
    });
    closeInfo();
    renderAll();
  });

  PHONE.addEventListener("change", () => {
    revealOpenRow();
    renderAll();
  });
  renderAll();
})();
