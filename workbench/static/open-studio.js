// A Desktop launch uses a one-time grant, never the owner's workspace token.
try {
  const grant = location.hash.slice(1);
  history.replaceState(null, "", "/_stolz/studio");
  if (window.opener || window.parent !== window || !/^[A-Za-z0-9_-]{43}$/.test(grant)) throw Error();
  const response = await fetch("/api/view-studio", {
    method: "POST",
    headers: { "Content-Type": "application/json", Authorization: "Bearer " + grant },
    body: "{}",
    cache: "no-store",
    redirect: "error",
    signal: AbortSignal.timeout(6000),
  });
  if (!response.ok) throw Error();
  const { child } = await response.json();
  if (!/^[A-Za-z0-9_-]{43}$/.test(child)) throw Error();
  sessionStorage.removeItem("stolz:view");
  sessionStorage.removeItem("stolz:window");
  sessionStorage.setItem("aw-token", child);
  sessionStorage.setItem("stolz:studio", "open");
  location.replace("/");
} catch {
  document.body.textContent =
    "Откройте сценарии заново из Stolz AI. · Reopen pipelines from Stolz AI.";
}
