// Main Command Center bootstrapper & router (loaded ONLY inside authenticated session)
import { initCloakController } from "/vault-assets/cloak.js";
import { apiFetch, getCsrfToken, playAlertChime, showToast } from "/vault-assets/core.js";
import { listQueuedItems, removeQueuedItem } from "/vault-assets/offline_db.js";
import { renderCamera, renderContents, renderDocuments, renderMediaStudio, renderOverview } from "/vault-assets/views_pr.js";
import { renderCalendar, renderHealthHub, renderMetaBridge, renderSecurity } from "/vault-assets/views_ops.js";

const VIEW_TITLES = {
  overview: "Command Overview",
  contents: "Press & Copy Studio",
  media: "Image Customizer",
  documents: "Document Vault",
  camera: "Field Camera",
  calendar: "Calendar & Reminders",
  meta: "Meta Social Bridge",
  health: "Dual Health Hub",
  security: "Security & Passkeys",
};

const VIEW_RENDERERS = {
  overview: renderOverview,
  contents: renderContents,
  media: renderMediaStudio,
  documents: renderDocuments,
  camera: renderCamera,
  calendar: renderCalendar,
  meta: renderMetaBridge,
  health: renderHealthHub,
  security: renderSecurity,
};

async function syncOfflineQueue(refreshBadge) {
  const items = await listQueuedItems();
  if (!items.length) return 0;
  let synced = 0;
  for (const entry of items) {
    try {
      if (entry.kind === "moment") {
        await apiFetch("/api/vault/moments", { method: "POST", body: JSON.stringify(entry.payload) });
      } else if (entry.kind === "meal") {
        await apiFetch("/api/vault/health/meals", { method: "POST", body: JSON.stringify(entry.payload) });
      }
      await removeQueuedItem(entry.client_uuid);
      synced++;
    } catch (_e) {
      break;
    }
  }
  await refreshBadge();
  if (synced > 0) showToast("Offline Sync Complete", `Synced ${synced} queued item(s) to vault.`);
  return synced;
}

async function handleMetaOAuthHash() {
  const hash = window.location.hash || "";
  if (!hash.includes("meta_code=")) return;
  const params = new URLSearchParams(hash.slice(1));
  const code = params.get("meta_code");
  const state = params.get("meta_state");
  history.replaceState(null, "", "/");
  if (code && state) {
    try {
      await apiFetch("/api/vault/meta/oauth/exchange", {
        method: "POST",
        body: JSON.stringify({ code, state }),
      });
      showToast("Meta OAuth Connected", "Encrypted Page/IG tokens stored.");
    } catch (err) {
      showToast("Meta OAuth Error", err.message);
    }
  }
}

async function boot() {
  const authStatus = await apiFetch("/api/vault/auth/status");
  const cloakController = initCloakController(getCsrfToken, {
    cloak_on_hide: Boolean(authStatus.owner?.cloak_on_hide),
    idle_timeout_sec: authStatus.owner?.idle_timeout_sec || 900,
  });

  if ("serviceWorker" in navigator) {
    navigator.serviceWorker.register("/vault-assets/sw.js", { scope: "/vault-assets/" }).catch(() => {});
  }

  async function refreshQueueBadge() {
    const q = await listQueuedItems();
    const pill = document.getElementById("queue-pill");
    if (pill) pill.textContent = `Queue: ${q.length}`;
    const net = document.getElementById("net-pill");
    if (net) {
      net.textContent = navigator.onLine ? "Online" : "Offline";
      net.className = "pill " + (navigator.onLine ? "ok" : "warn");
    }
  }

  const ctx = { authStatus, cloakController, refreshQueueBadge };
  let activeView = "overview";

  async function navigate(view) {
    activeView = view;
    document.querySelectorAll(".nav-btn").forEach(b => b.classList.toggle("active", b.dataset.view === view));
    document.getElementById("view-title").textContent = VIEW_TITLES[view] || "AEGIS-PR";
    const root = document.getElementById("workspace-root");
    root.innerHTML = '<div class="muted">Loading module...</div>';
    try {
      await VIEW_RENDERERS[view](root, ctx);
    } catch (err) {
      root.innerHTML = `<div class="card"><strong>Error:</strong> ${err.message}</div>`;
    }
  }

  document.querySelectorAll(".nav-btn").forEach(btn => {
    btn.addEventListener("click", () => navigate(btn.dataset.view));
  });

  document.getElementById("btn-sync-queue").addEventListener("click", () => syncOfflineQueue(refreshQueueBadge));
  window.addEventListener("online", () => { refreshQueueBadge(); syncOfflineQueue(refreshQueueBadge); });
  window.addEventListener("offline", refreshQueueBadge);

  // SSE Reminder Notifications
  try {
    const notifs = await apiFetch("/api/vault/notifications");
    const unread = (notifs.items || []).filter(n => !n.is_read).length;
    document.getElementById("notif-count").textContent = String(unread);
    const sse = new EventSource("/api/vault/notifications/stream", { withCredentials: true });
    sse.onmessage = (ev) => {
      try {
        const msg = JSON.parse(ev.data);
        playAlertChime();
        showToast(msg.title, msg.body);
        const c = document.getElementById("notif-count");
        c.textContent = String(Number(c.textContent || 0) + 1);
      } catch (_e) {}
    };
  } catch (_e) {}

  document.getElementById("btn-notif-bell").addEventListener("click", async () => {
    const res = await apiFetch("/api/vault/notifications");
    const items = res.items || [];
    if (!items.length) return showToast("No alerts yet");
    for (const n of items.slice(0, 3)) {
      showToast(n.title, n.body);
      if (!n.is_read) await apiFetch(`/api/vault/notifications/${n.id}/read`, { method: "POST" });
    }
    document.getElementById("notif-count").textContent = "0";
  });

  await handleMetaOAuthHash();
  await refreshQueueBadge();
  await syncOfflineQueue(refreshQueueBadge);
  await navigate("overview");
  document.body.dataset.aegisReady = "1";
}

boot();
