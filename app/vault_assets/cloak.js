// Instant Panic Cloak & visibility/idle auto-cloak controller
export function initCloakController(getCsrfToken, prefs = {}) {
  let cloakOnHide = prefs.cloak_on_hide !== false;
  let idleTimeoutSec = Number(prefs.idle_timeout_sec || 900);
  let lastEscTs = 0;
  let idleTimer = null;
  let cloaking = false;

  async function triggerCloak(reason = "manual") {
    if (cloaking) return;
    cloaking = true;
    try {
      const root = document.getElementById("workspace-root");
      if (root) root.innerHTML = "";
      if ("caches" in window) {
        const keys = await caches.keys();
        await Promise.all(keys.map((k) => caches.delete(k)));
      }
      await fetch("/api/vault/auth/cloak", {
        method: "POST",
        credentials: "same-origin",
        keepalive: true,
        headers: {
          "Content-Type": "application/json",
          "X-CSRF-Token": getCsrfToken(),
        },
        body: JSON.stringify({ reason }),
      });
    } catch (_e) {
      // Proceed with immediate reload regardless of network blip
    }
    window.location.replace("/");
  }

  function resetIdleTimer() {
    if (idleTimer) clearTimeout(idleTimer);
    idleTimer = setTimeout(() => triggerCloak("idle_timeout"), idleTimeoutSec * 1000);
  }

  window.addEventListener("keydown", (ev) => {
    resetIdleTimer();
    if (ev.key === "Escape") {
      const now = Date.now();
      if (now - lastEscTs < 650) {
        ev.preventDefault();
        triggerCloak("double_escape");
      }
      lastEscTs = now;
    } else if (ev.ctrlKey && ev.shiftKey && ev.key.toLowerCase() === "x") {
      ev.preventDefault();
      triggerCloak("hotkey_ctrl_shift_x");
    }
  });

  ["mousemove", "mousedown", "touchstart"].forEach((evt) =>
    window.addEventListener(evt, resetIdleTimer, { passive: true })
  );

  document.addEventListener("visibilitychange", () => {
    if (cloakOnHide && document.visibilityState === "hidden") {
      triggerCloak("tab_hidden");
    }
  });

  const panicBtn = document.getElementById("btn-panic-cloak");
  if (panicBtn) {
    panicBtn.addEventListener("click", () => triggerCloak("panic_button"));
  }

  resetIdleTimer();

  return {
    triggerCloak,
    updatePrefs(nextPrefs) {
      if (typeof nextPrefs.cloak_on_hide === "boolean") cloakOnHide = nextPrefs.cloak_on_hide;
      if (nextPrefs.idle_timeout_sec) {
        idleTimeoutSec = Number(nextPrefs.idle_timeout_sec);
        resetIdleTimer();
      }
    },
  };
}
