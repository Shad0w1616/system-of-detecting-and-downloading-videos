"use strict";

const sections = [...document.querySelectorAll("main section")];
const navigation = [...document.querySelectorAll("nav a")];

function showSection() {
  const section = sections.find(item => "#" + item.id === location.hash) ?? sections[0];
  for (const item of sections) item.hidden = item !== section;
  for (const link of navigation) {
    if (link.hash === "#" + section.id) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
}

window.addEventListener("hashchange", showSection);
showSection();

document.querySelector("#job-filter").addEventListener("change", event => {
  for (const row of document.querySelectorAll("[data-result]")) {
    row.hidden = Boolean(event.target.value) && row.dataset.result !== event.target.value;
  }
});

const toggle = document.querySelector("[data-job-toggle]");
let paused = false;
toggle.addEventListener("click", () => {
  paused = !paused;
  toggle.textContent = paused ? "Возобновить" : "Поставить на паузу";
  const status = paused ? "На паузе" : "Выполняется";
  document.querySelector("[data-job-status]").textContent = status + " · 18 из 24 обработано";
});

for (const chart of document.querySelectorAll("[data-series]")) {
  for (const value of chart.dataset.series.split(",")) {
    const bar = document.createElement("span");
    bar.style.height = value + "%";
    chart.append(bar);
  }
}
