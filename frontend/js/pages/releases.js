/* 冷链跨段 · 放行证
 * 签发席：打开草案 → 签正式 → 证列表核草案是否还在 → 证详情对证号。
 * 颜色只作显示，以库内 status 为准；草案由 /api/releases/drafts 读，签发后主表不再返回。
 */
(function () {
  const BOX_HINT = "BOX-鹭冷柜06";

  function badge(st) {
    return CS.statusBadge(st);
  }

  function renderDrafts(items) {
    const host = document.getElementById("draft-table");
    if (!host) return;
    if (!items || !items.length) {
      host.innerHTML = '<p class="empty">暂无待签草案</p>';
      return;
    }
    let html = "<table><thead><tr>";
    html += "<th>编号</th><th>放行证号</th><th>箱号</th><th>证类</th><th>状态</th><th>签发</th>";
    html += "</tr></thead><tbody>";
    for (const row of items) {
      html += "<tr>";
      html += `<td>${CS.esc(row.id)}</td>`;
      html += `<td>${CS.esc(row.cert_no)}</td>`;
      html += `<td>${CS.esc(row.box_code)}</td>`;
      html += `<td>${CS.esc(row.cert_kind)}</td>`;
      html += `<td>${badge(row.status)}</td>`;
      html += `<td class="row-actions"><button type="button" class="btn-sm" data-issue-id="${CS.esc(row.id)}" data-write-only>签正式</button></td>`;
      html += "</tr>";
    }
    html += "</tbody></table>";
    host.innerHTML = html;
  }

  function renderCerts(items) {
    const host = document.getElementById("cert-table");
    if (!host) return;
    if (!items || !items.length) {
      host.innerHTML = '<p class="empty">暂无已签证书</p>';
      return;
    }
    let html = "<table><thead><tr>";
    html += "<th>编号</th><th>放行证号</th><th>箱号</th><th>证类</th><th>状态</th><th>签发时刻</th><th>查看</th>";
    html += "</tr></thead><tbody>";
    for (const row of items) {
      html += "<tr>";
      html += `<td>${CS.esc(row.id)}</td>`;
      html += `<td>${CS.esc(row.cert_no)}</td>`;
      html += `<td>${CS.esc(row.box_code)}</td>`;
      html += `<td>${CS.esc(row.cert_kind)}</td>`;
      html += `<td>${badge(row.status)}</td>`;
      html += `<td>${CS.esc(row.issued_at)}</td>`;
      html += `<td class="row-actions"><button type="button" class="btn-sm" data-detail-id="${CS.esc(row.id)}">证详情</button></td>`;
      html += "</tr>";
    }
    html += "</tbody></table>";
    host.innerHTML = html;
  }

  async function showDetail(id) {
    const out = document.getElementById("cert-detail");
    if (!out) return;
    try {
      const data = await CS.api("GET", `/api/releases/${id}`);
      const item = data.item;
      const snap = await CS.api("GET", `/api/releases/snapshot/${encodeURIComponent(item.cert_no)}`).catch(() => null);
      out.textContent =
        `证详情：\n` +
        `编号 ${item.id}\n` +
        `证号 ${item.cert_no}\n` +
        `箱号 ${item.box_code}\n` +
        `状态 ${item.status}\n` +
        `签发时刻 ${item.issued_at || "—"}\n` +
        `操作人 ${item.actor}\n` +
        (snap && snap.snapshot
          ? `\n快照对号：${snap.snapshot.cert_no} · ${snap.snapshot.status} · 指向 ${snap.snapshot.superseded_by}`
          : `\n快照对号：无归档（该证号未由草案签发）`);
    } catch (e) {
      out.textContent = String(e.message || e);
    }
  }

  function wireDraftButtons(reload) {
    const host = document.getElementById("draft-table");
    if (!host) return;
    host.querySelectorAll("[data-issue-id]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        if (!CS.canWrite()) {
          CS.flash("观察员只读，不能签发", true);
          return;
        }
        const id = btn.getAttribute("data-issue-id");
        if (!window.confirm(`把草案 ${id} 签成正式？草案将作废归档，只留一张正式证。`)) return;
        try {
          const data = await CS.api("POST", `/api/releases/${id}/issue`, {});
          CS.flash(`已签发：${data.item.cert_no} · ${data.item.status}`);
          await reload();
        } catch (e) {
          CS.flash(String(e.message || e), true);
        }
      });
    });
  }

  function wireDetailButtons() {
    const host = document.getElementById("cert-table");
    if (!host) return;
    host.querySelectorAll("[data-detail-id]").forEach((btn) => {
      btn.addEventListener("click", () => showDetail(btn.getAttribute("data-detail-id")));
    });
  }

  async function reload() {
    const drafts = await CS.api("GET", "/api/releases/drafts");
    renderDrafts(drafts.items);
    wireDraftButtons(reload);

    const certs = await CS.api("GET", "/api/releases");
    renderCerts(certs.items);
    wireDetailButtons();

    const boxEl = document.getElementById("recon-box");
    const box = ((boxEl && boxEl.value) || BOX_HINT).trim();
    if (box) await reconcile(box, null);

    const s = await CS.api("GET", "/api/releases/summary");
    const el = document.getElementById("summary-box");
    if (el) {
      el.textContent =
        `标题：${s.title}\n总数：${s.total}\n按状态：${JSON.stringify(s.by_status, null, 2)}\n待签草案：${s.draft_pending}`;
    }
    await CS.loadOverview();
  }

  async function reconcile(box, claimed) {
    const out = document.getElementById("recon-out");
    if (!out) return;
    try {
      const q = claimed ? `?claimed=${encodeURIComponent(claimed)}` : "";
      const data = await CS.api("GET", `/api/releases/reconcile/${encodeURIComponent(box)}${q}`);
      const c = data.colors;
      const l = data.ledger;
      out.textContent =
        `箱 ${box} 着色对账：\n` +
        `页面声称：${c.claimed_status || "—"} · 库内实况：${c.live_status}\n` +
        `正式证：${c.formal_count} 张 ${c.formal_cert_nos.join(",") || "—"} · 草案：${c.draft_count} 张\n` +
        `颜色与库一致：${c.consistent ? "是" : "否"} · 假绿：${c.false_green ? "有" : "无"}\n` +
        `影子账：主表 ${l.main_count} · 旁路 ${l.shadow_count} · 重叠 ${l.overlap.length} · 一致 ${l.consistent ? "是" : "否"}\n` +
        `拒因：${(c.reasons || []).join("；") || "无"}`;
    } catch (e) {
      out.textContent = String(e.message || e);
    }
  }

  async function boot() {
    CS.mountDrawer("releases");
    document.getElementById("btn-refresh")?.addEventListener("click", () => reload());
    document.getElementById("btn-cross")?.addEventListener("click", () => CS.loadOverview());
    document.getElementById("btn-recon")?.addEventListener("click", async () => {
      const claimed = document.getElementById("recon-claimed")?.value || "";
      const box = (document.getElementById("recon-box")?.value || BOX_HINT).trim();
      await reconcile(box, claimed);
    });
    document.getElementById("action-form")?.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      if (!CS.canWrite()) {
        CS.flash("观察员只读", true);
        return;
      }
      const body = Object.fromEntries(new FormData(ev.target).entries());
      try {
        await CS.api("POST", "/api/releases", body);
        CS.flash("草案已写入");
        ev.target.reset();
        await reload();
      } catch (e) {
        CS.flash(String(e.message || e), true);
      }
    });
    await reload();
  }

  CS.ready(boot);
})();
