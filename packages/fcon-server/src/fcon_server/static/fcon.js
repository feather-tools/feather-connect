// Feather Connect's one script (basic-dashboard, design decision 6): a form sent once is not
// sent again. Its button says it is busy until the page answers; a second press does nothing.
// With scripts off, every form still works: the server answers each press.
"use strict";

document.addEventListener("submit", (event) => {
  const form = event.target;
  if (!(form instanceof HTMLFormElement)) {
    return;
  }
  if (form.dataset.busy === "yes") {
    event.preventDefault();
    return;
  }
  form.dataset.busy = "yes";
  const button = event.submitter || form.querySelector("button[type=submit]");
  if (button) {
    button.dataset.label = button.textContent;
    button.textContent = "Loading…";
    button.setAttribute("aria-disabled", "true");
  }
});

// A page the browser shows again from its back-forward cache is ready to send again.
window.addEventListener("pageshow", (event) => {
  if (!event.persisted) {
    return;
  }
  for (const form of document.querySelectorAll("form[data-busy]")) {
    delete form.dataset.busy;
  }
  for (const button of document.querySelectorAll("button[aria-disabled]")) {
    button.removeAttribute("aria-disabled");
    button.textContent = button.dataset.label || button.textContent;
  }
});
