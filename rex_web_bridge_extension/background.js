/**
 * RexTools3 AI 3D Web Bridge - Background Service Worker
 * Manages tab switching, window focusing, bridge status monitoring,
 * and live extension icon status dot (Green = Connected, Red = Disconnected).
 */

const BRIDGE_PORT = 28394;
const BRIDGE_BASE_URL = `http://127.0.0.1:${BRIDGE_PORT}`;
const POLL_INTERVAL = 1000;

let lastProcessedTimestamp = 0;
let isPolling = false;
let currentConnectedState = null;

console.log("[RexTools3 Background] Service Worker started.");

/**
 * Updates the extension icon status dot in the Chrome toolbar.
 * Shows a green dot on successful bridge connection, or red if disconnected.
 */
function updateExtensionStatusIcon(connected) {
  if (currentConnectedState === connected) return;
  currentConnectedState = connected;

  const color = connected ? "#00E676" : "#FF3B30";
  chrome.action.setBadgeBackgroundColor({ color: color });
  chrome.action.setBadgeText({ text: "●" });
  if (chrome.action.setBadgeTextColor) {
    try {
      chrome.action.setBadgeTextColor({ color: "#FFFFFF" });
    } catch (e) {}
  }
  chrome.action.setTitle({
    title: connected
      ? "RexTools3 AI Web Bridge: Connected (Blender active)"
      : "RexTools3 AI Web Bridge: Disconnected (Blender offline)"
  });
}

// Initial state until first poll completes
updateExtensionStatusIcon(false);

let lastRunnerTabOpen = 0;
let lastTripoPing = 0;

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

chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  if (!msg || !msg.type) return false;

  if (msg.type === "REX_BRIDGE_JSON") {
    const method = msg.method || "GET";
    const headers = { "X-Rex-Bridge": "1" };
    if (msg.body !== undefined && msg.body !== null) {
      headers["Content-Type"] = "application/json";
    }
    fetch(`${BRIDGE_BASE_URL}${msg.path}`, {
      method,
      headers,
      body: msg.body !== undefined && msg.body !== null ? JSON.stringify(msg.body) : undefined,
    })
      .then(async (res) => {
        let json = null;
        if (res.status !== 204) {
          try { json = await res.json(); } catch (e) {}
        }
        sendResponse({ ok: res.ok, status: res.status, json });
      })
      .catch((err) => {
        sendResponse({ ok: false, status: 0, error: err && err.message ? err.message : String(err) });
      });
    return true;
  }

  if (msg.type === "REX_BRIDGE_GET_FILE") {
    fetch(`${BRIDGE_BASE_URL}${msg.path}`, {
      method: "GET",
      headers: { "X-Rex-Bridge": "1" },
    })
      .then(async (res) => {
        if (!res.ok) {
          sendResponse({ ok: false, status: res.status });
          return;
        }
        const buf = await res.arrayBuffer();
        sendResponse({ ok: true, status: res.status, base64: bufferToBase64(buf) });
      })
      .catch((err) => {
        sendResponse({ ok: false, status: 0, error: err && err.message ? err.message : String(err) });
      });
    return true;
  }

  if (msg.type === "REX_BRIDGE_POST_FILE") {
    try {
      const bytes = base64ToUint8Array(msg.base64 || "");
      fetch(`${BRIDGE_BASE_URL}${msg.path}`, {
        method: "POST",
        headers: {
          "X-Rex-Bridge": "1",
          "Content-Type": "application/octet-stream",
        },
        body: bytes,
      })
        .then((res) => sendResponse({ ok: res.ok, status: res.status }))
        .catch((err) => {
          sendResponse({ ok: false, status: 0, error: err && err.message ? err.message : String(err) });
        });
    } catch (err) {
      sendResponse({ ok: false, status: 0, error: err && err.message ? err.message : String(err) });
    }
    return true;
  }

  return false;
});

async function pingTripoTabs(forceWake) {
  const now = Date.now();
  if (!forceWake && now - lastTripoPing < 3000) return;
  if (forceWake && now - lastTripoPing < 1000) return;
  lastTripoPing = now;

  const tabs = await chrome.tabs.query({ url: "*://studio.tripo3d.ai/*" });
  if (tabs.length === 0) {
    if (forceWake && now - lastRunnerTabOpen >= 20000) {
      lastRunnerTabOpen = now;
      console.log("[RexTools3 Background] Opening Tripo Studio tab for queued job...");
      await chrome.tabs.create({ url: "https://studio.tripo3d.ai", active: false });
    }
    return;
  }

  let anyResponded = false;
  await Promise.all(
    tabs.map(async (tab) => {
      if (tab.discarded) return;
      try {
        const res = await chrome.tabs.sendMessage(tab.id, { type: "REX_TRIPO_PING" });
        if (res && res.ok) anyResponded = true;
      } catch (e) {
        // Content script may be stale (before extension reload) or tab still loading
      }
    })
  );

  if (forceWake && !anyResponded && now - lastRunnerTabOpen >= 20000) {
    lastRunnerTabOpen = now;
    console.log("[RexTools3 Background] Reloading unresponsive/discarded Tripo Studio tab for queued job...");
    try {
      await chrome.tabs.reload(tabs[0].id);
    } catch (e) {}
  }
}

async function checkBridgeStatus() {
  if (isPolling) return;
  isPolling = true;

  try {
    const controller = new AbortController();
    const timeoutId = setTimeout(() => controller.abort(), 800);
    const res = await fetch(`${BRIDGE_BASE_URL}/status`, { signal: controller.signal });
    clearTimeout(timeoutId);

    if (!res.ok) throw new Error("Offline");
    const status = await res.json();

    // Successful ping: show green dot on extension icon
    updateExtensionStatusIcon(true);

    // Wake or ping Tripo Studio tabs when runner isn't ready (or when a job is queued).
    if (!status.runner_ready || status.pending_jobs > 0) {
      await pingTripoTabs(status.pending_jobs > 0);
    }

    if (
      status.active &&
      status.timestamp > lastProcessedTimestamp &&
      !status.ack_received
    ) {
      lastProcessedTimestamp = status.timestamp;
      const targetService = (status.service || "meshy").toLowerCase();
      console.log(`[RexTools3 Background] New export detected: '${status.model_name}' for target '${targetService}'`);

      const urlPattern = targetService === "meshy" ? "*://*.meshy.ai/*" : "*://*.tripo3d.ai/*";
      const fallbackUrl = targetService === "meshy" ? "https://www.meshy.ai/workspace" : "https://studio.tripo3d.ai";

      // 1. Query existing tabs strictly matching the TARGET SERVICE
      const tabs = await chrome.tabs.query({ url: urlPattern });

      if (tabs.length > 0) {
        // Target tab found! Focus existing window and tab instead of opening a new one
        const targetTab = tabs[0];
        console.log(`[RexTools3 Background] Found existing ${targetService} tab ${targetTab.id}. Bringing to front...`);

        try {
          await chrome.windows.update(targetTab.windowId, { focused: true });
        } catch (e) {
          console.warn("[RexTools3 Background] Could not focus window:", e);
        }

        try {
          await chrome.tabs.update(targetTab.id, { active: true });
        } catch (e) {
          console.warn("[RexTools3 Background] Could not activate tab:", e);
        }

        // Notify only the target tab's content script to trigger injection
        setTimeout(() => {
          chrome.tabs.sendMessage(targetTab.id, {
            type: "REXTOOLS_INJECT_MODEL",
            status: status,
          }).catch(() => {
            // Content script polling will also pick it up safely
          });
        }, 350);

      } else {
        // No existing tab found for this service - open a single new tab
        console.log(`[RexTools3 Background] No existing ${targetService} tab found. Opening: ${fallbackUrl}`);
        await chrome.tabs.create({ url: fallbackUrl, active: true });
      }
    }
  } catch (e) {
    // Offline or unreachable: show red dot on extension icon
    updateExtensionStatusIcon(false);
  } finally {
    isPolling = false;
  }
}

// Poll bridge server periodically
setInterval(checkBridgeStatus, POLL_INTERVAL);
checkBridgeStatus();
