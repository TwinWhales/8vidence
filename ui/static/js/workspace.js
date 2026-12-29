(() => {
    const PROFILES = {
        cli_default: { mode: "assemble", limit: 60, num_ctx: 16384, max_chunks: 8, loop: false },
        fast: { mode: "assemble", limit: 20, num_ctx: 8192, max_chunks: 4, loop: false },
        deep_loop: { mode: "assemble", limit: 60, num_ctx: 16384, max_chunks: 8, loop: true },
        legacy_model: { mode: "model", limit: 60, num_ctx: 32768, max_chunks: 8, loop: false },
    };

    const VERDICT_LABEL = {
        passed: "🟢 Passed",
        warning: "🟡 Warning",
        rejected: "🔴 Rejected",
        unknown: "⚪ 미검증",
    };

    let currentCaseId = "";
    let evidenceOffset = 0;
    const EVIDENCE_LIMIT = 50;
    const selectedRefs = new Set();

    function el(id) {
        return document.getElementById(id);
    }

    function escapeText(value) {
        return String(value ?? "")
            .replace(/&/g, "&amp;")
            .replace(/</g, "&lt;")
            .replace(/>/g, "&gt;")
            .replace(/"/g, "&quot;");
    }

    function makeRefButton(ref) {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "inline-ref-btn";
        btn.textContent = ref;
        btn.addEventListener("click", () => openRef(ref));
        return btn;
    }

    function openRef(ref) {
        const caseId = currentCaseId || window.EightvidenceApp?.getActiveCaseId?.();
        if (!caseId || !ref) return;
        // 근거 상세 드로어는 Report 탭에 위치하므로 필요 시 열어 준다.
        const drawer = el("evidence-detail-panel");
        const reportPane = el("tab-pane-report");
        if (reportPane && reportPane.hidden) {
            activateTab("report");
        }
        if (drawer) drawer.hidden = false;
        window.ReportRenderer?.loadEvidenceDetail?.(caseId, ref);
    }

    function activateTab(tabName) {
        document.querySelectorAll(".workspace-tab").forEach((btn) => {
            btn.classList.toggle("active", btn.dataset.tab === tabName);
        });
        document.querySelectorAll(".workspace-tab-pane").forEach((pane) => {
            pane.hidden = pane.dataset.tabPane !== tabName;
        });
    }

    function getAnalysisOptions() {
        const mode = el("opt-mode")?.value || "assemble";
        const limitRaw = parseInt(el("opt-limit")?.value || "", 10);
        const ctxRaw = parseInt(el("opt-num-ctx")?.value || "", 10);
        const chunksRaw = parseInt(el("opt-max-chunks")?.value || "", 10);
        const loop = Boolean(el("opt-loop")?.checked);
        const artifactsRaw = (el("opt-artifacts")?.value || "").trim();
        const artifacts = artifactsRaw
            ? artifactsRaw.split(/[\s,]+/).filter(Boolean)
            : [];

        return {
            mode,
            loop,
            limit: Number.isFinite(limitRaw) && limitRaw > 0 ? limitRaw : null,
            num_ctx: Number.isFinite(ctxRaw) && ctxRaw >= 2048 ? ctxRaw : null,
            max_chunks: Number.isFinite(chunksRaw) && chunksRaw > 0 ? chunksRaw : null,
            artifacts: artifacts.length ? artifacts : null,
        };
    }

    function applyProfile(profileKey) {
        const preset = PROFILES[profileKey];
        if (!preset) return;
        if (el("opt-mode")) el("opt-mode").value = preset.mode;
        if (el("opt-limit")) el("opt-limit").value = String(preset.limit);
        if (el("opt-num-ctx")) el("opt-num-ctx").value = String(preset.num_ctx);
        if (el("opt-max-chunks")) el("opt-max-chunks").value = String(preset.max_chunks);
        if (el("opt-loop")) el("opt-loop").checked = Boolean(preset.loop);
    }

    async function refreshModels() {
        const select = el("model");
        if (!select) return;
        const previous = select.value;
        try {
            const res = await fetch("/api/analysis/models");
            const data = await res.json();
            if (!data.available || !Array.isArray(data.models) || !data.models.length) {
                return;
            }
            select.innerHTML = "";
            data.models.forEach((m) => {
                const option = document.createElement("option");
                option.value = m.name;
                option.textContent = m.name;
                select.appendChild(option);
            });
            if ([...select.options].some((o) => o.value === previous)) {
                select.value = previous;
            } else if ([...select.options].some((o) => o.value === "qwen2.5:7b")) {
                select.value = "qwen2.5:7b";
            }
        } catch {
            // Ollama 미기동 시 기존 기본 옵션 유지
        }
    }

    async function refreshCases() {
        const select = el("case-list-select");
        if (!select) return;
        try {
            const res = await fetch("/api/results/cases");
            if (!res.ok) return;
            const data = await res.json();
            const cases = data.cases || [];
            const prev = select.value || currentCaseId;
            select.innerHTML = '<option value="">Case 선택...</option>';
            cases.forEach((item) => {
                const option = document.createElement("option");
                option.value = item.case_id;
                const badge = item.has_report ? "✓" : item.has_parsed ? "…" : "○";
                option.textContent = `${badge} ${item.case_id}`;
                select.appendChild(option);
            });
            if (prev && [...select.options].some((o) => o.value === prev)) {
                select.value = prev;
            }
        } catch {
            // 무시
        }
    }

    function renderSummary(data) {
        const container = el("summary-container");
        if (!container) return;

        if (!data.has_findings && !data.has_verified) {
            container.innerHTML = '<div class="section-empty">Summary 데이터가 아직 없습니다 (05/06 산출물 미존재).</div>';
            return;
        }

        const stats = data.stats || {};
        const passed = stats.passed ?? 0;
        const warning = stats.unverifiable ?? 0;
        const rejected = stats.rejected ?? 0;
        const halluRate = stats.hallucination_rate != null
            ? `${(stats.hallucination_rate * 100).toFixed(1)}%`
            : "-";

        container.innerHTML = `
            <div class="kpi-grid">
                <div class="kpi-card" data-tone="passed">
                    <div class="kpi-label">🟢 Passed (확정)</div>
                    <div class="kpi-value">${passed}</div>
                </div>
                <div class="kpi-card" data-tone="warning">
                    <div class="kpi-label">🟡 Warning (검토 필요)</div>
                    <div class="kpi-value">${warning}</div>
                </div>
                <div class="kpi-card" data-tone="rejected">
                    <div class="kpi-label">🔴 Rejected (기각)</div>
                    <div class="kpi-value">${rejected}</div>
                </div>
                <div class="kpi-card">
                    <div class="kpi-label">환각률 (참고)</div>
                    <div class="kpi-value">${halluRate}</div>
                </div>
                <div class="kpi-card">
                    <div class="kpi-label">파싱 레코드</div>
                    <div class="kpi-value">${data.manifest?.total_records ?? "-"}</div>
                </div>
            </div>
        `;

        if (Array.isArray(data.techniques) && data.techniques.length) {
            const techTitle = document.createElement("h3");
            techTitle.textContent = "식별된 ATT&CK 기법";
            container.appendChild(techTitle);
            const row = document.createElement("div");
            row.className = "chip-row";
            data.techniques.forEach((t) => {
                const chip = document.createElement("span");
                chip.className = "chip";
                chip.textContent = `${t.id} ${t.name || ""}`.trim();
                row.appendChild(chip);
            });
            container.appendChild(row);
        }

        const listTitle = document.createElement("h3");
        listTitle.textContent = `검증 소견 (${(data.findings || []).length}건)`;
        container.appendChild(listTitle);

        const list = document.createElement("div");
        list.className = "finding-list";
        (data.findings || []).forEach((f) => {
            const card = document.createElement("div");
            card.className = "finding-card";
            card.dataset.verdict = f.verdict || "unknown";

            const meta = document.createElement("div");
            meta.className = "finding-meta";
            meta.innerHTML = `
                <span class="verdict-badge" data-verdict="${escapeText(f.verdict || "unknown")}">${escapeText(VERDICT_LABEL[f.verdict] || f.verdict)}</span>
                <strong>${escapeText(f.id || "")}</strong>
                <span>${escapeText(f.severity || "")}</span>
                ${f.technique ? `<span class="chip">${escapeText(f.technique)}</span>` : ""}
            `;
            card.appendChild(meta);

            const stmt = document.createElement("div");
            stmt.className = "finding-statement";
            stmt.textContent = f.statement || "";
            card.appendChild(stmt);

            if (f.verdict_detail?.reason) {
                const reason = document.createElement("div");
                reason.className = "kpi-label";
                reason.textContent = `사유: ${f.verdict_detail.reason}`;
                card.appendChild(reason);
            }

            if (Array.isArray(f.refs) && f.refs.length) {
                const refsRow = document.createElement("div");
                refsRow.className = "chip-row";
                f.refs.forEach((ref) => refsRow.appendChild(makeRefButton(ref)));
                card.appendChild(refsRow);
            }

            list.appendChild(card);
        });
        container.appendChild(list);
    }

    function renderTimeline(data) {
        const container = el("timeline-container");
        if (!container) return;
        const items = data.items || [];
        if (!items.length) {
            container.innerHTML = '<div class="section-empty">타임라인 이벤트가 없습니다.</div>';
            return;
        }
        const list = document.createElement("div");
        list.className = "timeline-list";
        items.forEach((item) => {
            const row = document.createElement("div");
            row.className = "timeline-item";

            const ts = document.createElement("div");
            ts.className = "timeline-ts";
            ts.textContent = item.ts || "-";
            row.appendChild(ts);

            const ev = document.createElement("div");
            ev.className = "timeline-event";
            ev.textContent = item.event || "";
            row.appendChild(ev);

            const refsWrap = document.createElement("div");
            refsWrap.className = "chip-row";
            refsWrap.style.margin = "0";
            (item.refs || []).forEach((ref) => refsWrap.appendChild(makeRefButton(ref)));
            row.appendChild(refsWrap);

            list.appendChild(row);
        });
        container.innerHTML = "";
        container.appendChild(list);
    }

    async function loadEvidencePage(resetOffset = false) {
        const caseId = currentCaseId;
        const tbody = el("evidence-table-body");
        if (!caseId || !tbody) return;
        if (resetOffset) evidenceOffset = 0;

        const artifact = el("ev-filter-artifact")?.value || "";
        const flag = el("ev-filter-flag")?.value || "";
        const q = el("ev-filter-q")?.value.trim() || "";
        const params = new URLSearchParams({
            offset: String(evidenceOffset),
            limit: String(EVIDENCE_LIMIT),
        });
        if (artifact) params.set("artifact", artifact);
        if (flag) params.set("flag", flag);
        if (q) params.set("q", q);

        try {
            const res = await fetch(`/api/results/${encodeURIComponent(caseId)}/evidence?${params}`);
            if (!res.ok) throw new Error("증거 조회 실패");
            const data = await res.json();

            // 필터 드롭다운 갱신 (기존 선택값 보존)
            const artSelect = el("ev-filter-artifact");
            if (artSelect) {
                const prev = artSelect.value;
                artSelect.innerHTML = '<option value="">모든 아티팩트</option>';
                (data.artifacts || []).forEach((a) => {
                    const opt = document.createElement("option");
                    opt.value = a;
                    opt.textContent = a;
                    artSelect.appendChild(opt);
                });
                artSelect.value = prev;
            }
            const flagSelect = el("ev-filter-flag");
            if (flagSelect) {
                const prev = flagSelect.value;
                flagSelect.innerHTML = '<option value="">모든 플래그</option>';
                (data.flags || []).forEach((f) => {
                    const opt = document.createElement("option");
                    opt.value = f;
                    opt.textContent = f;
                    flagSelect.appendChild(opt);
                });
                flagSelect.value = prev;
            }

            tbody.innerHTML = "";
            if (!data.items || !data.items.length) {
                tbody.innerHTML = '<tr><td colspan="6" style="text-align:center;color:var(--text-dim);padding:20px;">조건에 맞는 레코드가 없습니다.</td></tr>';
            } else {
                data.items.forEach((item) => {
                    const tr = document.createElement("tr");

                    const tdCheck = document.createElement("td");
                    const cb = document.createElement("input");
                    cb.type = "checkbox";
                    cb.checked = selectedRefs.has(item.ref);
                    cb.addEventListener("change", () => {
                        if (cb.checked) selectedRefs.add(item.ref);
                        else selectedRefs.delete(item.ref);
                        updateCompareButton();
                    });
                    tdCheck.appendChild(cb);
                    tr.appendChild(tdCheck);

                    const tdRef = document.createElement("td");
                    if (item.ref) tdRef.appendChild(makeRefButton(item.ref));
                    tr.appendChild(tdRef);

                    const tdArt = document.createElement("td");
                    tdArt.textContent = item.artifact || "";
                    tr.appendChild(tdArt);

                    const tdTs = document.createElement("td");
                    tdTs.textContent = item.timestamp || "";
                    tr.appendChild(tdTs);

                    const tdFlags = document.createElement("td");
                    (item.flags || []).forEach((f) => {
                        const chip = document.createElement("span");
                        chip.className = "chip flag";
                        chip.textContent = f;
                        tdFlags.appendChild(chip);
                    });
                    tr.appendChild(tdFlags);

                    const tdPreview = document.createElement("td");
                    tdPreview.textContent = item.preview || "";
                    tr.appendChild(tdPreview);

                    tbody.appendChild(tr);
                });
            }

            const total = data.total_matched || 0;
            const end = Math.min(evidenceOffset + EVIDENCE_LIMIT, total);
            if (el("ev-page-info")) {
                el("ev-page-info").textContent = total ? `${evidenceOffset + 1}–${end} / 총 ${total}건` : "0건";
            }
            if (el("ev-prev-btn")) el("ev-prev-btn").disabled = evidenceOffset <= 0;
            if (el("ev-next-btn")) el("ev-next-btn").disabled = end >= total;
        } catch (err) {
            tbody.innerHTML = `<tr><td colspan="6" style="color:var(--danger);padding:16px;">${escapeText(err.message)}</td></tr>`;
        }
    }

    function updateCompareButton() {
        const btn = el("ev-compare-btn");
        if (!btn) return;
        btn.disabled = selectedRefs.size < 2;
        btn.textContent = `선택 비교 (${selectedRefs.size})`;
    }

    async function openCompareModal() {
        const modal = el("compare-modal");
        const body = el("compare-modal-body");
        if (!modal || !body || selectedRefs.size < 2 || !currentCaseId) return;
        body.innerHTML = '<div class="section-empty">불러오는 중...</div>';
        modal.hidden = false;

        const refs = [...selectedRefs].slice(0, 6);
        const cards = await Promise.all(
            refs.map(async (ref) => {
                try {
                    const res = await fetch(`/api/results/${encodeURIComponent(currentCaseId)}/evidence/${encodeURIComponent(ref)}`);
                    const data = await res.json();
                    return `<div class="compare-card"><strong>${escapeText(ref)}</strong><pre>${escapeText(JSON.stringify(data.record || data, null, 2))}</pre></div>`;
                } catch (err) {
                    return `<div class="compare-card"><strong>${escapeText(ref)}</strong><pre>${escapeText(err.message)}</pre></div>`;
                }
            })
        );
        body.innerHTML = cards.join("");
    }

    async function loadWorkspaceForCase(caseId) {
        currentCaseId = caseId;
        selectedRefs.clear();
        updateCompareButton();
        const encoded = encodeURIComponent(caseId);
        const dlBtn = el("download-report-button");
        if (dlBtn) dlBtn.disabled = false;

        const [summaryRes, timelineRes] = await Promise.all([
            fetch(`/api/results/${encoded}/summary`),
            fetch(`/api/results/${encoded}/timeline`),
        ]);
        if (summaryRes.ok) renderSummary(await summaryRes.json());
        if (timelineRes.ok) renderTimeline(await timelineRes.json());
        await loadEvidencePage(true);
        await refreshCases();
    }

    function init() {
        // Tabs
        document.querySelectorAll(".workspace-tab").forEach((btn) => {
            btn.addEventListener("click", () => activateTab(btn.dataset.tab));
        });

        // Profiles
        el("opt-profile")?.addEventListener("change", (e) => applyProfile(e.target.value));

        // Stop button
        const stopBtn = el("stop-button");
        stopBtn?.addEventListener("click", async () => {
            const caseId = window.EightvidenceApp?.getActiveCaseId?.() || currentCaseId;
            if (!caseId) return;
            stopBtn.disabled = true;
            try {
                const res = await fetch(`/api/analysis/${encodeURIComponent(caseId)}/stop`, { method: "POST" });
                if (!res.ok) {
                    const data = await res.json();
                    alert(data.detail || "중지 요청에 실패했습니다.");
                }
            } catch (err) {
                alert(err.message);
            }
        });

        // Case switcher
        el("case-list-select")?.addEventListener("change", (e) => {
            const cid = e.target.value;
            if (cid) window.EightvidenceApp?.loadCase?.(cid);
        });
        el("refresh-cases-btn")?.addEventListener("click", refreshCases);

        // Report download
        el("download-report-button")?.addEventListener("click", () => {
            const caseId = currentCaseId || window.EightvidenceApp?.getActiveCaseId?.();
            if (!caseId) return;
            window.location.href = `/api/results/${encodeURIComponent(caseId)}/report/download`;
        });

        // Evidence filters
        el("ev-search-btn")?.addEventListener("click", () => loadEvidencePage(true));
        el("ev-filter-artifact")?.addEventListener("change", () => loadEvidencePage(true));
        el("ev-filter-flag")?.addEventListener("change", () => loadEvidencePage(true));
        el("ev-filter-q")?.addEventListener("keydown", (e) => {
            if (e.key === "Enter") loadEvidencePage(true);
        });
        el("ev-prev-btn")?.addEventListener("click", () => {
            evidenceOffset = Math.max(0, evidenceOffset - EVIDENCE_LIMIT);
            loadEvidencePage(false);
        });
        el("ev-next-btn")?.addEventListener("click", () => {
            evidenceOffset += EVIDENCE_LIMIT;
            loadEvidencePage(false);
        });
        el("ev-compare-btn")?.addEventListener("click", openCompareModal);
        el("compare-modal-close")?.addEventListener("click", () => {
            if (el("compare-modal")) el("compare-modal").hidden = true;
        });

        // Events from app.js
        window.addEventListener("8vidence:case-loaded", (e) => {
            if (e.detail?.caseId) loadWorkspaceForCase(e.detail.caseId);
        });
        window.addEventListener("8vidence:analysis-state", (e) => {
            if (stopBtn) stopBtn.disabled = e.detail?.status !== "running";
        });

        // Runtime mode label (데스크톱 창 vs 브라우저)
        window.addEventListener("pywebviewready", () => {
            const badge = el("runtime-label");
            if (badge) badge.textContent = "데스크톱 앱";
        });

        refreshModels();
        refreshCases();
    }

    window.WorkspaceUI = {
        getAnalysisOptions,
        activateTab,
        refreshModels,
        refreshCases,
    };

    document.addEventListener("DOMContentLoaded", init);
})();
