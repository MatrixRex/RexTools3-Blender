/**
 * RexTools3 Tripo steps - content script. One function per thing a user does in Tripo Studio:
 * pick settings, press Generate / Unwrap UV / Generate Texture, wait for the result.
 * Everything goes through the page's own UI; nothing here talks to api.tripo3d.ai.
 * Every setting that affects cost or privacy is read back after setting it; a mismatch stops the job
 * before any credits are spent.
 */
(function () {
  const T = (window.RexTripo = window.RexTripo || {});
  const OPERATOR_TIMEOUT_MS = 20 * 60 * 1000;
  const HD_VERSIONS = [["H3.1", /H3\.1/], ["H3.0", /H3\.0/], ["H2.5", /H2\.5/]];
  const PRIVACY = /^(Public|Private|Sharing Only)$/;

  /** The main Generate button: the bottom-most "Generate..." button that is not one of the side actions
   *  ("Generate Multi-Views" sits above it and also costs credits). Its price label is not relied on. */
  const generateButton = () => Array.from(document.querySelectorAll("button"))
    .filter((b) => T.isVisible(b) && /^Generate\b/.test(b.innerText.trim()) && !/Multi|View|Image|Texture|Part/i.test(b.innerText))
    .sort((a, b) => b.getBoundingClientRect().bottom - a.getBoundingClientRect().bottom)[0] || null;

  // ───────────── privacy ─────────────
  /** Projects must not be Public. "Private" and "Sharing Only" are left alone; Public is switched to Private. */
  T.ensureNotPublic = async function () {
    const read = () => { const t = T.byText('button[role="combobox"],button', PRIVACY); return t ? t.innerText.trim() : ""; };
    const current = read();
    if (!current) throw new Error("Tripo Studio: Privacy setting not found.");
    if (current !== "Public") return;
    T.click(T.byText('button[role="combobox"],button', PRIVACY));
    // Options of a closed list can linger in the DOM; only use the one in the list that is open now.
    const option = await T.waitFor(() => Array.from(document.querySelectorAll('[role="option"]')).find((o) => {
      const list = o.closest('[role="listbox"]');
      return T.isVisible(o) && o.innerText.trim() === "Private" && (!list || list.getAttribute("data-state") === "open");
    }), 5000, "the 'Private' option");
    T.click(option);
    await T.sleep(600);
    if (read() === "Public" || !read()) throw new Error("The Tripo project is set to Public and could not be changed; nothing was generated.");
  };

  /** After a file is handed to an image slot, Studio uploads and checks it (several seconds for a large
   *  image) while the action button already looks enabled. Wait until the preview of the new image shows. */
  T.waitImageUploaded = async function () {
    const uploading = () => !!T.byText("div,span,p", /^Upload(ing)?\.\.\.$/);
    const preview = () => Array.from(document.querySelectorAll("img"))
      .some((i) => T.isVisible(i) && i.src.startsWith("blob:") && i.complete && i.naturalWidth > 0);
    const started = Date.now();
    while (!uploading() && !preview() && Date.now() - started < 5000) await T.sleep(250);
    await T.waitFor(() => !uploading() && preview(), 90000, "the image upload to finish");
    await T.sleep(1000);
  };

  // ───────────── image to 3D settings ─────────────
  /** The Quad button, preferring one inside an open popover (closed popovers can linger in the DOM). */
  const quadButton = () => {
    const all = Array.from(document.querySelectorAll("button")).filter((b) => T.isVisible(b) && /^Quad\b/.test(b.innerText.trim()));
    return all.find((b) => { const d = b.closest('[role="dialog"]'); return d && d.getAttribute("data-state") === "open"; }) || all[0] || null;
  };

  /** Topology popover: Quad/Triangle + polycount. The slider's aria-valuenow is the value Studio will use. */
  async function setTopology(p, triggerPattern) {
    // Closed popovers stay in the DOM (their close animation never ends in a background tab), so "open"
    // is read from the popover's data-state, never from visibility.
    const isOpen = () => { const q = quadButton(); const d = q && q.closest('[role="dialog"]'); return !!d && d.getAttribute("data-state") === "open"; };
    const trigger = await T.waitText("p,span,div,button", triggerPattern, 5000, "the geometry settings");
    if (!isOpen()) T.click(trigger);
    await T.waitFor(isOpen, 5000, "the geometry settings to open");
    const quad = quadButton();
    const tri = Array.from(quad.parentElement.querySelectorAll("button")).find((b) => /^Triangle\b/.test(b.innerText.trim()));
    const want = p.quad ? quad : tri;
    if (!T.isOn(want)) T.click(want);
    await T.sleep(300);
    if (!T.isOn(want)) throw new Error(`Could not select ${p.quad ? "Quad" : "Triangle"} topology.`);

    const panel = T.ancestorWith(quad, 'input:not([type="file"])');
    const box = panel && panel.querySelector('input:not([type="file"])');
    const slider = panel && panel.querySelector('[role="slider"]');
    if (p.face_limit && box) {
      const min = slider ? Number(slider.getAttribute("aria-valuemin")) : 0;
      const max = slider ? Number(slider.getAttribute("aria-valuemax")) : Infinity;
      const value = Math.max(min, Math.min(max, Math.round(p.face_limit)));
      await T.setNumber(box, value);
      const used = slider ? Number(slider.getAttribute("aria-valuenow")) : Number(box.value);
      if (used !== value) throw new Error(`Could not set the polycount to ${value} (Studio kept ${used}).`);
    }
    if (p.texture !== undefined && triggerPattern.source.includes("Texture")) {
      await T.setSwitch(T.switchFor(/^Texture$/, panel), !!p.texture);
    }
    await T.togglePanelClosed(trigger, isOpen);
  }

  /** Smart Mesh can make 1, 2 or 4 models per press (x credits); always make exactly one. */
  async function setSingleGeneration() {
    const label = T.byText("p,span,div", "Number of Generation");
    if (!label) return; // HD Model has no such option
    const row = T.ancestorWith(label, "button");
    const one = row && Array.from(row.querySelectorAll("button")).find((b) => b.innerText.trim() === "1");
    if (!one) throw new Error("Tripo Studio: 'Number of Generation' buttons not found.");
    if (!T.isOn(one)) T.click(one);
    await T.sleep(300);
    if (!T.isOn(one)) throw new Error("Could not set 'Number of Generation' to 1.");
  }

  T.configureImageTo3D = async function (p) {
    const smart = /^Nexus/i.test(p.model_version || "");
    T.click(await T.waitText("button", smart ? "Smart Mesh" : "HD Model", 10000, "the model tabs"));
    await T.sleep(800);

    await setTopology(p, smart ? /^Topology$/ : /^Geometry & Texture$/);

    if (!smart) {
      const wanted = HD_VERSIONS.find(([, re]) => re.test(p.model_version || ""));
      if (wanted) {
        T.click(await T.waitFor(() => T.byText("button", /^(H3\.1|H3\.0|H2\.5)\b/), 5000, "the AI model picker"));
        T.click(await T.waitText('[role="option"],div,button', new RegExp(`^${wanted[0].replace(".", "\\.")}\\b`), 5000, wanted[0]));
        await T.sleep(400);
      }
    }
    await setSingleGeneration();
    await T.ensureNotPublic();
  };

  // ───────────── pressing the big buttons ─────────────
  /** Press `button` and return the operation the page started ({operator_id, project_id, at}).
   *  Re-presses while the page ignores it (e.g. still checking the image), never once it is busy. */
  T.startOperation = async function (button) {
    if (!button || button.disabled) throw new Error("Tripo Studio: the action button is not available (no model selected or not enough credits).");
    let done = false;
    const started = T.expectOperation(45000);
    started.then(() => { done = true; }, () => { done = true; });
    for (let i = 0; i < 7 && !done; i++) {
      if (button.disabled || !document.contains(button)) break; // the page took the click and is busy
      T.click(button);
      for (let w = 0; w < 6 && !done; w++) await T.sleep(1000);
    }
    return started;
  };

  T.pressGenerate = async function () {
    const btn = await T.waitFor(() => { const b = generateButton(); return b && !b.disabled && b; }, 30000, "the Generate button to enable");
    return T.startOperation(btn);
  };

  /** Wait for an operation to finish, mapping its 0-100 progress onto [from, to] of the whole job.
   *  Returns the time the page saw it finish (later project refreshes carry the new model). */
  T.waitOperator = async function (op, report, label, from, to) {
    const started = Date.now();
    for (;;) {
      const row = T.operator(op.operator_id, op.at);
      const pct = row ? row.progress : 0;
      if (row && row.status === "success") return row.t - 500;
      if (row && row.status && !/^(queued|running|waiting)$/.test(row.status)) throw new Error(`Tripo ${label} ${row.status}.`);
      await report(from + (to - from) * (pct / 100), `${label} (${pct}%)`);
      if (Date.now() - started > OPERATOR_TIMEOUT_MS) throw new Error(`Tripo ${label} timed out.`);
      await T.sleep(2000);
    }
  };

  // ───────────── import / UV / texture ─────────────
  T.importModel = async function (file) {
    const started = T.expectOperation(90000);
    started.catch(() => {});
    T.setFile(T.fileInput("model"), file);
    // "Find the Best Angle" dialog: it ignores clicks until its preview has loaded, so press until it closes.
    const confirm = await T.waitText("button", /^Confirm$/, 30000, "the import dialog");
    for (let i = 0; i < 15 && document.contains(confirm) && T.isVisible(confirm); i++) {
      T.click(confirm);
      await T.sleep(2000);
    }
    return started;
  };

  T.unwrapUv = async function () {
    await T.openTool("/workspace/smart-uv");
    const btn = await T.waitFor(() => { const b = T.byText("button", /^Unwrap UV\b/); return b && !b.disabled && b; }, 30000, "the Unwrap UV button");
    return T.startOperation(btn);
  };

  /** The unwrap only becomes part of the mesh once "Save" is pressed. Returns the time of the press. */
  T.saveUv = async function () {
    const btn = await T.waitFor(() => { const b = T.byText("button", /^Save$/); return b && !b.disabled && b; }, 20000, "the Save button after the unwrap");
    const at = Date.now();
    T.click(btn);
    await T.waitFor(() => !T.byText("button", /^Save$/), 15000, "the unwrap to be saved");
    return at;
  };

  T.generateTexture = async function (imageFile, p) {
    await T.openTool("/workspace/texture");
    const slot = await T.waitFor(() => T.fileInput("image"), 15000, "an empty texture reference slot");
    T.setFile(slot, imageFile);
    await T.waitImageUploaded();
    const lighting = await T.waitFor(() => T.switchFor(/^Remove Lighting$/), 10000, "the Remove Lighting switch");
    await T.setSwitch(lighting, !!p.delight);
    if (T.isOn(lighting) !== !!p.delight) throw new Error("Could not set 'Remove Lighting'.");
    const resName = p.texture_quality === "standard" ? "2K" : "4K";
    const res = await T.waitText("button", resName, 5000, `the ${resName} resolution`);
    if (!T.isOn(res)) T.click(res);
    await T.sleep(300);
    if (!T.isOn(res)) throw new Error(`Could not select ${resName} texture resolution.`);
    const btn = await T.waitFor(() => { const b = T.byText("button", /^Generate Texture\b/); return b && !b.disabled && b; }, 20000, "the Generate Texture button");
    return T.startOperation(btn);
  };

  // ───────────── result ─────────────
  /** Wait for a project detail the page received after `since` (Studio refetches the project after an operation). */
  T.modelUrl = async function (projectId, since, timeoutMs) {
    const end = Date.now() + (timeoutMs || 60000);
    while (Date.now() < end) {
      const d = T.project(projectId);
      if (d && d.model_url && d.seen >= since) return d;
      await T.sleep(1000);
    }
    return null;
  };
})();
