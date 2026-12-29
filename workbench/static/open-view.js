// This page is returned only to an accepted, single-use form POST.
const identity = document.querySelector("#connection");
try {
  const { child, attempt } = identity.dataset;
  identity.remove();
  if (window.opener !== null || window.parent !== window || sessionStorage.getItem("aw-token"))
    throw Error();
  sessionStorage.setItem("stolz:attempt", attempt);
  const response = await fetch("/api/view-confirm", {
    method: "POST",
    headers: { "Content-Type": "application/json", Authorization: "Bearer " + child },
    body: JSON.stringify({ attempt }),
    cache: "no-store",
    signal: AbortSignal.timeout(6000),
  });
  if (!response.ok) throw Error();
  const { target } = await response.json();
  sessionStorage.setItem("stolz:view", JSON.stringify(target));
  sessionStorage.setItem("aw-token", child);
  sessionStorage.removeItem("stolz:attempt");
  location.replace("/");
} catch {
  document.body.textContent =
    "Окно не подключено. Откройте его заново из Stolz AI. · Window not connected. Reopen it from Stolz AI.";
}
