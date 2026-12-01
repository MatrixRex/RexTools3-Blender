/**
 * RexTools3 Tripo Runner - content script on Tripo Studio.
 *
 * Claims jobs queued by Blender (core/tripo_bridge.py), performs them by driving the Studio UI (tripo_steps.js),
 * reports progress, then downloads the finished model with a plain GET and posts it back to Blender.
 *
 * Jobs (one at a time, the UI is single-threaded):
 *   image_to_3d : set image + settings -> Generate -> (Texture)            -> model file
 *   edit_model  : import GLB           -> (Unwrap UV) -> (Texture)         -> model file
 * Projects must not be Public: image-to-3D is checked before Generate is pressed (uploads are private already).
 */
(function () {
  const T = window.RexTripo;
  const BRIDGE = "http://127.0.0.1:28394";
  const BRIDGE_HEADERS = { "X-Rex-Bridge": "1" };
  const RESUME_KEY = "rexPendingJob";
  const FINISH_KEY = "rexFinishJob";
  const GENERATE_PATH = "/workspace/generate";
  const RUNNER_ID = Math.random().toString(36).slice(2, 10);
  const log = (...a) => console.log("%c[RexTools3 Tripo]", "color:#00ff88;font-weight:bold", ...a);

  class CancelError extends Error {}

  let dirty = false; // the page has been used by a job, so the next one starts from a fresh load
  let bridgeErrorLogged = false;

  // ───────────── Blender bridge ─────────────
  const bridge = (path, opts) => {
    const o = Object.assign({}, opts);
    o.headers = Object.assign({}, BRIDGE_HEADERS, o.headers || {});
    return fetch(BRIDGE + path, o);
  };

  function hasRuntimeProxy() {
    return typeof chrome !== "undefined" && chrome.runtime && typeof chrome.runtime.sendMessage === "function";
  }

  function bufferToBase64(buf) {
    const bytes = new Uint8Array(buf);
    const chunk = 0x8000;
    let bin = "";
    for (let i = 0; i < bytes.length; i += chunk) {
      bin += String.fromCharCode.apply(null, bytes.subarray(i, i + chunk));
    }
    return btoa(bin);
  }

  function base64ToUint8Array(b64) {
    const bin = atob(b64);
    const bytes = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) {
      bytes[i] = bin.charCodeAt(i);
    }
    return bytes;
  }

  async function bridgeRpc(path, method, payload) {
    if (hasRuntimeProxy()) {
      try {
        const res = await chrome.runtime.sendMessage({
          type: "REX_BRIDGE_JSON",
          path,
          method: method || "GET",
          body: payload,
        });
        if (res && typeof res.status === "number" && res.status > 0) {
          return res;
        }
        throw new Error((res && res.error) || "Bridge proxy unreachable");
      } catch (e) {
        // Fall back to direct fetch if runtime proxy failed
        try {
          const res = await bridge(path, {
            method: method || "GET",
            headers: payload !== undefined ? { "Content-Type": "application/json" } : {},
            body: payload !== undefined ? JSON.stringify(payload) : undefined,
          });
          let json = null;
          if (res.status !== 204) {
            try { json = await res.json(); } catch (_) {}
          }
          return { ok: res.ok, status: res.status, json };
        } catch (directErr) {
          throw e;
        }
      }
    }
    const res = await bridge(path, {
      method: method || "GET",
      headers: payload !== undefined ? { "Content-Type": "application/json" } : {},
      body: payload !== undefined ? JSON.stringify(payload) : undefined,
    });
    let json = null;
    if (res.status !== 204) {
      try { json = await res.json(); } catch (_) {}
    }
    return { ok: res.ok, status: res.status, json };
  }

  async function bridgeJson(path, payload) {
    const res = await bridgeRpc(path, "POST", payload);
    return res.ok && res.json ? res.json : {};
  }

  async function bridgeNext() {
    const res = await bridgeRpc("/jobs/next", "GET");
    return res.status === 200 ? res.json : null;
  }

  async function getFile(job, name, fallbackName, type) {
    const info = (job.files || {})[name] || {};
    const path = `/jobs/${job.id}/input/${name}`;
    try {
      const res = await bridge(path);
      if (!res.ok) throw new Error(`Could not read '${name}' from Blender (HTTP ${res.status}).`);
      return new File([await res.arrayBuffer()], info.name || fallbackName, { type });
    } catch (directErr) {
      if (!hasRuntimeProxy()) throw directErr;
      const res = await chrome.runtime.sendMessage({ type: "REX_BRIDGE_GET_FILE", path });
      if (!res || !res.ok || !res.base64) {
        throw new Error(`Could not read '${name}' from Blender (HTTP ${(res && res.status) || 0}).`);
      }
      return new File([base64ToUint8Array(res.base64)], info.name || fallbackName, { type });
    }
  }

  const imageFile = (job) => getFile(job, "image", "reference.png", "image/png");
  const modelFile = (job) => getFile(job, "model", `${(job.params || {}).name || "model"}.glb`, "model/gltf-binary");

  function reporter(jobId) {
    return async function report(progress, message) {
      const r = await bridgeJson(`/jobs/${jobId}/update`, { progress: Math.round(progress), message });
      if (r.cancelled) throw new CancelError("cancelled");
    };
  }

  async function deliver(job, detail) {
    const res = await fetch(detail.model_url, { credentials: "omit" });
    if (!res.ok) throw new Error(`Model download failed (HTTP ${res.status}).`);
    const data = await res.arrayBuffer();
    const filename = decodeURIComponent(detail.model_url.split("?")[0].split("/").pop() || "tripo_result.glb");
    const path = `/jobs/${job.id}/result?filename=${encodeURIComponent(filename)}`;
    try {
      const up = await bridge(path, {
        method: "POST", headers: { "Content-Type": "application/octet-stream" }, body: data,
      });
      if (!up.ok) throw new Error(`Blender rejected the result (HTTP ${up.status}).`);
    } catch (directErr) {
      if (!hasRuntimeProxy()) throw directErr;
      const up = await chrome.runtime.sendMessage({
        type: "REX_BRIDGE_POST_FILE",
        path,
        base64: bufferToBase64(data),
      });
      if (!up || !up.ok) throw new Error(`Blender rejected the result (HTTP ${(up && up.status) || 0}).`);
    }
  }

  /** Studio refetches the project after an operation; if that refresh never shows up, reopen the project
   *  (the page then loads it itself) and pick the job up again after the reload. Never re-runs paid steps. */
  async function finishJob(job, project, report, since) {
    await report(95, "Downloading model...");
    const detail = await T.modelUrl(project, since, 30000);
    if (detail) return deliver(job, detail);
    sessionStorage.setItem(FINISH_KEY, JSON.stringify({ job, project }));
    location.assign(`${GENERATE_PATH}/${project}`);
    await new Promise(() => {}); // the page is unloading
  }

  async function finishAfterReload(saved) {
    const { job, project } = saved;
    const report = reporter(job.id);
    try {
      await report(96, "Downloading model...");
      const detail = await T.modelUrl(project, 0, 60000);
      if (!detail) throw new Error("Tripo finished but the page never received the model file.");
      await deliver(job, detail);
    } catch (e) {
      if (e instanceof CancelError) return;
      await bridgeJson(`/jobs/${job.id}/fail`, { error: e.message || String(e) });
    }
  }

  // ───────────── pipelines ─────────────
  async function runImageTo3D(job, report) {
    const p = job.params;
    await report(2, "Preparing Tripo Studio...");
    T.setFile(await T.waitFor(() => T.fileInput("image"), 20000, "the image upload"), await imageFile(job));
    await T.waitImageUploaded();
    await T.configureImageTo3D(p);

    await report(8, "Submitting mesh generation...");
    const op = await T.pressGenerate();
    const project = op.project_id || (location.pathname.match(/[0-9a-f-]{36}/) || [])[0] || "";
    const textureAfter = p.texture && /^Nexus/i.test(p.model_version || ""); // Smart Mesh has no texture switch
    let since = await T.waitOperator(op, report, "Generating 3D mesh", 8, textureAfter ? 55 : 92);
    if (textureAfter) {
      const tex = await T.generateTexture(await imageFile(job), p);
      since = await T.waitOperator(tex, report, "Texturing", 55, 92);
    }
    await finishJob(job, project, report, since);
  }

  async function runEditModel(job, report) {
    const p = job.params;
    await report(2, "Uploading model...");
    const imp = await T.importModel(await modelFile(job));
    let since = await T.waitOperator(imp, report, "Preparing mesh", 5, 20);

    const uvEnd = p.texture ? 50 : 92;
    if (p.uv) {
      const uv = await T.unwrapUv();
      await T.waitOperator(uv, report, "UV unwrapping", 20, uvEnd);
      since = await T.saveUv(); // the page refetches the project once the unwrap is applied
    }
    if (p.texture) {
      await report(uvEnd, "Uploading texture reference...");
      if (p.uv) await T.modelUrl(imp.project_id, since, 20000); // let the saved UVs land before texturing
      const tex = await T.generateTexture(await imageFile(job), p);
      since = await T.waitOperator(tex, report, "Texturing", uvEnd, 92);
    }
    await finishJob(job, imp.project_id, report, since);
  }

  async function runJob(job) {
    const report = reporter(job.id);
    log("job", job.id, job.kind);
    dirty = true;
    try {
      if (job.kind === "image_to_3d") await runImageTo3D(job, report);
      else if (job.kind === "edit_model") await runEditModel(job, report);
      else throw new Error(`Unknown job kind '${job.kind}'.`);
    } catch (e) {
      if (e instanceof CancelError) return log("job cancelled", job.id);
      console.error("[RexTools3 Tripo] job failed", e);
      await bridgeJson(`/jobs/${job.id}/fail`, { error: e.message || String(e) });
    }
  }

  // ───────────── main loop ─────────────
  let running = false;

  /** A job needs a fresh /workspace/generate page; reload into one and resume the job there. */
  function isFreshGenerate() {
    return location.pathname === GENERATE_PATH && !dirty;
  }

  async function sendHeartbeat() {
    const loggedIn = T.loggedIn();
    await bridgeJson("/bridge/runner", {
      logged_in: loggedIn,
      credits: T.credits(),
      runner_id: RUNNER_ID,
    });
    bridgeErrorLogged = false;
    return loggedIn;
  }

  if (hasRuntimeProxy() && chrome.runtime.onMessage) {
    chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
      if (msg && msg.type === "REX_TRIPO_PING") {
        sendHeartbeat().catch(() => {});
        sendResponse({ ok: true });
        return false;
      }
      return false;
    });
  }

  async function pump() {
    if (running) return;
    running = true;
    try {
      const loggedIn = await sendHeartbeat();
      if (!loggedIn) return;

      const finishing = sessionStorage.getItem(FINISH_KEY);
      if (finishing) {
        sessionStorage.removeItem(FINISH_KEY);
        dirty = true;
        await finishAfterReload(JSON.parse(finishing));
        return;
      }

      let job = null;
      const saved = sessionStorage.getItem(RESUME_KEY);
      if (saved) {
        if (!isFreshGenerate()) { location.assign(GENERATE_PATH); return; }
        sessionStorage.removeItem(RESUME_KEY);
        job = JSON.parse(saved);
      } else {
        job = await bridgeNext();
        if (job && !isFreshGenerate()) {
          sessionStorage.setItem(RESUME_KEY, JSON.stringify(job));
          location.assign(GENERATE_PATH);
          return;
        }
      }
      if (job) await runJob(job);
    } catch (e) {
      if (!bridgeErrorLogged) {
        bridgeErrorLogged = true;
        console.warn("[RexTools3 Tripo] Bridge unreachable:", e && e.message ? e.message : e);
      }
    } finally {
      running = false;
    }
  }

  (async function loop() {
    await T.sleep(2000);
    for (;;) {
      if (running) {
        sendHeartbeat().catch(() => {});
      } else {
        await pump();
      }
      await T.sleep(1500);
    }
  })();
  log("runner active");
})();
