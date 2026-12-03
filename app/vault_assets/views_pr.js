// PR Workspace views: Overview, Contents Studio, Image Customizer, Documents & Field Camera
import { apiFetch, esc, showToast } from "/vault-assets/core.js";
import { enqueueOfflineItem, listQueuedItems } from "/vault-assets/offline_db.js";

export async function renderOverview(root, ctx) {
  const [sys, contents, events, habits] = await Promise.all([
    apiFetch("/api/vault/health/system"),
    apiFetch("/api/vault/contents"),
    apiFetch("/api/vault/calendar/events"),
    apiFetch("/api/vault/health/habits?days=7"),
  ]);
  const queued = await listQueuedItems();
  const c = sys.storage.counts;
  const todayHabit = habits.today || {};

  root.innerHTML = `
    <div class="grid-4">
      <div class="card"><div class="muted">PR Contents</div><div class="kpi">${c.contents}</div></div>
      <div class="card"><div class="muted">Media &amp; Docs</div><div class="kpi">${c.media_assets + c.documents}</div></div>
      <div class="card"><div class="muted">Scheduled Events</div><div class="kpi">${c.calendar_events}</div></div>
      <div class="card"><div class="muted">Hydration Today</div><div class="kpi">${todayHabit.water_ml || 0} mL</div></div>
    </div>
    <div class="grid-2">
      <div class="card">
        <h2>Recent PR Drafts &amp; Releases</h2>
        <div class="list">
          ${(contents.items || []).slice(0, 5).map(i => `
            <div class="list-item">
              <div><strong>${esc(i.title)}</strong><div class="muted">${esc(i.category)} • v${i.version}</div></div>
              <span class="badge">${esc(i.status)}</span>
            </div>
          `).join("") || '<div class="muted">No PR items yet. Create your first press release in Press &amp; Copy Studio.</div>'}
        </div>
      </div>
      <div class="card">
        <h2>Upcoming Calendar &amp; Field Ops</h2>
        <div class="list">
          ${(events.items || []).slice(0, 5).map(e => `
            <div class="list-item">
              <div><strong>${esc(e.title)}</strong><div class="muted">${esc(e.starts_at)} • ${esc(e.location || e.category)}</div></div>
              <span class="badge">${esc(e.category)}</span>
            </div>
          `).join("") || '<div class="muted">No upcoming events scheduled.</div>'}
        </div>
        <div class="muted" style="margin-top:12px;">Offline Sync Queue: <strong>${queued.length}</strong> pending items • SQLite Integrity: <strong>${esc(sys.sqlite.integrity_check)}</strong></div>
      </div>
    </div>
  `;
}

export async function renderContents(root) {
  const [tplData, listData] = await Promise.all([
    apiFetch("/api/vault/contents/templates"),
    apiFetch("/api/vault/contents"),
  ]);
  let selectedId = null;

  root.innerHTML = `
    <div class="grid-2">
      <div class="card">
        <div class="row" style="justify-content:space-between;">
          <h2>PR Content Library</h2>
          <button class="btn btn-primary btn-sm" id="btn-new-content">+ New Draft</button>
        </div>
        <div class="row" style="margin:10px 0;">
          <input id="content-search" placeholder="Search title, body, tags..." style="flex:1;" />
          <select id="content-status-filter" style="width:130px;">
            <option value="">All Status</option>
            <option>Draft</option><option>Approved</option><option>Published</option><option>Archived</option>
          </select>
        </div>
        <div class="list" id="contents-list"></div>
      </div>
      <div class="card">
        <h2 id="editor-heading">Compose Press Release / Copy</h2>
        <label>Load PR Template</label>
        <div class="row">
          <select id="tpl-select" style="flex:1;">
            <option value="">-- Choose template --</option>
            ${tplData.templates.map(t => `<option value="${esc(t.id)}">${esc(t.name)}</option>`).join("")}
          </select>
          <button class="btn btn-sm" id="btn-apply-tpl">Apply</button>
        </div>
        <label>Title</label>
        <input id="c-title" placeholder="FOR IMMEDIATE RELEASE: ..." />
        <div class="row">
          <div style="flex:1">
            <label>Category</label>
            <select id="c-cat">
              <option value="press_release">Press Release</option>
              <option value="media_advisory">Media Advisory</option>
              <option value="crisis_statement">Crisis Statement</option>
              <option value="social_copy">Social Copy</option>
              <option value="briefing">Briefing</option>
            </select>
          </div>
          <div style="flex:1">
            <label>Status</label>
            <select id="c-status">
              <option>Draft</option><option>Approved</option><option>Published</option><option>Archived</option>
            </select>
          </div>
        </div>
        <label>Tags (comma-separated)</label>
        <input id="c-tags" placeholder="launch, keynote, embargo" />
        <label>Markdown Body</label>
        <textarea id="c-body" style="min-height:170px;"></textarea>
        <div class="row" style="margin-top:10px;">
          <button class="btn btn-primary" id="btn-save-content">Save &amp; Snapshot</button>
          <button class="btn btn-danger btn-sm" id="btn-del-content" style="display:none;">Delete</button>
        </div>
        <label style="margin-top:14px;">Sanitized HTML Preview &amp; Version History</label>
        <div class="preview-box" id="c-preview"><span class="muted">Save or select an item to view rendered preview.</span></div>
        <div class="list" id="c-versions" style="margin-top:10px;"></div>
      </div>
    </div>
  `;

  async function refreshList() {
    const q = document.getElementById("content-search").value;
    const st = document.getElementById("content-status-filter").value;
    const params = new URLSearchParams();
    if (q) params.set("q", q);
    if (st) params.set("status", st);
    const data = await apiFetch(`/api/vault/contents?${params.toString()}`);
    const listEl = document.getElementById("contents-list");
    listEl.innerHTML = data.items.map(item => `
      <div class="list-item">
        <div>
          <strong>${esc(item.title)}</strong>
          <div class="muted">${esc(item.category)} • v${item.version} • ${item.tags.map(t => "#" + esc(t)).join(" ")}</div>
        </div>
        <div class="row">
          <span class="badge">${esc(item.status)}</span>
          <button class="btn btn-sm" data-edit-id="${item.id}">Edit</button>
        </div>
      </div>
    `).join("") || '<div class="muted">No matching items.</div>';

    listEl.querySelectorAll("[data-edit-id]").forEach(btn => {
      btn.addEventListener("click", () => {
        const found = data.items.find(x => x.id === Number(btn.dataset.editId));
        if (found) loadItem(found);
      });
    });
  }

  async function loadItem(item) {
    selectedId = item.id;
    document.getElementById("editor-heading").textContent = `Editing #${item.id} (v${item.version})`;
    document.getElementById("c-title").value = item.title;
    document.getElementById("c-cat").value = item.category;
    document.getElementById("c-status").value = item.status;
    document.getElementById("c-tags").value = (item.tags || []).join(", ");
    document.getElementById("c-body").value = item.body_markdown;
    document.getElementById("c-preview").innerHTML = item.body_html || "";
    document.getElementById("btn-del-content").style.display = "inline-block";

    const vData = await apiFetch(`/api/vault/contents/${item.id}/versions`);
    const vEl = document.getElementById("c-versions");
    vEl.innerHTML = vData.versions.slice(0, 5).map(v => `
      <div class="list-item">
        <span class="muted">v${v.version} (${esc(v.status)}) — ${esc(v.created_at)}</span>
        <button class="btn btn-sm" data-restore-v="${v.id}">Restore</button>
      </div>
    `).join("");
    vEl.querySelectorAll("[data-restore-v]").forEach(b => {
      b.addEventListener("click", async () => {
        const res = await apiFetch(`/api/vault/contents/${item.id}/restore/${b.dataset.restoreV}`, { method: "POST" });
        showToast("Version restored");
        await loadItem(res.item);
        await refreshList();
      });
    });
  }

  document.getElementById("btn-new-content").addEventListener("click", () => {
    selectedId = null;
    document.getElementById("editor-heading").textContent = "New PR Content";
    document.getElementById("c-title").value = "";
    document.getElementById("c-tags").value = "";
    document.getElementById("c-body").value = "";
    document.getElementById("c-preview").innerHTML = "";
    document.getElementById("c-versions").innerHTML = "";
    document.getElementById("btn-del-content").style.display = "none";
  });

  document.getElementById("btn-apply-tpl").addEventListener("click", () => {
    const id = document.getElementById("tpl-select").value;
    const tpl = tplData.templates.find(t => t.id === id);
    if (!tpl) return;
    document.getElementById("c-title").value = tpl.title;
    document.getElementById("c-cat").value = tpl.category;
    document.getElementById("c-body").value = tpl.body_markdown;
  });

  document.getElementById("btn-save-content").addEventListener("click", async () => {
    const payload = {
      title: document.getElementById("c-title").value,
      category: document.getElementById("c-cat").value,
      status: document.getElementById("c-status").value,
      tags: document.getElementById("c-tags").value.split(",").map(s => s.trim()).filter(Boolean),
      body_markdown: document.getElementById("c-body").value,
    };
    const res = selectedId
      ? await apiFetch(`/api/vault/contents/${selectedId}`, { method: "PUT", body: JSON.stringify(payload) })
      : await apiFetch("/api/vault/contents", { method: "POST", body: JSON.stringify(payload) });
    showToast("PR Content saved", res.item.title);
    await loadItem(res.item);
    await refreshList();
  });

  document.getElementById("btn-del-content").addEventListener("click", async () => {
    if (!selectedId) return;
    await apiFetch(`/api/vault/contents/${selectedId}`, { method: "DELETE" });
    showToast("Content deleted");
    document.getElementById("btn-new-content").click();
    await refreshList();
  });

  document.getElementById("content-search").addEventListener("input", refreshList);
  document.getElementById("content-status-filter").addEventListener("change", refreshList);
  await refreshList();
}

export async function renderMediaStudio(root) {
  let activeMedia = null;
  let loadedImg = null;

  root.innerHTML = `
    <div class="grid-2">
      <div class="card">
        <h2>Private Media Vault</h2>
        <form id="media-upload-form">
          <label>Upload Image (PNG / JPEG / WEBP — EXIF Auto-Stripped)</label>
          <input type="file" id="m-file" accept="image/png,image/jpeg,image/webp" required />
          <label>Asset Title</label>
          <input id="m-title" placeholder="Keynote Stage Photo" />
          <label>Alt-Text</label>
          <input id="m-alt" placeholder="Accessible description" />
          <label>Caption</label>
          <input id="m-caption" placeholder="Draft social or press caption" />
          <button type="submit" class="btn btn-primary" style="margin-top:10px;">Upload to Vault</button>
        </form>
        <div class="list" id="media-list" style="margin-top:14px;"></div>
      </div>
      <div class="card">
        <h2>Canvas &amp; Pillow Image Customizer</h2>
        <canvas id="studio-canvas" width="480" height="300"></canvas>
        <div class="row" style="margin-top:10px;">
          <div style="flex:1">
            <label>Aspect Preset</label>
            <select id="t-ratio">
              <option value="free">Original / Free</option>
              <option value="1:1">1:1 (Square)</option>
              <option value="4:5">4:5 (IG Portrait)</option>
              <option value="16:9">16:9 (Press Wide)</option>
            </select>
          </div>
          <div style="flex:1">
            <label>Brightness (<span id="lbl-bright">1.0</span>)</label>
            <input type="range" id="t-bright" min="0.4" max="1.8" step="0.05" value="1.0" />
          </div>
          <div style="flex:1">
            <label>Contrast (<span id="lbl-contrast">1.0</span>)</label>
            <input type="range" id="t-contrast" min="0.4" max="1.8" step="0.05" value="1.0" />
          </div>
        </div>
        <label class="row" style="margin-top:8px;">
          <input type="checkbox" id="t-wm" style="width:auto;" /> Apply PR Watermark Overlay
        </label>
        <input id="t-wm-text" placeholder="AEGIS-PR // OFFICIAL" />
        <div class="row" style="margin-top:10px;">
          <button class="btn btn-primary" id="btn-apply-transform">Render &amp; Save Edited Asset</button>
          <button class="btn btn-danger btn-sm" id="btn-del-media" style="display:none;">Delete</button>
        </div>
      </div>
    </div>
  `;

  function drawCanvasPreview() {
    const canvas = document.getElementById("studio-canvas");
    const ctx = canvas.getContext("2d");
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    if (!loadedImg) {
      ctx.fillStyle = "#0f172a";
      ctx.fillRect(0, 0, canvas.width, canvas.height);
      ctx.fillStyle = "#94a3b8";
      ctx.fillText("Select or upload a vault image to customize.", 20, 40);
      return;
    }
    const b = document.getElementById("t-bright").value;
    const c = document.getElementById("t-contrast").value;
    ctx.save();
    ctx.filter = `brightness(${b}) contrast(${c})`;
    const scale = Math.min(canvas.width / loadedImg.width, canvas.height / loadedImg.height);
    const dw = loadedImg.width * scale;
    const dh = loadedImg.height * scale;
    const dx = (canvas.width - dw) / 2;
    const dy = (canvas.height - dh) / 2;
    ctx.drawImage(loadedImg, dx, dy, dw, dh);
    ctx.restore();
    if (document.getElementById("t-wm").checked) {
      const txt = document.getElementById("t-wm-text").value || "AEGIS-PR // OFFICIAL";
      ctx.fillStyle = "rgba(15,23,42,0.8)";
      ctx.fillRect(canvas.width - 180, canvas.height - 34, 168, 24);
      ctx.fillStyle = "#f8fafc";
      ctx.font = "12px sans-serif";
      ctx.fillText(txt.slice(0, 24), canvas.width - 172, canvas.height - 18);
    }
  }

  async function refreshMedia() {
    const data = await apiFetch("/api/vault/media");
    const el = document.getElementById("media-list");
    el.innerHTML = data.items.map(m => `
      <div class="list-item">
        <div>
          <strong>${esc(m.title)}</strong>
          <div class="muted">${m.width}×${m.height} • ${Math.round(m.size_bytes / 1024)} KB • ${esc(m.source_type)}</div>
        </div>
        <button class="btn btn-sm" data-pick-media="${m.id}">Customize</button>
      </div>
    `).join("") || '<div class="muted">No visual assets yet.</div>';

    el.querySelectorAll("[data-pick-media]").forEach(btn => {
      btn.addEventListener("click", () => {
        activeMedia = data.items.find(x => x.id === Number(btn.dataset.pickMedia));
        if (!activeMedia) return;
        document.getElementById("btn-del-media").style.display = "inline-block";
        const img = new Image();
        img.onload = () => { loadedImg = img; drawCanvasPreview(); };
        img.src = `/api/vault/media/${activeMedia.id}/file?variant=original&t=${Date.now()}`;
      });
    });
  }

  ["t-bright", "t-contrast", "t-wm", "t-wm-text", "t-ratio"].forEach(id => {
    document.getElementById(id).addEventListener("input", () => {
      document.getElementById("lbl-bright").textContent = document.getElementById("t-bright").value;
      document.getElementById("lbl-contrast").textContent = document.getElementById("t-contrast").value;
      drawCanvasPreview();
    });
  });

  document.getElementById("media-upload-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const f = document.getElementById("m-file").files[0];
    if (!f) return;
    const fd = new FormData();
    fd.append("file", f);
    fd.append("title", document.getElementById("m-title").value);
    fd.append("alt_text", document.getElementById("m-alt").value);
    fd.append("caption", document.getElementById("m-caption").value);
    await apiFetch("/api/vault/media", { method: "POST", body: fd });
    showToast("Visual asset stored safely in vault");
    ev.target.reset();
    await refreshMedia();
  });

  document.getElementById("btn-apply-transform").addEventListener("click", async () => {
    if (!activeMedia) return showToast("Select a media asset first");
    const res = await apiFetch(`/api/vault/media/${activeMedia.id}/transform`, {
      method: "POST",
      body: JSON.stringify({
        aspect_ratio: document.getElementById("t-ratio").value,
        brightness: Number(document.getElementById("t-bright").value),
        contrast: Number(document.getElementById("t-contrast").value),
        watermark_enabled: document.getElementById("t-wm").checked,
        watermark_text: document.getElementById("t-wm-text").value || undefined,
      }),
    });
    showToast("Image customized", `${res.item.width}×${res.item.height}`);
    await refreshMedia();
  });

  document.getElementById("btn-del-media").addEventListener("click", async () => {
    if (!activeMedia) return;
    await apiFetch(`/api/vault/media/${activeMedia.id}`, { method: "DELETE" });
    activeMedia = null;
    loadedImg = null;
    drawCanvasPreview();
    showToast("Media deleted");
    await refreshMedia();
  });

  drawCanvasPreview();
  await refreshMedia();
}

export async function renderDocuments(root) {
  root.innerHTML = `
    <div class="grid-2">
      <div class="card">
        <h2>Upload Briefing / Media Kit</h2>
        <form id="doc-upload-form">
          <label>Document (PDF, DOCX, TXT, MD, ZIP)</label>
          <input type="file" id="d-file" accept=".pdf,.docx,.txt,.md,.zip" required />
          <label>Title</label>
          <input id="d-title" placeholder="Q4 Media Kit Dossier" />
          <label>Category</label>
          <select id="d-cat">
            <option value="media_kit">Media Kit</option>
            <option value="briefing">Briefing Dossier</option>
            <option value="fact_sheet">Fact Sheet</option>
            <option value="transcript">Transcript</option>
          </select>
          <label>Annotation</label>
          <textarea id="d-note" placeholder="Key talking points or embargo notes..."></textarea>
          <button type="submit" class="btn btn-primary" style="margin-top:10px;">Upload Document</button>
        </form>
      </div>
      <div class="card">
        <h2>Document Vault &amp; Preview</h2>
        <div class="list" id="docs-list"></div>
        <label style="margin-top:14px;">Extracted Text Preview</label>
        <div class="preview-box" id="doc-preview"><span class="muted">Click Preview on any document.</span></div>
      </div>
    </div>
  `;

  async function refreshDocs() {
    const data = await apiFetch("/api/vault/documents");
    const listEl = document.getElementById("docs-list");
    listEl.innerHTML = data.items.map(d => `
      <div class="list-item">
        <div>
          <strong>${esc(d.title)}</strong>
          <div class="muted">${esc(d.category)} • v${d.version} • ${d.page_count}p • ${Math.round(d.size_bytes / 1024)} KB</div>
        </div>
        <div class="row">
          <button class="btn btn-sm" data-prev-doc="${d.id}">Preview</button>
          <a class="btn btn-sm" href="${esc(d.download_url)}">Download</a>
          <button class="btn btn-danger btn-sm" data-del-doc="${d.id}">Del</button>
        </div>
      </div>
    `).join("") || '<div class="muted">No documents uploaded yet.</div>';

    listEl.querySelectorAll("[data-prev-doc]").forEach(b => {
      b.addEventListener("click", () => {
        const doc = data.items.find(x => x.id === Number(b.dataset.prevDoc));
        document.getElementById("doc-preview").textContent = doc?.preview_text || "(No text preview)";
      });
    });
    listEl.querySelectorAll("[data-del-doc]").forEach(b => {
      b.addEventListener("click", async () => {
        await apiFetch(`/api/vault/documents/${b.dataset.delDoc}`, { method: "DELETE" });
        showToast("Document removed");
        await refreshDocs();
      });
    });
  }

  document.getElementById("doc-upload-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const f = document.getElementById("d-file").files[0];
    if (!f) return;
    const fd = new FormData();
    fd.append("file", f);
    fd.append("title", document.getElementById("d-title").value);
    fd.append("category", document.getElementById("d-cat").value);
    fd.append("annotation", document.getElementById("d-note").value);
    await apiFetch("/api/vault/documents", { method: "POST", body: fd });
    showToast("Document encrypted & saved in vault");
    ev.target.reset();
    await refreshDocs();
  });

  await refreshDocs();
}

export async function renderCamera(root, ctx) {
  let stream = null;
  let capturedDataUrl = null;

  root.innerHTML = `
    <div class="grid-2">
      <div class="card">
        <h2>Live Field Moment Capture</h2>
        <video id="cam-video" autoplay playsinline muted style="width:100%;max-height:260px;"></video>
        <canvas id="cam-snap" width="480" height="320" style="display:none;margin-top:8px;"></canvas>
        <div class="row" style="margin-top:10px;">
          <button class="btn btn-primary btn-sm" id="btn-start-cam">Start Camera</button>
          <button class="btn btn-ok btn-sm" id="btn-snap-cam">Capture Snapshot</button>
          <button class="btn btn-sm" id="btn-stop-cam">Stop</button>
        </div>
        <label>Title</label>
        <input id="fm-title" value="Field Briefing Moment" />
        <label>Quick Field Note</label>
        <textarea id="fm-note" placeholder="Quote, venue detail, or speaker timestamp..."></textarea>
        <label>Tags (comma-separated)</label>
        <input id="fm-tags" placeholder="field, venue, live" />
        <label class="row"><input type="checkbox" id="fm-wm" style="width:auto;" checked /> Stamp PR Watermark</label>
        <button class="btn btn-primary" id="btn-save-moment" style="margin-top:10px;">Save Moment (Auto-Offline Queue)</button>
      </div>
      <div class="card">
        <h2>Captured Field Timeline</h2>
        <div class="list" id="moments-list"></div>
      </div>
    </div>
  `;

  async function refreshMoments() {
    const data = await apiFetch("/api/vault/moments");
    document.getElementById("moments-list").innerHTML = data.items.map(m => `
      <div class="list-item">
        <div>
          <strong>${esc(m.title)}</strong>
          <div class="muted">${esc(m.captured_at)} • ${esc(m.note)}</div>
        </div>
        ${m.media_url ? `<img src="${esc(m.media_url)}" alt="moment" style="width:68px;height:48px;object-fit:cover;border-radius:4px;" />` : ""}
      </div>
    `).join("") || '<div class="muted">No field moments captured yet.</div>';
  }

  document.getElementById("btn-start-cam").addEventListener("click", async () => {
    try {
      stream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: "environment" }, audio: false });
      document.getElementById("cam-video").srcObject = stream;
    } catch (err) {
      showToast("Camera unavailable", err.message);
    }
  });

  document.getElementById("btn-snap-cam").addEventListener("click", () => {
    const video = document.getElementById("cam-video");
    const canvas = document.getElementById("cam-snap");
    const c = canvas.getContext("2d");
    if (video.videoWidth > 0) {
      canvas.width = video.videoWidth;
      canvas.height = video.videoHeight;
      c.drawImage(video, 0, 0);
    } else {
      c.fillStyle = "#0f172a";
      c.fillRect(0, 0, canvas.width, canvas.height);
      c.fillStyle = "#38bdf8";
      c.font = "16px sans-serif";
      c.fillText("Field Snapshot — " + new Date().toISOString(), 24, 150);
    }
    canvas.style.display = "block";
    capturedDataUrl = canvas.toDataURL("image/png");
  });

  document.getElementById("btn-stop-cam").addEventListener("click", () => {
    if (stream) {
      stream.getTracks().forEach(t => t.stop());
      stream = null;
    }
  });

  document.getElementById("btn-save-moment").addEventListener("click", async () => {
    const payload = {
      client_uuid: crypto.randomUUID(),
      title: document.getElementById("fm-title").value || "Field Moment",
      note: document.getElementById("fm-note").value,
      tags: document.getElementById("fm-tags").value.split(",").map(s => s.trim()).filter(Boolean),
      apply_watermark: document.getElementById("fm-wm").checked,
      captured_at: new Date().toISOString(),
      image_data_url: capturedDataUrl,
    };
    try {
      await apiFetch("/api/vault/moments", { method: "POST", body: JSON.stringify(payload) });
      showToast("Field moment synced to vault");
      await refreshMoments();
    } catch (err) {
      if (err instanceof TypeError || !navigator.onLine) {
        await enqueueOfflineItem("moment", payload);
        await ctx.refreshQueueBadge();
        showToast("Network unavailable — queued in IndexedDB");
      } else {
        showToast("Error saving moment", err.message);
      }
    }
  });

  await refreshMoments();
}
