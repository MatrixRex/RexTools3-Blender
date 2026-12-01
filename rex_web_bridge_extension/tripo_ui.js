/**
 * RexTools3 Tripo UI - content script. DOM helpers that drive Tripo Studio like a user would:
 * find controls by visible text, click, flip switches, fill number boxes and hand files to file inputs.
 * Studio is a Vue/Reka UI app with almost no aria-labels, so controls are located by their text.
 */
(function () {
  const T = (window.RexTripo = window.RexTripo || {});

  // ───────────── timing: a Worker ticker keeps running while the tab is hidden ─────────────
  const TICK_MS = 250;
  const waiters = [];

  function onTick() {
    const now = Date.now();
    for (let i = waiters.length - 1; i >= 0; i--) {
      if (now >= waiters[i].at) waiters.splice(i, 1)[0].resolve();
    }
  }

  (function startTicker() {
    let fellBack = false;
    const fallback = () => { if (!fellBack) { fellBack = true; setInterval(onTick, TICK_MS); } };
    try {
      const blob = new Blob([`setInterval(()=>postMessage(0),${TICK_MS})`], { type: "text/javascript" });
      const w = new Worker(URL.createObjectURL(blob));
      w.onmessage = onTick;
      w.onerror = fallback;
    } catch (e) {
      fallback();
    }
    document.addEventListener("visibilitychange", onTick);
  })();

  T.sleep = (ms) => new Promise((resolve) => waiters.push({ at: Date.now() + Math.max(0, ms || 0), resolve }));

  // ───────────── finding things ─────────────
  const isVisible = (el) => !!el && !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length);
  T.isVisible = isVisible;
  const textOf = (el) => (el.innerText || el.textContent || "").trim().replace(/\s+/g, " ");
  const matches = (text, pattern) => (pattern instanceof RegExp ? pattern.test(text) : text === pattern);

  /** First visible element matching `selector` whose text matches `pattern` (string = exact, RegExp = test). */
  T.byText = function (selector, pattern, root) {
    const hits = Array.from((root || document).querySelectorAll(selector))
      .filter((el) => isVisible(el) && matches(textOf(el), pattern));
    // Deepest match wins: a wrapper <div> holding only the same text would otherwise be picked over its <p>.
    return hits.find((el) => !hits.some((o) => o !== el && el.contains(o))) || null;
  };

  /** Smallest ancestor of `el` that also contains something matching `descendantSelector`. */
  T.ancestorWith = function (el, descendantSelector) {
    for (let n = el && el.parentElement; n; n = n.parentElement) {
      if (n.querySelector(descendantSelector)) return n;
    }
    return null;
  };

  T.fileInput = (kind) => {
    const accept = kind === "model" ? "fbx" : "image/";
    return Array.from(document.querySelectorAll('input[type="file"]')).find((i) => (i.accept || "").includes(accept)) || null;
  };

  // ───────────── waiting ─────────────
  T.waitFor = async function (probe, timeoutMs, what) {
    const end = Date.now() + (timeoutMs || 15000);
    for (;;) {
      let value = null;
      try { value = probe(); } catch (e) { /* not ready yet */ }
      if (value) return value;
      if (Date.now() > end) throw new Error(`Tripo Studio: timed out waiting for ${what || "the page"}.`);
      await T.sleep(250);
    }
  };

  T.waitText = (selector, pattern, timeoutMs, what, root) =>
    T.waitFor(() => T.byText(selector, pattern, root), timeoutMs, what || `'${pattern}'`);

  // ───────────── acting ─────────────
  /** A full pointer click; Reka UI popovers/selects open on pointerdown, plain buttons on click. */
  T.click = function (el) {
    if (!el) throw new Error("Tripo Studio: control not found.");
    const r = el.getBoundingClientRect();
    const x = r.x + r.width / 2;
    const y = r.y + r.height / 2;
    // Like a real click, hit the innermost element under the pointer: some handlers sit on a child of the button.
    const hit = document.elementFromPoint(x, y);
    const target = hit && el.contains(hit) ? hit : el;
    const opts = { bubbles: true, cancelable: true, composed: true, clientX: x, clientY: y, button: 0, pointerType: "mouse", isPrimary: true };
    // Select/menu items only react once the pointer has "moved onto" them.
    target.dispatchEvent(new PointerEvent("pointermove", opts));
    target.dispatchEvent(new MouseEvent("mousemove", opts));
    target.dispatchEvent(new PointerEvent("pointerdown", opts));
    target.dispatchEvent(new MouseEvent("mousedown", opts));
    target.dispatchEvent(new PointerEvent("pointerup", opts));
    target.dispatchEvent(new MouseEvent("mouseup", opts));
    target.dispatchEvent(new MouseEvent("click", opts));
  };

  T.isOn = (el) => el.getAttribute("aria-checked") === "true" || el.getAttribute("data-state") === "checked" || el.getAttribute("data-state") === "on";

  T.setSwitch = async function (el, wanted) {
    if (!el) throw new Error("Tripo Studio: switch not found.");
    if (T.isOn(el) !== !!wanted) {
      T.click(el);
      await T.sleep(300);
    }
  };

  /** The switch that sits in the same row as a label (e.g. "Remove Lighting"). */
  T.switchFor = function (labelPattern, root) {
    const label = T.byText("span,div,p,label", labelPattern, root);
    const row = label && T.ancestorWith(label, '[role="switch"]');
    return row ? row.querySelector('[role="switch"]') : null;
  };

  /** Type a value into a number box. Studio only commits it on blur, and a background tab never really
   *  focuses/blurs, so the blur/focusout events are dispatched by hand. */
  T.setNumber = async function (input, value) {
    if (!input) throw new Error("Tripo Studio: number box not found.");
    const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set;
    input.focus();
    setter.call(input, String(value));
    input.dispatchEvent(new InputEvent("input", { bubbles: true, inputType: "insertText", data: String(value) }));
    input.dispatchEvent(new FocusEvent("blur"));
    input.dispatchEvent(new FocusEvent("focusout", { bubbles: true }));
    input.dispatchEvent(new Event("change", { bubbles: true }));
    await T.sleep(400);
  };

  T.setFile = function (input, file) {
    if (!input) throw new Error("Tripo Studio: file input not found.");
    const dt = new DataTransfer();
    dt.items.add(file);
    input.files = dt.files;
    input.dispatchEvent(new Event("input", { bubbles: true }));
    input.dispatchEvent(new Event("change", { bubbles: true }));
  };

  /** SPA navigation through the left tool bar (keeps the open model), e.g. "/workspace/smart-uv". */
  T.openTool = async function (path) {
    const link = await T.waitFor(() => document.querySelector(`a[href="${path}"],a[href^="${path}/"]`), 10000, `tool link ${path}`);
    T.click(link);
    await T.waitFor(() => location.pathname.startsWith(path), 10000, `page ${path}`);
    await T.sleep(800);
  };

  /** Close a settings popover by pressing its trigger row again (Studio's popovers ignore Escape). */
  T.togglePanelClosed = async function (trigger, isOpen) {
    if (!isOpen()) return;
    T.click(trigger);
    await T.waitFor(() => !isOpen(), 5000, "the settings popover to close");
    await T.sleep(300);
  };

  T.credits = function () {
    const btn = T.byText("button", /^(Upgrade|Top Up|Buy Credits|Subscribe)$/i);
    const pill = btn && btn.parentElement;
    const m = pill && textOf(pill).match(/(\d[\d,]*)/);
    if (m) return parseInt(m[1].replace(/,/g, ""), 10);
    return typeof T.netCredits === "function" ? T.netCredits() : -1;
  };

  T.loggedIn = () => {
    if (T.credits() >= 0) return true;
    if (typeof T.netLoggedIn === "function" && T.netLoggedIn()) return true;
    return (
      location.pathname.startsWith("/workspace") &&
      !!document.querySelector('a[href^="/workspace/"]') &&
      !T.byText("button,a", /^(Log\s*in|Sign\s*in)$/i)
    );
  };
})();
