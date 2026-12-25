// Phone sign-up (#276): agree first, then pick a provider. The Terms row
// is moved, not just reordered in CSS, so Tab follows what's on screen.
(function () {
  const form = document.querySelector(".auth-signup-form");
  const terms = form.querySelector(".checkbox-row");
  const agree = terms.querySelector("input");
  const phone = window.matchMedia("(max-width: 767px)");
  function lock() {
    const waiting = phone.matches && !agree.checked;
    form.querySelectorAll(".provider-btn").forEach((button) => {
      button.disabled = form.dataset.keyValid !== "true" || waiting;
    });
  }
  function place() {
    if (phone.matches) form.prepend(terms);
    else if (terms !== form.lastElementChild) form.append(terms);
    lock();
  }
  phone.addEventListener("change", place);
  agree.addEventListener("change", lock);
  // Coming back from the provider restores the tick without an event.
  window.addEventListener("pageshow", lock);
  place();
})();
