/* Vacho · WhatsApp ref (Apache-2.0). Ties a WhatsApp click on your site to the ad click that brought
   the visitor. Each click on a WhatsApp link gets a short code, e.g. "(ref K7P2Q)", added to the
   pre-filled message, and the pair code <-> gclid/UTM is sent to your logger (Apps Script, Code.gs).
   Config, before this script:  <script>window.WAREF={endpoint:"https://script.google.com/macros/s/…/exec"}</script>
   Short links (wa.link/…) redirect elsewhere, so the code can't ride on them: map each one to its
   real target in WAREF.links, e.g. links:{"wa.link/abc123":"https://api.whatsapp.com/send?phone=…&text=…"}.
   No personal data is read or sent: only the code, click ids, UTM tags and the page path. */
(function () {
  var cfg = window.WAREF || {}, KEY = "waref_click", DAYS = 90;
  var IDS = ["gclid", "gbraid", "wbraid", "utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content"];
  var WA = /^(https?:\/\/(wa\.me|api\.whatsapp\.com|web\.whatsapp\.com)\/|whatsapp:\/\/send)/i;
  var ABC = "ABCDEFGHJKMNPQRSTUVWXYZ23456789", TAG = /\s*\(ref [A-Z0-9]{5}\)/g;

  function store(v) { try { localStorage.setItem(KEY, JSON.stringify(v)); } catch (e) {} }
  function load() {
    try { var v = JSON.parse(localStorage.getItem(KEY) || "null");
      return v && Date.now() - v.t < DAYS * 864e5 ? v : null; } catch (e) { return null; }
  }
  // last ad click wins, like Google Ads' own last-click
  var q = new URLSearchParams(location.search), got = { t: Date.now(), landing: location.pathname }, any = false;
  IDS.forEach(function (k) { var x = q.get(k); if (x) { got[k] = x.slice(0, 300); any = true; } });
  if (any) store(got);

  // First letter says where the visit came from: "G" = a Google Ads click id is on record
  // (gclid/gbraid/wbraid, last 90 days); any other first letter = no ad click.
  var NOG = ABC.replace("G", "");
  function code(ads) {
    var b = new Uint8Array(5);
    (window.crypto || window.msCrypto).getRandomValues(b);
    var s = ads ? "G" : NOG[b[0] % NOG.length];
    for (var i = 1; i < 5; i++) s += ABC[b[i] % ABC.length];
    return s;
  }

  document.addEventListener("click", function (ev) {
    var a = ev.target && ev.target.closest ? ev.target.closest("a[href]") : null;
    if (!a) return;
    var h = a.getAttribute("href") || "";
    if (/^https?:\/\/wa\.link\//i.test(h)) {  // short link: swap in its real target, if mapped
      var to = (cfg.links || {})[h.replace(/^https?:\/\//i, "").replace(/\/+$/, "").toLowerCase()];
      if (!to) return;
      a.setAttribute("href", to);
    }
    if (!WA.test(a.getAttribute("href"))) return;
    var c = load() || {}, ref = code(!!(c.gclid || c.gbraid || c.wbraid)), u;
    try { u = new URL(a.href); } catch (e) { return; }
    var text = (u.searchParams.get("text") || "").replace(TAG, "");
    u.searchParams.delete("text");
    // %20, not "+": WhatsApp does not read "+" as a space everywhere
    a.href = u.protocol + "//" + u.host + u.pathname + (u.search ? u.search + "&" : "?") + "text=" +
      encodeURIComponent((text ? text + " " : "") + "(ref " + ref + ")") + u.hash;  // followed after this handler
    var row = { ref: ref, page: location.pathname };
    IDS.forEach(function (k) { row[k] = c[k] || ""; });
    row.landing = c.landing || "";
    if (cfg.endpoint) {
      var body = JSON.stringify(row);  // text/plain: no CORS preflight, Apps Script reads postData.contents
      if (!(navigator.sendBeacon && navigator.sendBeacon(cfg.endpoint, new Blob([body], { type: "text/plain" })))) {
        fetch(cfg.endpoint, { method: "POST", body: body, mode: "no-cors", keepalive: true }).catch(function () {});
      }
    }
    (window.dataLayer = window.dataLayer || []).push({ event: "waref_click", waref: ref });
  }, true);
})();
