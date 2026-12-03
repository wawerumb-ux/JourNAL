// Operational views: Calendar & Web Push, Meta Social Bridge, Dual Health Hub, Security & Passkeys
import { apiFetch, b64uToUint8, bufToB64u, esc, showToast, subscribeWebPush } from "/vault-assets/core.js";
import { enqueueOfflineItem, listQueuedItems } from "/vault-assets/offline_db.js";

export async function renderCalendar(root, ctx) {
  let mode = "month";
  const [eventsData, contentsData, mediaData, docsData] = await Promise.all([
    apiFetch("/api/vault/calendar/events"),
    apiFetch("/api/vault/contents"),
    apiFetch("/api/vault/media"),
    apiFetch("/api/vault/documents"),
  ]);

  root.innerHTML = `
    <div class="grid-2">
      <div class="card">
        <div class="row" style="justify-content:space-between;">
          <h2>PR Calendar &amp; Embargoes</h2>
          <div class="row">
            <button class="btn btn-sm" data-cal-mode="month">Month</button>
            <button class="btn btn-sm" data-cal-mode="week">Week</button>
            <button class="btn btn-sm" data-cal-mode="agenda">Agenda</button>
          </div>
        </div>
        <div class="row" style="margin:10px 0;">
          <button class="btn btn-primary btn-sm" id="btn-enable-push">Enable Web Push Reminders</button>
          <button class="btn btn-sm" id="btn-check-reminders">Check Due Reminders</button>
        </div>
        <div id="cal-surface"></div>
      </div>
      <div class="card">
        <h2>Schedule Event &amp; Link Assets</h2>
        <form id="cal-form">
          <label>Event Title</label>
          <input id="ev-title" required placeholder="Press Briefing: Product Launch" />
          <div class="row">
            <div style="flex:1">
              <label>Category</label>
              <select id="ev-cat">
                <option value="press_conference">Press Conference</option>
                <option value="campaign_launch">Campaign Launch</option>
                <option value="media_interview">Media Interview</option>
                <option value="embargo">Embargo Lift</option>
                <option value="health_routine">Health Routine</option>
              </select>
            </div>
            <div style="flex:1">
              <label>Reminder (min before)</label>
              <input id="ev-rem" type="number" value="15" min="0" />
            </div>
          </div>
          <label>Start Time (ISO / Local)</label>
          <input id="ev-start" type="datetime-local" required />
          <label>Location / Venue</label>
          <input id="ev-loc" placeholder="Hall B / Zoom Press Room" />
          <label>Linked PR Content</label>
          <select id="ev-content">
            <option value="">None</option>
            ${contentsData.items.map(c => `<option value="${c.id}">${esc(c.title)}</option>`).join("")}
          </select>
          <label>Linked Visual Asset</label>
          <select id="ev-media">
            <option value="">None</option>
            ${mediaData.items.map(m => `<option value="${m.id}">${esc(m.title)}</option>`).join("")}
          </select>
          <label>Linked Document</label>
          <select id="ev-doc">
            <option value="">None</option>
            ${docsData.items.map(d => `<option value="${d.id}">${esc(d.title)}</option>`).join("")}
          </select>
          <button type="submit" class="btn btn-primary" style="margin-top:10px;">Create Event</button>
        </form>
      </div>
    </div>
  `;

  function drawCalendar(items) {
    const surface = document.getElementById("cal-surface");
    if (mode === "agenda") {
      surface.innerHTML = `<div class="list">${items.map(e => `
        <div class="list-item">
          <div>
            <strong>${esc(e.title)}</strong>
            <div class="muted">${esc(e.starts_at)} • ${esc(e.location || e.category)}</div>
          </div>
          <button class="btn btn-danger btn-sm" data-del-ev="${e.id}">Delete</button>
        </div>
      `).join("") || '<div class="muted">No events found.</div>'}</div>`;
    } else if (mode === "week") {
      const days = Array.from({ length: 7 }, (_, i) => {
        const d = new Date();
        d.setDate(d.getDate() + i);
        return d.toISOString().slice(0, 10);
      });
      surface.innerHTML = `<div class="cal-grid">${days.map(day => {
        const dayEvs = items.filter(e => e.starts_at.startsWith(day));
        return `<div class="cal-cell"><strong>${day.slice(5)}</strong>${dayEvs.map(e => `<div class="cal-ev">${esc(e.title)}</div>`).join("")}</div>`;
      }).join("")}</div>`;
    } else {
      const now = new Date();
      const y = now.getFullYear(), m = now.getMonth();
      const daysInMonth = new Date(y, m + 1, 0).getDate();
      const cells = [];
      for (let d = 1; d <= daysInMonth; d++) {
        const iso = `${y}-${String(m + 1).padStart(2, "0")}-${String(d).padStart(2, "0")}`;
        const dayEvs = items.filter(e => e.starts_at.startsWith(iso));
        cells.push(`<div class="cal-cell"><strong>${d}</strong>${dayEvs.map(e => `<div class="cal-ev">${esc(e.title)}</div>`).join("")}</div>`);
      }
      surface.innerHTML = `<div class="cal-grid">${cells.join("")}</div>`;
    }
    surface.querySelectorAll("[data-del-ev]").forEach(b => {
      b.addEventListener("click", async () => {
        await apiFetch(`/api/vault/calendar/events/${b.dataset.delEv}`, { method: "DELETE" });
        showToast("Event removed");
        await reloadEvents();
      });
    });
  }

  let currentItems = eventsData.items;
  async function reloadEvents() {
    const res = await apiFetch("/api/vault/calendar/events");
    currentItems = res.items;
    drawCalendar(currentItems);
  }

  root.querySelectorAll("[data-cal-mode]").forEach(b => {
    b.addEventListener("click", () => {
      mode = b.dataset.calMode;
      drawCalendar(currentItems);
    });
  });

  document.getElementById("btn-enable-push").addEventListener("click", async () => {
    try {
      await subscribeWebPush(ctx.authStatus.vapid_public_key);
      showToast("Web Push Enabled", "VAPID subscription saved ($0 native push).");
    } catch (err) {
      showToast("Web Push Notice", err.message);
    }
  });

  document.getElementById("btn-check-reminders").addEventListener("click", async () => {
    const res = await apiFetch("/api/vault/notifications/check", { method: "POST" });
    showToast("Reminder Engine Checked", `Dispatched ${res.dispatched} alerts.`);
  });

  document.getElementById("cal-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const rawDt = document.getElementById("ev-start").value;
    const isoDt = rawDt ? new Date(rawDt).toISOString() : new Date().toISOString();
    await apiFetch("/api/vault/calendar/events", {
      method: "POST",
      body: JSON.stringify({
        title: document.getElementById("ev-title").value,
        category: document.getElementById("ev-cat").value,
        starts_at: isoDt,
        location: document.getElementById("ev-loc").value,
        reminder_minutes: Number(document.getElementById("ev-rem").value || 15),
        linked_content_id: Number(document.getElementById("ev-content").value) || null,
        linked_media_id: Number(document.getElementById("ev-media").value) || null,
        linked_document_id: Number(document.getElementById("ev-doc").value) || null,
      }),
    });
    showToast("Calendar event scheduled");
    ev.target.reset();
    await reloadEvents();
  });

  drawCalendar(currentItems);
}

export async function renderMetaBridge(root) {
  const [status, posts, media] = await Promise.all([
    apiFetch("/api/vault/meta/status"),
    apiFetch("/api/vault/meta/posts"),
    apiFetch("/api/vault/media"),
  ]);

  root.innerHTML = `
    <div class="grid-2">
      <div class="card">
        <h2>Meta Graph API Bridge</h2>
        <p class="muted">Mode: <span class="badge">${esc(status.mode.toUpperCase())}</span> — ${status.configured ? "OAuth App Configured" : "Staging Mode Active (set META_APP_ID & META_APP_SECRET in .env for live OAuth)"}</p>
        ${status.configured ? `<button class="btn btn-primary btn-sm" id="btn-meta-oauth">Connect Facebook / IG via OAuth</button>` : ""}
        <h3 style="margin-top:14px;">Connected Accounts (AES-256-GCM Encrypted)</h3>
        <div class="list" id="meta-conns">
          ${status.connections.map(c => `
            <div class="list-item">
              <div><strong>${esc(c.account_name)}</strong><div class="muted">${esc(c.platform)} • ID ${esc(c.account_id)}</div></div>
              <button class="btn btn-danger btn-sm" data-del-mc="${c.id}">Unlink</button>
            </div>
          `).join("") || '<div class="muted">No Meta accounts connected yet.</div>'}
        </div>
        <h3 style="margin-top:14px;">Manual Encrypted Token Entry ($0 Dev Mode)</h3>
        <form id="meta-manual-form">
          <div class="row">
            <select id="mc-plat" style="width:130px;"><option value="facebook">Facebook</option><option value="instagram">Instagram</option></select>
            <input id="mc-id" placeholder="Page / IG ID" style="flex:1;" required />
          </div>
          <label>Account Name</label>
          <input id="mc-name" placeholder="Official Press Page" required />
          <label>Access Token</label>
          <input id="mc-tok" type="password" placeholder="EAAG..." required />
          <button type="submit" class="btn btn-sm" style="margin-top:8px;">Encrypt &amp; Save Token</button>
        </form>
      </div>
      <div class="card">
        <h2>Compose / Stage Social Post</h2>
        <form id="meta-post-form">
          <label>Target Account</label>
          <select id="mp-conn">
            <option value="">Staging Only (Local Queue)</option>
            ${status.connections.map(c => `<option value="${c.id}">${esc(c.platform)}: ${esc(c.account_name)}</option>`).join("")}
          </select>
          <label>Attach Customized Vault Image</label>
          <select id="mp-media">
            <option value="">Text-Only Post</option>
            ${media.items.map(m => `<option value="${m.id}">${esc(m.title)}</option>`).join("")}
          </select>
          <label>Post Caption</label>
          <textarea id="mp-cap" required placeholder="Write press post caption..."></textarea>
          <label>Optional Schedule Time (UTC/Local)</label>
          <input id="mp-sched" type="datetime-local" />
          <button type="submit" class="btn btn-primary" style="margin-top:10px;">Stage / Schedule Post</button>
        </form>
        <h3 style="margin-top:14px;">Post Queue</h3>
        <div class="list" id="meta-posts-list">
          ${posts.items.map(p => `
            <div class="list-item">
              <div>
                <strong>${esc(p.platform.toUpperCase())}</strong> <span class="badge">${esc(p.status)}</span>
                <div class="muted">${esc(p.caption.slice(0, 100))}</div>
                ${p.last_error ? `<div class="muted" style="color:#f59e0b">${esc(p.last_error)}</div>` : ""}
              </div>
              <div class="row">
                <button class="btn btn-sm" data-pub-post="${p.id}">Publish</button>
                <button class="btn btn-danger btn-sm" data-del-post="${p.id}">Del</button>
              </div>
            </div>
          `).join("") || '<div class="muted">No staged or scheduled posts.</div>'}
        </div>
      </div>
    </div>
  `;

  if (document.getElementById("btn-meta-oauth")) {
    document.getElementById("btn-meta-oauth").addEventListener("click", async () => {
      const res = await apiFetch("/api/vault/meta/oauth/start");
      window.location.href = res.auth_url;
    });
  }

  document.getElementById("meta-manual-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    await apiFetch("/api/vault/meta/connections/manual", {
      method: "POST",
      body: JSON.stringify({
        platform: document.getElementById("mc-plat").value,
        account_id: document.getElementById("mc-id").value,
        account_name: document.getElementById("mc-name").value,
        access_token: document.getElementById("mc-tok").value,
      }),
    });
    showToast("Meta token encrypted & stored");
    await renderMetaBridge(root);
  });

  document.getElementById("meta-post-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const schedRaw = document.getElementById("mp-sched").value;
    await apiFetch("/api/vault/meta/posts", {
      method: "POST",
      body: JSON.stringify({
        connection_id: Number(document.getElementById("mp-conn").value) || null,
        media_id: Number(document.getElementById("mp-media").value) || null,
        caption: document.getElementById("mp-cap").value,
        scheduled_at: schedRaw ? new Date(schedRaw).toISOString() : null,
        status: schedRaw ? "scheduled" : "staged",
      }),
    });
    showToast("Social post saved");
    await renderMetaBridge(root);
  });

  root.querySelectorAll("[data-del-mc]").forEach(b => b.addEventListener("click", async () => {
    await apiFetch(`/api/vault/meta/connections/${b.dataset.delMc}`, { method: "DELETE" });
    await renderMetaBridge(root);
  }));
  root.querySelectorAll("[data-pub-post]").forEach(b => b.addEventListener("click", async () => {
    const res = await apiFetch(`/api/vault/meta/posts/${b.dataset.pubPost}/publish`, { method: "POST" });
    showToast(`Post status: ${res.status}`, res.detail || "");
    await renderMetaBridge(root);
  }));
  root.querySelectorAll("[data-del-post]").forEach(b => b.addEventListener("click", async () => {
    await apiFetch(`/api/vault/meta/posts/${b.dataset.delPost}`, { method: "DELETE" });
    await renderMetaBridge(root);
  }));
}

export async function renderHealthHub(root, ctx) {
  let activeTab = "personal";
  const todayStr = new Date().toISOString().slice(0, 10);

  async function render() {
    root.innerHTML = `
      <div class="tabs">
        <button class="tab-btn ${activeTab === "personal" ? "active" : ""}" id="tab-personal">Tab A: Personal Habits, Meals &amp; Health Tips</button>
        <button class="tab-btn ${activeTab === "system" ? "active" : ""}" id="tab-system">Tab B: System &amp; Vault Diagnostics</button>
      </div>
      <div id="health-tab-body"></div>
    `;
    document.getElementById("tab-personal").addEventListener("click", () => { activeTab = "personal"; render(); });
    document.getElementById("tab-system").addEventListener("click", () => { activeTab = "system"; render(); });

    const body = document.getElementById("health-tab-body");
    if (activeTab === "personal") {
      await renderPersonalTab(body);
    } else {
      await renderSystemTab(body);
    }
  }

  async function renderPersonalTab(body) {
    const [habitsData, mealsData, tipsData] = await Promise.all([
      apiFetch("/api/vault/health/habits?days=7"),
      apiFetch(`/api/vault/health/meals?date=${todayStr}`),
      apiFetch(`/api/vault/health/tips?date=${todayStr}`),
    ]);
    const t = habitsData.today;
    const s = habitsData.streaks;

    body.innerHTML = `
      <div class="grid-4">
        <div class="card"><div class="muted">Water Today</div><div class="kpi">${t.water_ml} / ${t.water_goal_ml} mL</div><div class="muted">Streak: ${s.hydration_streak}d</div></div>
        <div class="card"><div class="muted">Sleep</div><div class="kpi">${t.sleep_hours} h</div><div class="muted">Streak: ${s.sleep_streak}d</div></div>
        <div class="card"><div class="muted">Steps / Movement</div><div class="kpi">${t.steps}</div><div class="muted">Streak: ${s.movement_streak}d</div></div>
        <div class="card"><div class="muted">Screen Breaks</div><div class="kpi">${t.screen_breaks}</div><div class="muted">Stress ${t.stress_level}/5 • Energy ${t.energy_level}/5</div></div>
      </div>

      <div class="grid-2" style="margin-top:14px;">
        <div class="card">
          <h2>Daily Health Habits Check-In</h2>
          <div class="row" style="margin-bottom:10px;">
            <button class="btn btn-ok btn-sm" id="btn-water-250">+250 mL Water</button>
            <button class="btn btn-ok btn-sm" id="btn-water-500">+500 mL Water</button>
            <button class="btn btn-sm" id="btn-sched-health-rem">Schedule Hydration &amp; Meal Reminders</button>
          </div>
          <form id="habit-form">
            <div class="row">
              <div style="flex:1"><label>Sleep Hours</label><input id="h-sleep" type="number" step="0.5" value="${t.sleep_hours}" /></div>
              <div style="flex:1"><label>Steps</label><input id="h-steps" type="number" value="${t.steps}" /></div>
              <div style="flex:1"><label>Screen Breaks</label><input id="h-breaks" type="number" value="${t.screen_breaks}" /></div>
            </div>
            <div class="row">
              <div style="flex:1"><label>Energy (1-5)</label><input id="h-energy" type="number" min="1" max="5" value="${t.energy_level}" /></div>
              <div style="flex:1"><label>Stress (1-5)</label><input id="h-stress" type="number" min="1" max="5" value="${t.stress_level}" /></div>
            </div>
            <label>Daily Wellness Note</label>
            <input id="h-notes" value="${esc(t.notes || "")}" placeholder="How did energy hold up during press blocks?" />
            <button type="submit" class="btn btn-primary" style="margin-top:10px;">Save Today's Habits</button>
          </form>
        </div>

        <div class="card">
          <h2>Organized Meal Tracker &amp; Planner (${todayStr})</h2>
          <form id="meal-form">
            <div class="row">
              <select id="meal-slot" style="width:140px;">
                <option value="breakfast">Breakfast</option>
                <option value="lunch">Lunch</option>
                <option value="dinner">Dinner</option>
                <option value="snack">Field Snack</option>
              </select>
              <select id="meal-status" style="width:120px;">
                <option value="logged">Logged</option>
                <option value="planned">Planned</option>
              </select>
              <input id="meal-title" placeholder="Grilled salmon bowl + greens" style="flex:1;" required />
            </div>
            <label>Balance Tags (comma-separated: Protein, Greens, Complex Carbs, Hydration)</label>
            <input id="meal-tags" placeholder="Protein, Greens" />
            <button type="submit" class="btn btn-primary btn-sm" style="margin-top:8px;">Add Meal Entry</button>
          </form>
          <div class="list" id="meals-list" style="margin-top:12px;">
            ${mealsData.items.map(m => `
              <div class="list-item">
                <div>
                  <strong>[${esc(m.slot.toUpperCase())}] ${esc(m.title)}</strong>
                  <div class="muted">${esc(m.status)} • ${(m.balance_tags || []).map(x => esc(x)).join(", ")}</div>
                </div>
                <button class="btn btn-danger btn-sm" data-del-meal="${m.id}">Del</button>
              </div>
            `).join("") || '<div class="muted">No meals logged or planned for today yet.</div>'}
          </div>
        </div>
      </div>

      <div class="card" style="margin-top:14px;">
        <h2>Contextual Actionable Health Tips Engine</h2>
        <div class="grid-3" style="margin-bottom:14px;">
          ${tipsData.contextual.map(tip => `
            <div class="list-item" style="flex-direction:column;">
              <div class="row" style="justify-content:space-between;width:100%;">
                <span class="badge">${esc(tip.category)}</span>
                <button class="btn btn-sm" data-bm-tip="${tip.id}">${tip.is_bookmarked ? "★ Saved" : "☆ Save"}</button>
              </div>
              <strong style="margin-top:6px;">${esc(tip.title)}</strong>
              <div class="muted" style="margin-top:4px;">${esc(tip.body)}</div>
            </div>
          `).join("")}
        </div>
        <form id="custom-tip-form" class="row">
          <select id="ct-cat" style="width:140px;">
            <option value="hydration">Hydration</option><option value="meal_prep">Meal Prep</option>
            <option value="energy">Energy</option><option value="eye_strain">Eye Strain</option>
            <option value="posture">Posture</option><option value="sleep">Sleep</option>
          </select>
          <input id="ct-title" placeholder="Custom tip title..." style="flex:1;" required />
          <input id="ct-body" placeholder="Actionable advice..." style="flex:2;" required />
          <button type="submit" class="btn btn-sm">Save Custom Tip</button>
        </form>
      </div>
    `;

    document.getElementById("btn-water-250").addEventListener("click", async () => {
      await apiFetch(`/api/vault/health/habits/${todayStr}`, { method: "PUT", body: JSON.stringify({ water_delta_ml: 250 }) });
      await renderPersonalTab(body);
    });
    document.getElementById("btn-water-500").addEventListener("click", async () => {
      await apiFetch(`/api/vault/health/habits/${todayStr}`, { method: "PUT", body: JSON.stringify({ water_delta_ml: 500 }) });
      await renderPersonalTab(body);
    });
    document.getElementById("btn-sched-health-rem").addEventListener("click", async () => {
      const res = await apiFetch("/api/vault/health/habits/schedule-reminders", { method: "POST", body: JSON.stringify({ target_date: todayStr }) });
      showToast("Health reminders scheduled", `${res.created_event_ids.length} alerts added to Calendar.`);
    });
    document.getElementById("habit-form").addEventListener("submit", async (ev) => {
      ev.preventDefault();
      await apiFetch(`/api/vault/health/habits/${todayStr}`, {
        method: "PUT",
        body: JSON.stringify({
          sleep_hours: Number(document.getElementById("h-sleep").value),
          steps: Number(document.getElementById("h-steps").value),
          screen_breaks: Number(document.getElementById("h-breaks").value),
          energy_level: Number(document.getElementById("h-energy").value),
          stress_level: Number(document.getElementById("h-stress").value),
          notes: document.getElementById("h-notes").value,
        }),
      });
      showToast("Daily habits saved");
      await renderPersonalTab(body);
    });

    document.getElementById("meal-form").addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const payload = {
        client_uuid: crypto.randomUUID(),
        meal_date: todayStr,
        slot: document.getElementById("meal-slot").value,
        status: document.getElementById("meal-status").value,
        title: document.getElementById("meal-title").value,
        balance_tags: document.getElementById("meal-tags").value.split(",").map(x => x.trim()).filter(Boolean),
      };
      try {
        await apiFetch("/api/vault/health/meals", { method: "POST", body: JSON.stringify(payload) });
        showToast("Meal saved");
        await renderPersonalTab(body);
      } catch (err) {
        if (err instanceof TypeError || !navigator.onLine) {
          await enqueueOfflineItem("meal", payload);
          await ctx.refreshQueueBadge();
          showToast("Meal queued offline");
        } else {
          showToast("Error saving meal", err.message);
        }
      }
    });

    body.querySelectorAll("[data-del-meal]").forEach(b => b.addEventListener("click", async () => {
      await apiFetch(`/api/vault/health/meals/${b.dataset.delMeal}`, { method: "DELETE" });
      await renderPersonalTab(body);
    }));
    body.querySelectorAll("[data-bm-tip]").forEach(b => b.addEventListener("click", async () => {
      await apiFetch(`/api/vault/health/tips/${b.dataset.bmTip}/bookmark`, { method: "POST" });
      await renderPersonalTab(body);
    }));
    document.getElementById("custom-tip-form").addEventListener("submit", async (ev) => {
      ev.preventDefault();
      await apiFetch("/api/vault/health/tips", {
        method: "POST",
        body: JSON.stringify({
          category: document.getElementById("ct-cat").value,
          title: document.getElementById("ct-title").value,
          body: document.getElementById("ct-body").value,
        }),
      });
      showToast("Custom health tip added");
      await renderPersonalTab(body);
    });
  }

  async function renderSystemTab(body) {
    const [sys, queued] = await Promise.all([
      apiFetch("/api/vault/health/system"),
      listQueuedItems(),
    ]);
    body.innerHTML = `
      <div class="grid-4">
        <div class="card"><div class="muted">Server Uptime</div><div class="kpi">${sys.runtime.uptime_seconds}s</div><div class="muted">CPU ${sys.runtime.cpu_percent}%</div></div>
        <div class="card"><div class="muted">Process RAM (RSS)</div><div class="kpi">${sys.runtime.process_rss_mb} MB</div><div class="muted">System ${sys.runtime.system_memory_percent}%</div></div>
        <div class="card"><div class="muted">SQLite Integrity</div><div class="kpi">${esc(sys.sqlite.integrity_check.toUpperCase())}</div><div class="muted">${Math.round(sys.sqlite.db_size_bytes / 1024)} KB • ${esc(sys.sqlite.journal_mode)}</div></div>
        <div class="card"><div class="muted">Vault Storage</div><div class="kpi">${Math.round(sys.storage.vault_bytes / 1024)} KB</div><div class="muted">Queue: ${queued.length} • Free ${sys.storage.disk_free_gb} GB</div></div>
      </div>
      <div class="grid-2" style="margin-top:14px;">
        <div class="card">
          <h2>Security &amp; Integration Audit</h2>
          <div class="list">
            <div class="list-item"><span>PIN Configured</span><span class="badge">${sys.security.pin_configured ? "YES" : "NO"}</span></div>
            <div class="list-item"><span>WebAuthn Biometrics</span><span class="badge">${sys.security.webauthn_credentials} enrolled</span></div>
            <div class="list-item"><span>Web Push VAPID</span><span class="badge">${sys.security.vapid_ready ? "READY" : "MISSING"} (${sys.security.push_subscriptions} subs)</span></div>
            ${sys.security.meta_connections.map(m => `
              <div class="list-item"><span>Meta ${esc(m.platform)}: ${esc(m.account_name)}</span><span class="badge">${m.expires_in_days ?? "?"}d left</span></div>
            `).join("")}
          </div>
          <a class="btn btn-primary" href="/api/vault/health/backup" style="display:inline-block;margin-top:12px;">Download Full Vault Backup (.zip)</a>
        </div>
        <div class="card">
          <h2>Recent Security Audit Log</h2>
          <div class="list">
            ${sys.security.recent_audit_logs.map(l => `
              <div class="list-item">
                <div><strong>${esc(l.event_type)}</strong><div class="muted">${esc(l.detail)}</div></div>
                <span class="muted">${esc(l.created_at)}</span>
              </div>
            `).join("") || '<div class="muted">No audit events recorded yet.</div>'}
          </div>
        </div>
      </div>
    `;
  }

  await render();
}

export async function renderSecurity(root, ctx) {
  const status = await apiFetch("/api/vault/auth/status");
  root.innerHTML = `
    <div class="grid-2">
      <div class="card">
        <h2>Biometric Passkeys (WebAuthn FIDO2)</h2>
        <p class="muted">Enroll Windows Hello, Touch ID, Android Biometrics, or hardware FIDO2 keys at $0.</p>
        <label>Device Label</label>
        <input id="wa-name" value="PR Officer Passkey" />
        <button class="btn btn-primary" id="btn-enroll-wa" style="margin-top:10px;">Enroll Biometric Passkey</button>
        <div class="list" style="margin-top:12px;">
          ${status.credentials.map(c => `
            <div class="list-item">
              <div><strong>${esc(c.device_name)}</strong><div class="muted">SignCount: ${c.sign_count} • ${esc(c.created_at)}</div></div>
              <button class="btn btn-danger btn-sm" data-del-wa="${c.id}">Revoke</button>
            </div>
          `).join("") || '<div class="muted">No passkeys enrolled yet.</div>'}
        </div>
      </div>
      <div class="card">
        <h2>Auto-Cloak, Watermark &amp; PIN</h2>
        <form id="prefs-form">
          <label class="row"><input type="checkbox" id="pref-hide" style="width:auto;" ${status.owner.cloak_on_hide ? "checked" : ""} /> Auto-Cloak immediately when tab loses visibility</label>
          <label>Idle Timeout (seconds)</label>
          <input id="pref-idle" type="number" min="60" max="7200" value="${status.owner.idle_timeout_sec}" />
          <label>Default PR Watermark</label>
          <input id="pref-wm" value="${esc(status.owner.watermark_text || "AEGIS-PR // OFFICIAL")}" />
          <button type="submit" class="btn btn-primary btn-sm" style="margin-top:10px;">Save Security Preferences</button>
        </form>
        <hr style="border-color:var(--border);margin:16px 0;" />
        <form id="pin-change-form">
          <label>Current PIN</label><input id="cur-pin" type="password" required />
          <label>New PIN (min 6 chars)</label><input id="new-pin" type="password" minlength="6" required />
          <button type="submit" class="btn btn-sm" style="margin-top:10px;">Rotate Vault PIN</button>
        </form>
      </div>
    </div>
  `;

  document.getElementById("btn-enroll-wa").addEventListener("click", async () => {
    try {
      const opts = await apiFetch("/api/vault/auth/webauthn/register/options", { method: "POST" });
      opts.publicKey.challenge = b64uToUint8(opts.publicKey.challenge);
      opts.publicKey.user.id = b64uToUint8(opts.publicKey.user.id);
      if (opts.publicKey.excludeCredentials) {
        opts.publicKey.excludeCredentials = opts.publicKey.excludeCredentials.map(c => ({ ...c, id: b64uToUint8(c.id) }));
      }
      const cred = await navigator.credentials.create({ publicKey: opts.publicKey });
      await apiFetch("/api/vault/auth/webauthn/register/verify", {
        method: "POST",
        body: JSON.stringify({
          device_name: document.getElementById("wa-name").value || "Passkey",
          credential: {
            id: cred.id,
            rawId: bufToB64u(cred.rawId),
            type: cred.type,
            response: {
              attestationObject: bufToB64u(cred.response.attestationObject),
              clientDataJSON: bufToB64u(cred.response.clientDataJSON),
            },
          },
        }),
      });
      showToast("Biometric Passkey enrolled");
      await renderSecurity(root, ctx);
    } catch (err) {
      showToast("Passkey Enrollment Notice", err.message);
    }
  });

  root.querySelectorAll("[data-del-wa]").forEach(b => b.addEventListener("click", async () => {
    await apiFetch(`/api/vault/auth/webauthn/${b.dataset.delWa}`, { method: "DELETE" });
    await renderSecurity(root, ctx);
  }));

  document.getElementById("prefs-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const prefs = {
      cloak_on_hide: document.getElementById("pref-hide").checked,
      idle_timeout_sec: Number(document.getElementById("pref-idle").value),
      watermark_text: document.getElementById("pref-wm").value,
    };
    await apiFetch("/api/vault/auth/preferences", { method: "PATCH", body: JSON.stringify(prefs) });
    ctx.cloakController.updatePrefs(prefs);
    showToast("Security preferences saved");
  });

  document.getElementById("pin-change-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    await apiFetch("/api/vault/auth/pin/update", {
      method: "POST",
      body: JSON.stringify({
        current_pin: document.getElementById("cur-pin").value,
        new_pin: document.getElementById("new-pin").value,
      }),
    });
    showToast("Vault PIN rotated");
    ev.target.reset();
  });
}
