/**
 * RexTools3 Tripo watch - runs in the page's own JS world (document_start) on Tripo Studio.
 *
 * Purely passive: it never issues a request. It only clones the JSON responses the Studio app already
 * receives from api.tripo3d.ai and forwards them (window.postMessage) to tripo_net.js, which tracks the
 * progress of jobs and the finished model's URL. For progress polls it also forwards the operator ids the
 * page asked about, so each progress row can be matched to its operator.
 * Responses that arrive before the content scripts load are kept and replayed when they ask for them.
 */
(function () {
  if (window.__rexTripoWatch) return;
  window.__rexTripoWatch = true;

  const API_HOST = "api.tripo3d.ai";
  const MAX_BODY = 2 * 1024 * 1024;
  const KEEP = 40;
  const recent = [];

  function progressIds(body) {
    if (typeof body !== "string" || body.length > 10000) return null;
    try {
      const ids = JSON.parse(body).ids;
      return Array.isArray(ids) ? ids.map(String) : null;
    } catch (e) {
      return null;
    }
  }

  function forward(url, method, status, text, reqBody) {
    if (!text || text.length > MAX_BODY || text.charCodeAt(0) !== 123) return; // "{" only
    let body;
    try { body = JSON.parse(text); } catch (e) { return; }
    const msg = { __rex: "tripo-net", url: String(url), method: String(method || "GET").toUpperCase(), status, body, t: Date.now() };
    if (/\/progress/.test(msg.url)) msg.ids = progressIds(reqBody);
    if (/\/project\/detail|\/operation\/|\/user\/profile/.test(msg.url)) {
      recent.push(msg);
      if (recent.length > KEEP) recent.shift();
    }
    window.postMessage(msg, window.location.origin);
  }

  window.addEventListener("message", (e) => {
    if (e.source === window && e.data && e.data.__rex === "tripo-net-replay") {
      recent.forEach((m) => window.postMessage(Object.assign({}, m, { replay: true }), window.location.origin));
    }
  });

  const origFetch = window.fetch;
  window.fetch = function (input, init) {
    const promise = origFetch.apply(this, arguments);
    try {
      const url = typeof input === "string" ? input : (input && input.url) || "";
      if (String(url).includes(API_HOST)) {
        const method = (init && init.method) || (input && input.method) || "GET";
        const reqBody = init && init.body;
        promise.then((res) => {
          try { res.clone().text().then((t) => forward(url, method, res.status, t, reqBody)).catch(() => {}); } catch (e) { /* ignore */ }
        }).catch(() => {});
      }
    } catch (e) { /* never break the page */ }
    return promise;
  };

  const origOpen = XMLHttpRequest.prototype.open;
  const origSend = XMLHttpRequest.prototype.send;
  XMLHttpRequest.prototype.open = function (method, url) {
    try {
      if (String(url).includes(API_HOST)) {
        this.__rex = { method, url };
        this.addEventListener("load", () => {
          try {
            if (this.responseType === "" || this.responseType === "text") forward(url, method, this.status, this.responseText, this.__rex.body);
          } catch (e) { /* ignore */ }
        });
      }
    } catch (e) { /* ignore */ }
    return origOpen.apply(this, arguments);
  };
  XMLHttpRequest.prototype.send = function (body) {
    try { if (this.__rex) this.__rex.body = body; } catch (e) { /* ignore */ }
    return origSend.apply(this, arguments);
  };
})();
