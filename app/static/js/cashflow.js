// Cash Flow: copy an amount, open a finished step, and lay out the map. The
// server says who sends to whom and in which column and row; only the pixel
// positions are worked out here, from the cards' own heights.
(() => {
  const CARD = 260;
  const GAP_X = 150;
  const GAP_Y = 20;
  const PAD = 16;
  const ANCHOR = 26; // where a line meets a card, from its top
  const zooms = new Map(); // payout id -> chosen zoom; none means fit to width
  const undo = new Map(); // payout id -> previous orders of side-by-side accounts
  let refocus = null; // the grip to focus again after a reorder
  let drag = null;

  const stageNodes = (stage) => Array.from(stage.querySelectorAll("[data-node]"));
  const siblingsOf = (stage, node) =>
    stageNodes(stage)
      .filter((other) => other.dataset.parent !== undefined && other.dataset.parent === node.dataset.parent)
      .sort((a, b) => a.offsetTop - b.offsetTop);
  const subtree = (stage, node) => [
    node,
    ...stageNodes(stage)
      .filter((child) => child.dataset.parent === node.dataset.node)
      .flatMap((child) => subtree(stage, child)),
  ];

  function drawLines(stage) {
    const nodes = new Map(stageNodes(stage).map((node) => [node.dataset.node, node]));
    const paths = [];
    stage.querySelectorAll("[data-chip]").forEach((chip) => {
      const from = nodes.get(chip.dataset.from);
      const to = nodes.get(chip.dataset.to);
      if (!from || !to) return;
      const x1 = from.offsetLeft + from.offsetWidth;
      const y1 = from.offsetTop + ANCHOR;
      const x2 = to.offsetLeft;
      const y2 = to.offsetTop + ANCHOR;
      const turn = x1 + 22;
      const sent = chip.classList.contains("map-chip-sent");
      // Rounded corners where the line turns, smaller when the drop is short.
      const r = Math.min(10, Math.abs(y2 - y1) / 2);
      const step = Math.sign(y2 - y1) * r;
      const bend = r
        ? `H${turn - r}Q${turn} ${y1} ${turn} ${y1 + step}V${y2 - step}Q${turn} ${y2} ${turn + r} ${y2}`
        : "";
      const line = `M${x1} ${y1}${bend}H${x2 - 6}`;
      const head = `M${x2 - 8} ${y2 - 4}L${x2} ${y2}L${x2 - 8} ${y2 + 4}Z`;
      paths.push(
        `<path class="map-line${sent ? " map-line-sent" : ""}" d="${line}"/>` +
          `<path class="map-head${sent ? " map-line-sent" : ""}" d="${head}"/>`,
      );
      chip.style.left = `${(turn + x2) / 2}px`;
      chip.style.top = `${y2}px`;
    });
    // Sent lines go on top where two share a stretch.
    paths.sort((a, b) => a.includes("map-line-sent") - b.includes("map-line-sent"));
    stage.querySelector(".map-lines").innerHTML = paths.join("");
  }

  function layout(card) {
    const viewport = card.querySelector(".map-viewport");
    if (!viewport.clientWidth) return; // not on screen
    const stage = card.querySelector(".map-stage");
    const nodes = stageNodes(stage);
    const heights = [];
    nodes.forEach((node) => {
      const row = Number(node.dataset.row);
      heights[row] = Math.max(heights[row] || 0, node.offsetHeight);
    });
    const tops = [];
    let y = PAD;
    heights.forEach((height, row) => {
      tops[row] = y;
      y += height + GAP_Y;
    });
    nodes.forEach((node) => {
      node.style.left = `${PAD + Number(node.dataset.col) * (CARD + GAP_X)}px`;
      node.style.top = `${tops[Number(node.dataset.row)]}px`;
    });
    const columns = Number(stage.dataset.columns) || 1;
    const width = PAD * 2 + columns * CARD + (columns - 1) * GAP_X;
    // An open popover makes the canvas taller until it closes (#371).
    const pop = stage.querySelector(".map-pop:not(.hidden)");
    const height = Math.max(y - GAP_Y + PAD, pop ? pop.offsetTop + pop.offsetHeight + 8 : 0, 240);
    viewport.style.maxHeight = pop ? "none" : "";
    const fit = Math.max(0.6, Math.min(1, viewport.clientWidth / width));
    const zoom = zooms.get(card.dataset.map) || fit;
    stage.style.width = `${width}px`;
    stage.style.height = `${height}px`;
    stage.style.transform = `scale(${zoom})`;
    const sizer = card.querySelector(".map-sizer");
    sizer.style.width = `${width * zoom}px`;
    sizer.style.height = `${height * zoom}px`;
    card.querySelector('[data-zoom="fit"]').textContent = `${Math.round(zoom * 100)}%`;
    card.dataset.scale = zoom;
    drawLines(stage);
    card.querySelector("[data-map-undo]").disabled = !undo.get(card.dataset.map)?.length;
  }

  function layoutAll() {
    document.querySelectorAll("[data-map]").forEach(layout);
    if (refocus) {
      document.querySelector(`[data-map] [data-node="${refocus}"] [data-grip]`)?.focus();
      if (document.activeElement?.matches("[data-grip]")) refocus = null;
    }
  }

  function send(payoutId, ids) {
    window.htmx.ajax("POST", `/cashflow/${payoutId}/order`, {
      target: "#cashflow-page",
      swap: "outerHTML",
      values: { channel_ids: ids.join(",") },
    });
  }

  function reorder(card, node, to) {
    const before = siblingsOf(card.querySelector(".map-stage"), node).map((other) => other.dataset.node);
    const after = before.filter((id) => id !== node.dataset.node);
    after.splice(Math.max(0, Math.min(to, after.length)), 0, node.dataset.node);
    if (after.join() === before.join()) return layout(card);
    const history = undo.get(card.dataset.map) || [];
    undo.set(card.dataset.map, [...history, before].slice(-25));
    send(card.dataset.map, after);
  }

  function closePops(except) {
    document.querySelectorAll(".map-pop:not(.hidden)").forEach((pop) => {
      if (pop === except) return;
      pop.classList.add("hidden");
      layout(pop.closest("[data-map]"));
    });
  }

  function openPop(trigger) {
    const pop = document.getElementById(trigger.dataset.pop);
    if (!pop) return;
    closePops(pop);
    const card = trigger.closest("[data-map]");
    const stage = card.querySelector(".map-stage");
    const zoom = Number(card.dataset.scale) || 1;
    const at = trigger.getBoundingClientRect();
    const base = stage.getBoundingClientRect();
    pop.classList.remove("hidden");
    const left = Math.min((at.left - base.left) / zoom, stage.offsetWidth - pop.offsetWidth - 8);
    pop.style.left = `${Math.max(8, left)}px`;
    pop.style.top = `${Math.max(8, (at.bottom - base.top) / zoom + 6)}px`;
    layout(card);
    pop.scrollIntoView({ block: "nearest", inline: "nearest" });
    pop.querySelector("input:not([type=hidden]):not([type=checkbox]), select")?.focus();
  }

  document.addEventListener("click", (evt) => {
    const target = evt.target;
    const copy = target.closest("[data-copy]");
    if (copy) {
      navigator.clipboard?.writeText(copy.dataset.copy).then(() => {
        copy.classList.add("text-accent");
        copy.title = "Amount copied";
        copy.setAttribute("aria-label", "Amount copied");
      });
      return;
    }
    const toggle = target.closest("[data-step-toggle]");
    if (toggle) {
      const open = toggle.closest(".cf-step").classList.toggle("cf-step-open");
      toggle.textContent = open ? "Hide" : "Show";
      toggle.setAttribute("aria-expanded", String(open));
      return;
    }
    const card = target.closest("[data-map]");
    if (card) {
      const trigger = target.closest("[data-pop]");
      if (trigger) return openPop(trigger);
      if (target.closest("[data-pop-close]")) return closePops();
      const bills = target.closest("[data-bills]");
      if (bills) {
        const open = bills.getAttribute("aria-expanded") !== "true";
        bills.setAttribute("aria-expanded", String(open));
        bills.parentElement.querySelectorAll(".map-bill").forEach((row) => (row.hidden = !open));
        return layout(card);
      }
      const zoom = target.closest("[data-zoom]");
      if (zoom) {
        const now = Number(card.dataset.scale) || 1;
        if (zoom.dataset.zoom === "fit") zooms.delete(card.dataset.map);
        else {
          const next = now + (zoom.dataset.zoom === "in" ? 0.1 : -0.1);
          zooms.set(card.dataset.map, Math.max(0.5, Math.min(1.5, next)));
        }
        return layout(card);
      }
      if (target.closest("[data-map-undo]")) {
        const before = undo.get(card.dataset.map)?.pop();
        if (before) send(card.dataset.map, before);
        return;
      }
      if (target.closest("[data-map-reset]")) undo.delete(card.dataset.map);
    }
    if (!target.closest(".map-pop")) closePops();
    // The Steps/Map and payout switches put a map on screen.
    if (target.closest("[data-segment]")) requestAnimationFrame(layoutAll);
  });

  document.addEventListener("keydown", (evt) => {
    if (evt.key === "Escape") closePops();
    const grip = evt.target.closest?.("[data-grip]");
    if (!grip || (evt.key !== "ArrowUp" && evt.key !== "ArrowDown")) return;
    evt.preventDefault();
    const node = grip.closest("[data-node]");
    const card = grip.closest("[data-map]");
    const at = siblingsOf(card.querySelector(".map-stage"), node).indexOf(node);
    refocus = node.dataset.node;
    reorder(card, node, at + (evt.key === "ArrowUp" ? -1 : 1));
  });

  document.addEventListener("pointerdown", (evt) => {
    const grip = evt.target.closest("[data-grip]");
    if (!grip) return;
    const node = grip.closest("[data-node]");
    const card = grip.closest("[data-map]");
    evt.preventDefault();
    grip.focus();
    grip.setPointerCapture(evt.pointerId);
    drag = { node, card, start: evt.clientY, moving: subtree(card.querySelector(".map-stage"), node) };
  });

  document.addEventListener("pointermove", (evt) => {
    if (!drag) return;
    const dy = (evt.clientY - drag.start) / (Number(drag.card.dataset.scale) || 1);
    drag.dy = dy;
    drag.moving.forEach((node) => {
      node.style.transform = `translateY(${dy}px)`;
      node.classList.add("map-node-moving");
    });
  });

  function endDrag(evt) {
    if (!drag) return;
    const { node, card, moving, dy = 0 } = drag;
    drag = null;
    const others = siblingsOf(card.querySelector(".map-stage"), node).filter((other) => other !== node);
    const middle = node.offsetTop + dy + node.offsetHeight / 2;
    moving.forEach((item) => {
      item.style.transform = "";
      item.classList.remove("map-node-moving");
    });
    if (evt.type === "pointercancel" || Math.abs(dy) < 8) return;
    refocus = node.dataset.node;
    reorder(card, node, others.filter((other) => other.offsetTop + other.offsetHeight / 2 < middle).length);
  }
  document.addEventListener("pointerup", endDrag);
  document.addEventListener("pointercancel", endDrag);

  window.addEventListener("resize", layoutAll);
  document.addEventListener("DOMContentLoaded", layoutAll);
  // After list-tools.js has put the chosen payout and view back on screen.
  ["htmx:afterSettle", "htmx:historyRestore"].forEach((name) =>
    document.addEventListener(name, () => requestAnimationFrame(layoutAll)),
  );
})();
