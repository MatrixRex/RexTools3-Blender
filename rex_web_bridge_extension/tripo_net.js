/**
 * RexTools3 Tripo net - content script. Collects what tripo_watch.js saw the page receive:
 *   - operations the page started (POST .../operation/*) -> operator_id + project_id
 *   - operator progress (.../progress)                    -> status / percent per operator
 *   - project details (.../project/detail/...)            -> model_url + visibility per project
 * Read-only: no requests of its own are ever made to api.tripo3d.ai.
 */
(function () {
  const T = (window.RexTripo = window.RexTripo || {});

  const ops = {};       // operator_id -> { status, progress, t }
  const projects = {};  // project_id  -> { model_url, visibility, seen }
  const listeners = [];
  let lastProgress = null; // newest row, for polls whose ids could not be read
  let netLoggedIn = false;
  let netCredits = -1;

  function noteProgress(items, ids, t) {
    (Array.isArray(items) ? items : []).forEach((it, i) => {
      if (!it) return;
      const row = { status: it.status || "", progress: typeof it.progress === "number" ? it.progress : 0, t };
      const id = it.operator_id || (ids && ids.length === items.length ? ids[i] : "");
      if (id) ops[id] = row;
      lastProgress = row;
    });
  }

  window.addEventListener("message", (e) => {
    const m = e.data;
    if (e.source !== window || !m || m.__rex !== "tripo-net") return;
    if (m.status === 401 || m.status === 403) {
      netLoggedIn = false;
      return;
    }
    const data = m.body && m.body.data;
    if (!data) return;
    const t = m.t || Date.now();

    if (m.body.code === 0 && /\/(user\/profile|operation\/|message\/new|project\/detail)/.test(m.url)) {
      netLoggedIn = true;
    }
    if (data.wallet && typeof data.wallet.total_credit === "number" && data.wallet.total_credit >= 0) {
      netCredits = Math.round(data.wallet.total_credit);
    }

    if (/\/operation\//.test(m.url) && m.method === "POST" && data.operator_id) {
      if (!m.replay) listeners.slice().forEach((l) => l({ operator_id: data.operator_id, project_id: data.project_id || "", at: t, url: m.url }));
    } else if (/\/progress/.test(m.url)) {
      noteProgress(data, m.ids, t);
    } else if (/\/project\/detail/.test(m.url)) {
      const id = data.id || data.project_id || (m.url.match(/detail\/(?:v\d+\/)?([0-9a-f-]{36})/) || [])[1];
      const url = (data.operator && data.operator.model_url) || data.model_url || "";
      const prev = id && projects[id];
      if (id && (!prev || prev.seen <= t)) projects[id] = { model_url: url, visibility: data.visibility || "", seen: t };
    }
  });
  window.postMessage({ __rex: "tripo-net-replay" }, window.location.origin);

  /** Resolves with the next operation the page starts (call BEFORE clicking the button that starts it). */
  T.expectOperation = function (timeoutMs) {
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        listeners.splice(listeners.indexOf(l), 1);
        reject(new Error("Tripo did not start the operation (not enough credits, or the page rejected the input)."));
      }, timeoutMs || 30000);
      const l = (op) => { clearTimeout(timer); listeners.splice(listeners.indexOf(l), 1); resolve(op); };
      listeners.push(l);
    });
  };

  /** Progress of operator `id`; without an id match, the newest progress row received after `since`. */
  T.operator = (id, since) => ops[id] || (lastProgress && lastProgress.t >= (since || 0) ? lastProgress : null);
  T.project = (id) => projects[id] || null;
  T.netLoggedIn = () => netLoggedIn;
  T.netCredits = () => netCredits;
})();
