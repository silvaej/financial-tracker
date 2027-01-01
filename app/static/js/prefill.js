// Opens an add row already filled in, from a link such as Andy's "Add as
// expense": ?add=<row>&<field name>=<value>. Nothing is saved until the user
// submits it.
(function () {
  const query = new URLSearchParams(window.location.search);
  const slug = query.get("add");
  if (!slug || !/^[a-z-]+$/.test(slug)) return;
  const row = document.getElementById(`add-${slug}-row`);
  const trigger = document.getElementById(`add-${slug}-trigger`);
  if (!row || !trigger || trigger.disabled) return;
  // Reloading shouldn't fill it in again.
  window.history.replaceState(window.history.state, "", window.location.pathname);

  const panel = row.closest("[data-segment-group]");
  if (panel) {
    const segment = document.querySelector(`[data-segments="${panel.dataset.segmentGroup}"] [data-segment="${panel.dataset.segmentPanel}"]`);
    if (segment) segment.click();
  }
  // base.html's.
  toggleAddRow(row.id, trigger);
  query.forEach((value, name) => {
    const field = document.querySelector(`[form="add-${slug}-form"][name="${CSS.escape(name)}"]`);
    if (!field || field.type === "file" || field.type === "hidden") return;
    field.value = value;
    field.dispatchEvent(new Event("input", { bubbles: true }));
    field.dispatchEvent(new Event("change", { bubbles: true }));
  });
  row.scrollIntoView({ block: "center" });
})();
