// 嵌套数组二级索引演示前端：候选记录 / 过滤原因 / 最后结果三栏并排
"use strict";

const $ = (sel) => document.querySelector(sel);
let STATE = null;

async function api(path, opts = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...opts,
  });
  const payload = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(payload.message || `HTTP ${res.status}`);
  return payload;
}

function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

// ---------------------------------------------------------------- 状态渲染
async function loadState() {
  STATE = await api("/api/state");
  renderStats();
  renderDocs();
  renderSamples();
  $("#cap-input").value = STATE.store.array_cap;
}

function renderStats() {
  const s = STATE.store;
  const rej = STATE.seed_rejection;
  const idxHtml = s.indices.map((ix) => `
    <div class="stat-card">
      <div class="k">索引 ${escapeHtml(ix.name)} · 位置索引</div>
      <div class="v">${ix.positional.entry_count} <span class="sub">索引项</span></div>
      <div class="sub">posting 桶 ${ix.positional.posting_count} ·
        写入 +${ix.positional.member_adds} / 删除 ${ix.positional.member_removes}
        · 重复合并 ${ix.positional.duplicate_adds}</div>
    </div>
    <div class="stat-card">
      <div class="k">索引 ${escapeHtml(ix.name)} · 候选索引</div>
      <div class="v">${ix.candidate.entry_count} <span class="sub">索引项</span></div>
      <div class="sub">posting 桶 ${ix.candidate.posting_count} ·
        写入 +${ix.candidate.member_adds} /
        删除 ${ix.candidate.member_removes} · 重复合并 ${ix.candidate.duplicate_adds}</div>
    </div>`).join("");
  $("#stats-bar").innerHTML = `
    <div class="stat-card"><div class="k">文档数</div><div class="v">${s.doc_count}</div></div>
    <div class="stat-card"><div class="k">cap（单文档/字段的数组元素上限）</div>
      <div class="v">${s.array_cap}</div></div>
    ${idxHtml}
    ${rej ? `<div class="stat-card" style="border-color:#6b3038">
      <div class="k" style="color:var(--red)">cap 拦截记录</div>
      <div class="sub">${escapeHtml(rej.id)}：${escapeHtml(rej.error)}</div></div>` : ""}`;

  const ix = s.indices[0];
  $("#index-info").innerHTML = ix
    ? `复合索引 <b>${escapeHtml(ix.name)}</b> 覆盖字段：
       ${ix.fields.map((f) => `<code>${escapeHtml(f)}</code>`).join(" ")}。
       每个逻辑索引在内部同时维护 <b>位置索引</b> 与 <b>候选索引</b> 两套物理结构。`
    : "当前没有索引，查询将退化为集合扫描。";
}

function renderDocs() {
  $("#doc-list").innerHTML = STATE.docs.map(({ id, doc }) => `
    <div class="doc-card">
      <div class="doc-head">
        <span class="doc-id">${escapeHtml(id)}</span>
        <span class="row" style="margin:0">
          <button class="mini secondary" data-edit="${escapeHtml(id)}">编辑</button>
          <button class="mini danger" data-del="${escapeHtml(id)}">删除</button>
        </span>
      </div>
      <pre class="doc-body">${escapeHtml(JSON.stringify(doc, null, 2))}</pre>
    </div>`).join("") || '<p class="msg">暂无文档</p>';

  document.querySelectorAll("[data-edit]").forEach((btn) =>
    btn.addEventListener("click", () => {
      const entry = STATE.docs.find((d) => d.id === btn.dataset.edit);
      $("#edit-id").value = entry.id;
      $("#edit-doc").value = JSON.stringify(entry.doc, null, 2);
    }));
  document.querySelectorAll("[data-del]").forEach((btn) =>
    btn.addEventListener("click", async () => {
      await api(`/api/docs/${encodeURIComponent(btn.dataset.del)}`, { method: "DELETE" });
      await loadState();
    }));
}

function renderSamples() {
  $("#sample-queries").innerHTML = STATE.sample_queries.map((q, i) =>
    `<div class="sample-q" data-sample="${i}">
       <b>${escapeHtml(q.title)}</b><br>
       ${q.predicates.map((p) => `<code>${escapeHtml(p.field)} = ${escapeHtml(JSON.stringify(p.value))}</code>`).join(" + ")}
       （${q.strategy === "same_element" ? "同一元素" : "任意元素"}）
     </div>`).join("");
  document.querySelectorAll("[data-sample]").forEach((el) =>
    el.addEventListener("click", () => loadSample(STATE.sample_queries[+el.dataset.sample])));
}

// ---------------------------------------------------------------- 查询构造
function predRow(field = "", value = "") {
  const row = document.createElement("div");
  row.className = "pred-row";
  row.innerHTML = `
    <input class="p-field" placeholder="字段路径，如 models.color" value="${escapeHtml(field)}">
    <input class="p-value" placeholder="值（JSON），如 &quot;black&quot; 或 256" value="${escapeHtml(value)}">
    <button class="mini secondary p-del">删</button>`;
  row.querySelector(".p-del").addEventListener("click", () => row.remove());
  return row;
}

function addPredicate(field = "", rawValue = "") {
  const val = rawValue === "" ? "" : JSON.stringify(rawValue);
  $("#pred-rows").appendChild(predRow(field, val));
}

function loadSample(q) {
  $("#pred-rows").innerHTML = "";
  q.predicates.forEach((p) => addPredicate(p.field, p.value));
  $("#strategy").value = q.strategy;
  setMsg("#query-msg", `已载入样例：${q.title}`, "ok");
}

function readPredicates() {
  return [...document.querySelectorAll(".pred-row")].map((row) => ({
    field: row.querySelector(".p-field").value.trim(),
    op: "eq",
    value: JSON.parse(row.querySelector(".p-value").value),
  })).filter((p) => p.field);
}

function setMsg(sel, text, kind = "") {
  const el = $(sel);
  el.textContent = text;
  el.className = `msg ${kind}`;
}

// ---------------------------------------------------------------- 执行查询
async function runQuery() {
  let predicates;
  try {
    predicates = readPredicates();
    if (!predicates.length) throw new Error("至少需要一个谓词");
  } catch (err) {
    setMsg("#query-msg", `查询构造失败：${err.message}`, "err");
    return;
  }
  try {
    const explanation = await api("/api/query", {
      method: "POST",
      body: JSON.stringify({
        predicates,
        strategy: $("#strategy").value,
        route: $("#route").value,
      }),
    });
    renderExplanation(explanation);
    setMsg("#query-msg", "", "");
  } catch (err) {
    setMsg("#query-msg", `查询失败：${err.message}`, "err");
  }
}

function sourceTags(sources) {
  return Object.entries(sources).map(([fld, positions]) =>
    positions.map((p) =>
      `<span class="source-tag${p.includes("候选") ? " warn" : ""}">${escapeHtml(p)}</span>`
    ).join("")).join("");
}

function renderExplanation(ex) {
  // 候选记录栏
  $("#count-candidates").textContent = `(${ex.candidates.length})`;
  $("#col-candidates").innerHTML = ex.candidates.map((c) => `
    <div class="result-card candidate">
      <div class="doc-head"><span class="doc-id">${escapeHtml(c.id)}</span></div>
      <div>${sourceTags(c.sources)}</div>
      <pre class="doc-body">${escapeHtml(JSON.stringify(c.doc, null, 2))}</pre>
    </div>`).join("") || '<p class="msg">无候选</p>';

  // 过滤原因栏
  $("#count-rejected").textContent = `(${ex.rejected.length})`;
  $("#col-rejected").innerHTML = ex.rejected.map((r) => `
    <div class="reject-card">
      <div class="rid">${escapeHtml(r.id)}</div>
      <div class="stage">✗ ${escapeHtml(r.stage)}</div>
      <div>${escapeHtml(r.reason)}</div>
      ${r.detail ? `<div class="sub">${escapeHtml(r.detail)}</div>` : ""}
    </div>`).join("") || '<p class="msg">没有被过滤的候选</p>';

  // 最后结果栏
  $("#count-results").textContent = `(${ex.results.length})`;
  const byId = Object.fromEntries(ex.candidates.map((c) => [c.id, c.doc]));
  $("#col-results").innerHTML = ex.results.map((id) => `
    <div class="result-card match">
      <div class="doc-head"><span class="doc-id">${escapeHtml(id)}</span>
        <span style="color:var(--green);font-size:12px">✓ 命中</span></div>
      <pre class="doc-body">${escapeHtml(JSON.stringify(byId[id] || STATE.docs.find((d) => d.id === id)?.doc || {}, null, 2))}</pre>
    </div>`).join("") || '<p class="msg">无命中文档</p>';

  // 真值核对徽章
  const badge = $("#verify-badge");
  badge.classList.remove("hidden");
  if (ex.verified) {
    badge.className = "badge ok";
    badge.textContent = `✓ 已与全表扫描真值核对一致（真值 ${ex.ground_truth.length} 条：${ex.ground_truth.join(", ") || "空"}）`;
  } else {
    badge.className = "badge fail";
    badge.textContent = `✗ 与真值不一致！结果 ${ex.results.join(", ")} vs 真值 ${ex.ground_truth.join(", ")}`;
  }

  $("#explain-notes").innerHTML =
    `<div style="margin-bottom:6px">使用索引：<b>${ex.used_index ? escapeHtml(ex.used_index) : "无（集合扫描）"}</b>
     · 路线：<b>${escapeHtml(ex.route)}</b></div>
     <ul>${ex.notes.map((n) => `<li>${escapeHtml(n)}</li>`).join("")}</ul>`;
}

// ---------------------------------------------------------------- 文档编辑
async function saveDoc() {
  let doc;
  try {
    doc = JSON.parse($("#edit-doc").value);
  } catch (err) {
    setMsg("#edit-msg", `JSON 解析失败：${err.message}`, "err");
    return;
  }
  const id = $("#edit-id").value.trim() || null;
  try {
    if (id) {
      await api(`/api/docs/${encodeURIComponent(id)}`, {
        method: "PUT", body: JSON.stringify({ doc }),
      });
    } else {
      await api("/api/docs", { method: "POST", body: JSON.stringify({ doc }) });
    }
    setMsg("#edit-msg", "保存成功，索引已做差量更新", "ok");
    await loadState();
  } catch (err) {
    setMsg("#edit-msg", err.message, "err");
  }
}

// 重排：把文档内所有数组倒序，其它字段不动，专门用来验证不会留下过时索引项
async function reorderDoc() {
  const id = $("#edit-id").value.trim();
  if (!id) {
    setMsg("#edit-msg", "请先填写要重排的文档 id", "err");
    return;
  }
  const entry = STATE.docs.find((d) => d.id === id);
  if (!entry) {
    setMsg("#edit-msg", `文档 ${id} 不存在`, "err");
    return;
  }
  const clone = JSON.parse(JSON.stringify(entry.doc));
  const reverseArrays = (node) => {
    if (Array.isArray(node)) {
      node.reverse();
      node.forEach(reverseArrays);
    } else if (node && typeof node === "object") {
      Object.values(node).forEach(reverseArrays);
    }
  };
  reverseArrays(clone);
  $("#edit-doc").value = JSON.stringify(clone, null, 2);
  try {
    await api(`/api/docs/${encodeURIComponent(id)}`, {
      method: "PUT", body: JSON.stringify({ doc: clone }),
    });
    setMsg("#edit-msg", "数组已倒序并整体替换：观察两条索引的写入计数与索引项规模", "ok");
    await loadState();
  } catch (err) {
    setMsg("#edit-msg", err.message, "err");
  }
}

// ---------------------------------------------------------------- 初始化
$("#add-pred").addEventListener("click", () => addPredicate());
$("#run-query").addEventListener("click", runQuery);
$("#save-doc").addEventListener("click", saveDoc);
$("#reorder-doc").addEventListener("click", reorderDoc);
$("#reset-all").addEventListener("click", async () => {
  await api("/api/reset", { method: "POST" });
  await loadState();
  setMsg("#edit-msg", "已重置为种子数据", "ok");
});
$("#reset-counters").addEventListener("click", async () => {
  await api("/api/stats/reset", { method: "POST" });
  await loadState();
});
$("#cap-btn").addEventListener("click", async () => {
  try {
    await api("/api/cap", {
      method: "PUT",
      body: JSON.stringify({ cap: Number($("#cap-input").value) }),
    });
    await loadState();
  } catch (err) {
    alert(`cap 调整失败：${err.message}`);
  }
});

addPredicate("models.color", "black");
addPredicate("models.brand", "Aurora");
loadState().catch((err) => alert(`初始化失败：${err.message}`));
