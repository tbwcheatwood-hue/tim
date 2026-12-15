/**
 * Telemetry and Interface Module (T.I.M.) — device workspace tabs.
 */
const body = document.body;
const tabs = Array.from(document.querySelectorAll(".tabs [data-tab]"));
const panels = {
  parts: document.getElementById("tab-parts"),
  diagnostics: document.getElementById("tab-diagnostics"),
};

export function selectTab(name, push = true) {
  const target = panels[name] ? name : "parts";
  tabs.forEach((tab) => tab.setAttribute("aria-selected", String(tab.dataset.tab === target)));
  Object.entries(panels).forEach(([key, panel]) => {
    if (panel) panel.hidden = key !== target;
  });
  if (push) {
    const params = new URLSearchParams(location.search);
    params.set("tab", target);
    history.replaceState(null, "", `?${params.toString()}`);
  }
  window.dispatchEvent(new CustomEvent("tim:tab", { detail: { tab: target } }));
  return target;
}

tabs.forEach((tab) => tab.addEventListener("click", () => selectTab(tab.dataset.tab)));
selectTab(body.dataset.startTab || "parts", false);
window.timSelectTab = selectTab;
