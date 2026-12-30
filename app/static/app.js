"use strict";
const $ = (selector) => document.querySelector(selector);
const started = performance.now();
const answer = $("#answer");

function stamp() {
  if (answer && answer.response_ms.value === "0") answer.response_ms.value = Math.round(performance.now() - started);
}

// Meaning cards: think first, then reveal and judge.
const reveal = $("#reveal");
if (reveal) {
  const ideas = [...document.querySelectorAll(".idea")];
  const right = $("#right");
  const update = () => {
    if (!ideas.length) return;
    const ticked = ideas.filter((box) => box.checked).length;
    answer.ideas.value = ticked;
    right.disabled = ticked < ideas.length;
  };
  reveal.addEventListener("click", () => {
    stamp();
    $("#back").hidden = false;
    reveal.hidden = true;
    if (answer.typed) answer.typed.readOnly = true;
    $("#ask-ai").hidden = !answer.typed || !answer.typed.value.trim();
    update();
    // Not the button: a second Enter must not mark the answer as right.
    (ideas[0] || $("#back")).focus();
  });
  ideas.forEach((box) => box.addEventListener("change", update));
  // Enter in the text box reveals the answer; it must never submit unseen.
  if (answer.typed) answer.typed.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey && !event.isComposing) { event.preventDefault(); if (!reveal.hidden) reveal.click(); }
  });
}
if (answer) answer.addEventListener("submit", stamp);

// Shortcuts: 1 = had it, 2 = missed it, Enter = continue.
document.addEventListener("keydown", (event) => {
  if (event.repeat || event.ctrlKey || event.metaKey || event.altKey || event.target.closest("input:not([type=checkbox]), textarea:not([readonly]), select")) return;
  if (event.key === "Enter" && event.target.closest("button, a, summary, input")) return;
  const target = document.querySelector(`[data-key="${CSS.escape(event.key)}"]`);
  if (target && !target.disabled && target.offsetParent) { event.preventDefault(); target.click(); }
});

// One submission per form, with a word about what is happening.
document.querySelectorAll("form[data-once]").forEach((form) => form.addEventListener("submit", () => {
  const button = form.querySelector("button");
  setTimeout(() => { button.disabled = true; button.textContent = form.dataset.once; });
}));
window.addEventListener("pageshow", (event) => { if (event.persisted) location.reload(); });

// Keep a free-writing draft if the page is closed.
const draft = $("[data-draft]");
if (draft) {
  try {
    if (!draft.value) draft.value = localStorage.getItem(draft.dataset.draft) || "";
    draft.addEventListener("input", () => localStorage.setItem(draft.dataset.draft, draft.value));
  } catch { /* storage is blocked: drafts are only a convenience */ }
}

if ("speechSynthesis" in window) document.querySelectorAll(".speak").forEach((button) => {
  button.hidden = false;
  button.addEventListener("click", () => {
    const speech = new SpeechSynthesisUtterance(button.dataset.say);
    speech.lang = "en";
    speechSynthesis.cancel();
    speechSynthesis.speak(speech);
  });
});

document.querySelectorAll("[data-copy]").forEach((button) => button.addEventListener("click", async () => {
  const box = document.getElementById(button.dataset.copy);
  // As JSON, and without backticks, the answer cannot break out of its block in the prompt.
  if (button.dataset.slot) box.value = box.value.replace(button.dataset.slot, () => JSON.stringify(answer.typed.value.trim()).replaceAll("`", "\\u0060"));
  let copied = false;
  try { await navigator.clipboard.writeText(box.value); copied = true; } catch {
    // Clipboard access needs HTTPS or localhost. Elsewhere, fall back to the older way.
    box.hidden = false; // also lets it be copied by hand if this fails too
    box.focus(); box.select();
    copied = document.execCommand("copy");
  }
  const label = button.textContent;
  button.textContent = copied ? "Copied" : "Press Ctrl+C or ⌘C to copy";
  setTimeout(() => { button.textContent = label; }, 2500);
}));

document.querySelectorAll("[data-submit]").forEach((field) => field.addEventListener("change", () => field.form.requestSubmit()));

const wait = $("[data-refresh]");
if (wait) setInterval(() => {
  // Never reload over something being typed.
  if (![...document.querySelectorAll("textarea")].some((box) => box.value || box === document.activeElement)) location.reload();
}, wait.dataset.refresh * 1000);
