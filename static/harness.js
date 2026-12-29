(function () {
    const runs = new Map();
    let lastSessionPlan = [];
    let lastUserText = '';
    let watchRevision = 0;
    let watchTimer = null;
    let runtimeBusy = false;
    let runtimePollTimer = null;
    let runHudTimer = null;
    let runHud = {
        startedAt: 0,
        phase: 'Generating',
        detail: 'Working the prompt',
        round: 1,
        maxRounds: 12,
        outChars: 0,
        tool: '',
        thinkingLive: '',
        thinkingOpen: true,
        prefill: false,
        liveDetail: false,
        promptTokens: 0,
        promptProcessed: 0,
        promptCached: 0,
        promptTps: null,
        outputStarted: false
    };
    const RUN_LINES = {
        generate: ['Working the prompt', 'Checking context', 'Drafting the reply'],
        continue: ['Reading tool results', 'Taking the next step', 'Updating the plan'],
        compact: ['Caching earlier steps', 'Freeing context', 'Continuing the plan'],
        thinking: ['Reasoning through the change', 'Tracing the code path', 'Weighing the options'],
        writing: ['Streaming the reply', 'Filling in the answer', 'Putting tokens on the page'],
        tool: ['Using a workspace tool', 'Checking the project', 'Collecting the result'],
        approval: ['Waiting for command approval'],
        limit: ['Round limit reached']
    };

    function $(id) { return document.getElementById(id); }

    function currentConvId() {
        return String((currentConversationIdInput && currentConversationIdInput.value) || '');
    }

    function runKey(conversationId) {
        return String(conversationId || '');
    }

    function getRun(conversationId) {
        return runs.get(runKey(conversationId)) || null;
    }

    function viewedRun() {
        return getRun(currentConvId());
    }

    function anyRuns() {
        return runs.size > 0;
    }

    function conversationName(conversationId) {
        const item = document.querySelector(`.conversation-item[data-conv-id="${conversationId}"] .name-text`);
        return (item && item.textContent) || `Chat ${conversationId}`;
    }

    function markConversationRunning(conversationId, running) {
        const item = document.querySelector(`.conversation-item[data-conv-id="${conversationId}"]`);
        if (!item) return;
        item.classList.toggle('running', !!running);
        let label = item.querySelector('.conversation-run-label');
        if (running) {
            if (!label) {
                label = document.createElement('small');
                label.className = 'conversation-run-label';
                label.textContent = 'Running';
                const info = item.querySelector('.conversation-info');
                if (info) info.appendChild(label);
            }
        } else if (label) {
            label.remove();
        }
    }

    function syncRunUi() {
        const submitBtn = $('submitBtn');
        const stopBtn = $('stopBtn');
        const overlay = $('processing-overlay');
        const viewed = viewedRun();
        const hudRun = viewed;
        if (submitBtn) submitBtn.style.display = viewed ? 'none' : '';
        if (stopBtn) stopBtn.style.display = viewed ? '' : 'none';
        if (overlay) {
            overlay.classList.toggle('active', !!hudRun);
            overlay.hidden = !hudRun;
        }
        if ($('overlay-open-run-btn')) $('overlay-open-run-btn').hidden = true;
        if (hudRun) {
            runHud = hudRun.hud;
            startRunHud();
            renderRunHud();
            renderPlan(hudRun.plan || [], true);
        } else {
            renderPlan([], false);
            renderSessionPlan(lastSessionPlan, true, { restored: true });
            if (!anyRuns()) stopRunHud();
        }
        document.querySelectorAll('.conversation-item').forEach(item => {
            markConversationRunning(item.dataset.convId, runs.has(runKey(item.dataset.convId)));
        });
    }

    function pickRunLine(kind) {
        const lines = RUN_LINES[kind] || RUN_LINES.generate;
        return lines[Math.floor(Date.now() / 2400) % lines.length];
    }

    function toolLabel(name, args) {
        const path = args && (args.path || args.command || args.query);
        const labels = {
            list_dir: 'Listing files',
            read_file: 'Reading file',
            search: 'Searching workspace',
            apply_patch: 'Staging patch',
            write_file: 'Staging write',
            append_file: 'Staging append',
            run_command: 'Running command',
            update_plan: 'Updating plan'
        };
        const label = labels[name] || name;
        return path ? `${label}: ${path}` : label;
    }

    function setHudText(el, text) {
        if (!el) return;
        const value = text == null ? '' : String(text);
        if (el.textContent !== value) el.textContent = value;
    }

    function renderRunHud() {
        const elapsed = runHud.startedAt ? (Date.now() - runHud.startedAt) / 1000 : 0;
        const outTokens = Math.max(0, Math.round(runHud.outChars / 4));
        const prefillActive = isPrefillHud(runHud);
        const promptTps = Number(runHud.promptTps);
        const speed = prefillActive && Number.isFinite(promptTps)
            ? promptTps
            : (elapsed > 0.4 ? (outTokens / elapsed) : 0);
        const used = $('budget-tokens') ? $('budget-tokens').textContent : '0';
        const windowSize = $('budget-window') ? $('budget-window').textContent : '0';
        if ($('processing-phase')) {
            setHudText($('processing-phase'), runHud.phase);
            $('processing-phase').title = runHud.phase || '';
        }
        if ($('processing-status')) {
            setHudText($('processing-status'), runHud.detail);
            $('processing-status').title = runHud.detail || '';
        }
        setHudText($('processing-elapsed'), `${elapsed.toFixed(1)}s`);
        setHudText($('processing-step'), `${runHud.round}/${runHud.maxRounds}`);
        setHudText($('processing-out'), String(outTokens));
        setHudText($('processing-speed'), `${speed.toFixed(1)} t/s`);
        setHudText($('processing-context'), `${used}/${windowSize}`);
        const overlay = $('processing-overlay');
        if (overlay && overlay.classList.contains('prefill-active') !== prefillActive) {
            overlay.classList.toggle('prefill-active', prefillActive);
        }
        if ($('processing-meter-fill')) {
            const total = Number(runHud.promptTokens) || 0;
            const processed = Number(runHud.promptProcessed) || 0;
            const pct = prefillActive && total > 0
                ? Math.max(0, Math.min(100, (processed / total) * 100))
                : Math.max(8, Math.min(100, (runHud.round / Math.max(1, runHud.maxRounds)) * 100));
            const width = `${pct}%`;
            if ($('processing-meter-fill').style.width !== width) {
                $('processing-meter-fill').style.width = width;
            }
        }
        const toolEl = $('processing-tool');
        if (toolEl) {
            const hideTool = !runHud.tool;
            if (toolEl.hidden !== hideTool) toolEl.hidden = hideTool;
            setHudText(toolEl, runHud.tool);
            toolEl.title = runHud.tool || '';
        }
        const thinkingEl = $('processing-thinking');
        if (thinkingEl) {
            const hideThinking = !runHud.thinkingLive;
            if (thinkingEl.hidden !== hideThinking) thinkingEl.hidden = hideThinking;
            setHudText(thinkingEl, runHud.thinkingLive || '');
            thinkingEl.title = runHud.thinkingLive || '';
        }
        syncAssistantWaitStatus(viewedRun());
    }

    function assistantReplyHasContent(run, contentEl) {
        if (run && (String(run.raw || '').trim() || String(run.thinking || '').trim())) return true;
        if (!contentEl) return false;
        return !!(String(contentEl.dataset.raw || '').trim() || String(contentEl.dataset.thinking || '').trim());
    }

    function clearAssistantWaitStatus(run) {
        if (!run || !run.assistantEl) return;
        const wait = run.assistantEl.querySelector('.assistant-wait-status');
        if (wait) wait.remove();
    }

    function syncAssistantWaitStatus(run) {
        if (!run || !run.assistantEl || !isViewing(run.conversationId)) return;
        const contentEl = run.assistantEl;
        if (assistantReplyHasContent(run, contentEl)) {
            clearAssistantWaitStatus(run);
            return;
        }
        const hud = hudFor(run);
        const phase = String(hud.phase || '').trim() || 'Reading prompt';
        const detail = String(hud.detail || '').trim();
        let wait = contentEl.querySelector('.assistant-wait-status');
        if (!wait) {
            contentEl.innerHTML = '';
            wait = document.createElement('div');
            wait.className = 'assistant-wait-status';
            wait.setAttribute('role', 'status');
            const phaseEl = document.createElement('div');
            phaseEl.className = 'assistant-wait-phase';
            const detailEl = document.createElement('div');
            detailEl.className = 'assistant-wait-detail';
            wait.appendChild(phaseEl);
            wait.appendChild(detailEl);
            contentEl.appendChild(wait);
        }
        const phaseEl = wait.querySelector('.assistant-wait-phase');
        const detailEl = wait.querySelector('.assistant-wait-detail');
        if (phaseEl && phaseEl.textContent !== phase) phaseEl.textContent = phase;
        if (detailEl) {
            if (detailEl.textContent !== detail) detailEl.textContent = detail;
            const hideDetail = !detail || detail === phase;
            if (detailEl.hidden !== hideDetail) detailEl.hidden = hideDetail;
        }
    }

    function makeHud() {
        return {
            startedAt: Date.now(),
            phase: 'Reading prompt',
            detail: 'Reading prompt',
            round: 1,
            maxRounds: Number(($('setting-max-tool-rounds') && $('setting-max-tool-rounds').value) || 12),
            outChars: 0,
            tool: '',
            thinkingLive: '',
            thinkingOpen: thinkingExpanded(),
            prefill: true,
            liveDetail: true,
            promptTokens: 0,
            promptProcessed: 0,
            promptCached: 0,
            promptTps: null,
            outputStarted: false
        };
    }

    function thinkingExpanded() {
        return localStorage.getItem('showThinking') !== 'false';
    }

    function thinkingSnippet(text) {
        const lines = String(text || '').split(/\n/).map(line => line.trim()).filter(Boolean);
        const last = lines[lines.length - 1] || '';
        return last.length > 160 ? `${last.slice(0, 157)}...` : last;
    }

    function startRunHud() {
        renderRunHud();
        if (runHudTimer) return;
        runHudTimer = setInterval(() => {
            const viewed = viewedRun();
            const hudRun = viewed;
            if (!hudRun) return;
            runHud = hudRun.hud;
            const cannedPhase = runHud.phase === 'Generating' || runHud.phase === 'Continuing' || runHud.phase === 'Thinking' || runHud.phase === 'Writing';
            if (!runHud.tool && !runHud.thinkingLive && !runHud.liveDetail && !isPrefillHud(runHud) && cannedPhase) {
                const kind = runHud.phase === 'Thinking' ? 'thinking' : runHud.phase === 'Writing' ? 'writing' : runHud.phase === 'Continuing' ? 'continue' : 'generate';
                runHud.detail = pickRunLine(kind);
            }
            renderRunHud();
        }, 400);
    }

    function stopRunHud() {
        if (runHudTimer) clearInterval(runHudTimer);
        runHudTimer = null;
    }

    function hudFor(run) {
        return (run && run.hud) || runHud;
    }

    function planLabel(status) {
        if (status === 'done') return 'Done';
        if (status === 'in_progress') return 'Now';
        if (status === 'cancelled') return 'Cancelled';
        return 'Next';
    }

    function planItemsHtml(tasks) {
        return (tasks || []).map(task => `<li data-status="${task.status || 'pending'}">${planLabel(task.status)}: ${task.title || ''}</li>`).join('');
    }

    function isPrefillHud(hud) {
        if (!hud) return false;
        return !!hud.prefill || hud.phase === 'Reading prompt' || hud.phase === 'Prefill';
    }

    function latestUserMessageText() {
        if (lastUserText) return lastUserText;
        const nodes = document.querySelectorAll('.user-message .message-content');
        const last = nodes[nodes.length - 1];
        return last ? String(last.textContent || '').trim() : '';
    }

    function isGreetingPlanTitle(title) {
        const text = String(title || '').trim().toLowerCase().replace(/[!?.]+$/g, '');
        if (!text) return false;
        if (/^(ok so hi|hi there|hello there|hey there)$/.test(text)) return true;
        return text.length <= 32 && /^(ok|okay|hi|hello|hey|yo|sup|thanks|thank you)(\s+(so\s+)?(hi|hello|hey|there))?$/.test(text);
    }

    function planTitleMatchesUser(title, userText) {
        const step = String(title || '').trim();
        const user = String(userText || '').trim();
        if (!step || !user) return false;
        return step === user || step === user.slice(0, 240);
    }

    function isVisibleSessionPlan(tasks, options) {
        const items = tasks || [];
        if (!items.length) return false;
        const open = items.some(task => task.status !== 'done' && task.status !== 'cancelled');
        if (!open) return false;
        if (items.length > 1) return true;
        const title = items[0] && items[0].title;
        if (isGreetingPlanTitle(title)) return false;
        const userText = (options && options.userText) || latestUserMessageText();
        if (planTitleMatchesUser(title, userText)) return false;
        return true;
    }

    function renderPlan(tasks, visible) {
        const planEl = $('processing-plan');
        if (!planEl) return;
        const items = tasks || [];
        const run = viewedRun();
        const show = visible && isVisibleSessionPlan(items, { userText: (run && run.userText) || lastUserText });
        planEl.hidden = !show;
        planEl.innerHTML = planItemsHtml(items);
        if (items.length) {
            lastSessionPlan = items;
            renderSessionPlan(items, show);
        }
    }

    function sessionPlanCollapsed() {
        return localStorage.getItem('sessionPlanCollapsed') === 'true';
    }

    function setSessionPlanCollapsed(collapsed) {
        const panel = $('session-plan');
        const toggle = $('session-plan-toggle');
        localStorage.setItem('sessionPlanCollapsed', collapsed ? 'true' : 'false');
        if (panel) panel.classList.toggle('collapsed', !!collapsed);
        if (toggle) {
            toggle.setAttribute('aria-expanded', collapsed ? 'false' : 'true');
            toggle.title = collapsed ? 'Expand task list' : 'Collapse task list';
            toggle.setAttribute('aria-label', collapsed ? 'Expand task list' : 'Collapse task list');
            const icon = toggle.querySelector('i');
            if (icon) icon.className = collapsed ? 'fas fa-chevron-right' : 'fas fa-chevron-down';
        }
    }

    function renderSessionPlan(tasks, visible, options) {
        const panel = $('session-plan');
        const list = $('session-plan-list');
        if (!panel || !list) return;
        const items = tasks || [];
        lastSessionPlan = items;
        const show = visible && isVisibleSessionPlan(items, options || {});
        panel.hidden = !show;
        list.innerHTML = planItemsHtml(items);
        setSessionPlanCollapsed(sessionPlanCollapsed());
        const statusEl = $('session-plan-status');
        if (statusEl) {
            const remaining = items.filter(task => task.status !== 'done' && task.status !== 'cancelled').length;
            statusEl.textContent = remaining ? `${remaining} open step${remaining === 1 ? '' : 's'}` : 'All steps finished';
        }
    }

    function setStatus(text, run) {
        const hud = hudFor(run || viewedRun());
        hud.detail = text || hud.detail;
        if (!run || String(run.conversationId) === currentConvId() || !viewedRun()) {
            runHud = hud;
            renderRunHud();
        }
    }

    function quietWaitSeconds(message) {
        const match = String(message || '').match(/Waiting on the model \((\d+)s quiet\)/i);
        return match ? match[1] : '';
    }

    function isReadingPromptMessage(message) {
        return /^Reading prompt/i.test(String(message || '').trim());
    }

    function outputHasStarted(hud, run) {
        if (hud && (hud.outputStarted || hud.outChars > 0 || hud.thinkingLive)) return true;
        return !!(run && (run.thinking || run.raw));
    }

    function applyPrefillFields(hud, event) {
        if (event.prompt_tokens != null) hud.promptTokens = Number(event.prompt_tokens) || 0;
        if (event.prompt_processed != null) hud.promptProcessed = Number(event.prompt_processed) || 0;
        if (event.prompt_cached != null) hud.promptCached = Number(event.prompt_cached) || 0;
        if (event.prompt_tps != null && event.prompt_tps !== '') hud.promptTps = Number(event.prompt_tps);
        hud.prefill = true;
        hud.liveDetail = true;
    }

    function keepThinkingLive(hud, run) {
        if (hud.thinkingLive) return;
        if (run && run.thinking) hud.thinkingLive = thinkingSnippet(run.thinking);
    }

    function applyStatusEvent(event, run) {
        const hud = hudFor(run);
        if (event.round) hud.round = event.round;
        if (event.max_rounds) hud.maxRounds = event.max_rounds;
        const started = outputHasStarted(hud, run);
        if (event.phase === 'prefill') {
            hud.phase = 'Reading prompt';
            hud.detail = event.message || hud.detail || 'Reading prompt';
            hud.tool = '';
            applyPrefillFields(hud, event);
            keepThinkingLive(hud, run);
        } else if (event.phase === 'continue') {
            hud.phase = 'Continuing';
            hud.detail = pickRunLine('continue');
            hud.tool = '';
            hud.prefill = false;
            hud.liveDetail = false;
        } else if (event.phase === 'waiting' || event.phase === 'retry' || event.phase === 'loop') {
            const quietSecs = quietWaitSeconds(event.message);
            const readingPrompt = isReadingPromptMessage(event.message);
            if (event.phase === 'waiting' && !started && (quietSecs || readingPrompt)) {
                hud.phase = 'Reading prompt';
                hud.detail = quietSecs ? `Reading prompt (${quietSecs}s)` : (event.message || 'Reading prompt');
                hud.tool = '';
                applyPrefillFields(hud, event);
                keepThinkingLive(hud, run);
            } else {
                hud.phase = event.phase === 'waiting' ? 'Waiting' : event.phase === 'retry' ? 'Retrying' : 'Loop guard';
                hud.detail = event.message;
                hud.tool = '';
                hud.prefill = false;
                hud.liveDetail = true;
                if (hud.thinkingLive || (run && run.thinking)) {
                    keepThinkingLive(hud, run);
                } else if (event.phase !== 'waiting') {
                    hud.thinkingLive = '';
                }
            }
        } else if (event.phase === 'tools_fallback') {
            hud.phase = 'Tool mode';
            hud.detail = event.message || 'Switching tool mode';
            hud.liveDetail = true;
        } else if (event.phase === 'compact') {
            hud.phase = 'Caching';
            hud.detail = event.message || pickRunLine('compact');
            hud.tool = '';
            hud.prefill = false;
            hud.liveDetail = true;
        } else if (event.phase === 'limit') {
            hud.phase = 'Limit';
            hud.detail = event.message || 'Round limit reached';
            hud.liveDetail = true;
        } else if (event.phase === 'generate') {
            if (!started) {
                hud.phase = 'Reading prompt';
                hud.detail = (hud.detail && /^Reading prompt/i.test(hud.detail)) ? hud.detail : 'Reading prompt';
                hud.prefill = true;
                hud.liveDetail = true;
            } else {
                hud.phase = 'Generating';
                hud.detail = pickRunLine('generate');
                hud.prefill = false;
                hud.liveDetail = false;
            }
        } else if (event.message) {
            hud.detail = event.message;
            hud.liveDetail = true;
        }
        if (run && String(run.conversationId) === currentConvId()) {
            runHud = hud;
            renderRunHud();
        }
    }

    async function stopRun(conversationId) {
        const targets = conversationId
            ? [getRun(conversationId)].filter(Boolean)
            : (viewedRun() ? [viewedRun()] : Array.from(runs.values()));
        for (const run of targets) await requestStop(run);
    }

    // Ask the server to stop first so it can save the partial reply; abort only if it never answers.
    async function requestStop(run) {
        if (!run.runId) {
            if (run.abortController) run.abortController.abort();
            return;
        }
        setTimeout(() => {
            if (runs.get(runKey(run.conversationId)) === run && run.abortController) run.abortController.abort();
        }, 8000);
        try {
            await fetch('/stop-run', {
                method: 'POST',
                headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
                body: new URLSearchParams({ run_id: run.runId })
            });
        } catch (err) {
            if (run.abortController) run.abortController.abort();
        }
    }

    async function stopAllRuns() {
        for (const run of Array.from(runs.values())) await requestStop(run);
    }

    // Command output streams into one block that sits with the tool steps and clears when the command ends.
    function showLiveCommandOutput(run, text) {
        const container = getConversationContainer();
        let live = container.querySelector('.tool-live-output');
        if (!text) {
            if (live) live.remove();
            return;
        }
        if (!live) {
            live = document.createElement('pre');
            live.className = 'tool-event tool-live-output';
            const assistantMsg = run.assistantEl && run.assistantEl.closest('.message');
            if (assistantMsg && assistantMsg.parentNode === container) container.insertBefore(live, assistantMsg);
            else container.appendChild(live);
        }
        live.textContent = text.split('\n').slice(-12).join('\n');
        container.scrollTop = container.scrollHeight;
    }

    function renderHunk(change, hunk) {
        const lines = (hunk.lines || []).map(line => {
            const cls = line.startsWith('+') ? 'diff-add' : line.startsWith('-') ? 'diff-del' : 'diff-ctx';
            return `<div class="${cls}">${CodeChatEmbed ? CodeChatEmbed.escapeHtml(line) : line}</div>`;
        }).join('');
        return `<label class="diff-hunk"><input type="checkbox" class="hunk-toggle" data-change-id="${change.id}" data-hunk-id="${hunk.id}" checked> <span>${hunk.header}</span><pre>${lines}</pre></label>`;
    }

    function reviewSidebarCollapsed() {
        const sidebar = $('review-sidebar');
        return !!(sidebar && sidebar.classList.contains('collapsed'));
    }

    function setReviewSidebarCollapsed(collapsed) {
        const sidebar = $('review-sidebar');
        const collapseBtn = $('collapse-review-sidebar');
        if (!sidebar) return;
        sidebar.classList.toggle('collapsed', !!collapsed);
        if (collapseBtn) {
            const icon = collapseBtn.querySelector('i');
            if (icon) icon.className = collapsed ? 'fas fa-chevron-left' : 'fas fa-chevron-right';
            collapseBtn.title = collapsed ? 'Expand review sidebar' : 'Collapse review sidebar';
        }
        localStorage.setItem('reviewSidebarCollapsed', collapsed ? 'true' : 'false');
    }

    function refreshReviewSidebar(options) {
        const pending = $('pending-changes-panel');
        const checkpoints = $('checkpoint-panel');
        const empty = $('review-empty');
        const countEl = $('review-count');
        const pendingCount = pending && pending.style.display !== 'none' ? pending.querySelectorAll('.pending-change').length : 0;
        const checkpointCount = checkpoints && checkpoints.style.display !== 'none' ? checkpoints.querySelectorAll('.checkpoint-item').length : 0;
        const total = pendingCount + checkpointCount;
        if (empty) empty.style.display = total ? 'none' : '';
        if (countEl) {
            countEl.hidden = !total;
            countEl.textContent = String(total);
        }
        if (options && options.open && pendingCount) setReviewSidebarCollapsed(false);
    }

    function showPendingChanges(changes) {
        const panel = $('pending-changes-panel');
        if (!panel) return;
        if (!changes || !changes.length) {
            panel.style.display = 'none';
            panel.innerHTML = '';
            refreshReviewSidebar();
            return;
        }
        panel.style.display = 'block';
        panel.innerHTML = `<div class="pending-header"><strong>Pending changes</strong><div><button class="primary-btn" id="apply-all-changes">Apply all</button></div></div>` +
            changes.map(change => `
                <div class="pending-change" data-change-id="${change.id}">
                    <div class="pending-change-header">
                        <button class="change-collapse-btn" data-change-id="${change.id}" title="Collapse / expand" aria-expanded="true"><i class="fas fa-chevron-down"></i></button>
                        <span class="change-path">${CodeChatEmbed.escapeHtml(change.path || '')}</span>
                        <div>
                            <button class="secondary-btn expand-change" data-change-id="${change.id}" title="View diff fullscreen"><i class="fas fa-expand"></i></button>
                            <button class="secondary-btn reject-change" data-change-id="${change.id}">Reject</button>
                            <button class="primary-btn apply-change" data-change-id="${change.id}">Apply selected</button>
                        </div>
                    </div>
                    <div class="change-body">
                        ${(change.hunks || []).map(hunk => renderHunk(change, hunk)).join('') || `<pre>${CodeChatEmbed.escapeHtml(change.diff || '')}</pre>`}
                    </div>
                </div>
            `).join('');

        panel.querySelector('#apply-all-changes').addEventListener('click', applyAllChanges);
        panel.querySelectorAll('.apply-change').forEach(btn => {
            btn.addEventListener('click', () => applyChange(btn.dataset.changeId));
        });
        panel.querySelectorAll('.reject-change').forEach(btn => {
            btn.addEventListener('click', () => rejectChange(btn.dataset.changeId));
        });
        panel.querySelectorAll('.change-collapse-btn').forEach(btn => {
            btn.addEventListener('click', () => {
                const wrap = btn.closest('.pending-change');
                const collapsed = wrap.classList.toggle('collapsed');
                btn.setAttribute('aria-expanded', String(!collapsed));
                btn.querySelector('i').className = collapsed ? 'fas fa-chevron-right' : 'fas fa-chevron-down';
            });
        });
        panel.querySelectorAll('.expand-change').forEach(btn => {
            btn.addEventListener('click', () => {
                const wrap = btn.closest('.pending-change');
                openDiffFullscreen(wrap);
            });
        });
        refreshReviewSidebar({ open: true });
    }

    function openDiffFullscreen(changeEl) {
        const path = (changeEl.querySelector('.change-path') || {}).textContent || 'Diff';
        const body = changeEl.querySelector('.change-body');
        const overlay = document.createElement('div');
        overlay.className = 'diff-fullscreen';
        overlay.innerHTML = `
            <div class="diff-fullscreen-header">
                <span class="diff-fullscreen-path">${CodeChatEmbed.escapeHtml(path)}</span>
                <div>
                    <button class="secondary-btn diff-fullscreen-copy" title="Copy diff"><i class="fas fa-copy"></i> Copy</button>
                    <button class="secondary-btn diff-fullscreen-close" title="Close (Esc)"><i class="fas fa-compress"></i> Close</button>
                </div>
            </div>
            <div class="diff-fullscreen-body"></div>`;
        const bodyEl = overlay.querySelector('.diff-fullscreen-body');
        bodyEl.innerHTML = body.innerHTML;
        document.body.appendChild(overlay);
        document.body.classList.add('diff-fullscreen-open');

        const close = () => {
            overlay.remove();
            document.body.classList.remove('diff-fullscreen-open');
            document.removeEventListener('keydown', onKey);
        };
        const onKey = (e) => { if (e.key === 'Escape') close(); };
        document.addEventListener('keydown', onKey);
        overlay.querySelector('.diff-fullscreen-close').addEventListener('click', close);
        overlay.addEventListener('click', (e) => { if (e.target === overlay) close(); });
        overlay.querySelector('.diff-fullscreen-copy').addEventListener('click', async () => {
            try {
                await navigator.clipboard.writeText(bodyEl.innerText);
                showToast('Diff copied', 'success', 1500);
            } catch (err) {
                showToast('Copy failed', 'error');
            }
        });
        overlay.querySelector('.diff-fullscreen-close').focus();
    }

    function selectedHunks(changeId) {
        return Array.from(document.querySelectorAll(`.hunk-toggle[data-change-id="${changeId}"]:checked`))
            .map(input => Number(input.dataset.hunkId));
    }

    async function applyChange(changeId) {
        const resp = await fetch('/apply-change', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ change_id: Number(changeId), hunk_ids: selectedHunks(changeId), conversation_id: currentConversationIdInput.value })
        });
        const data = await resp.json();
        if (data.error) { showToast(data.error, 'error'); return; }
        showToast(data.message, 'success');
        await reloadPending();
        if (currentFileTreePath) loadFileTree(currentFileTreePath);
        await reloadCheckpoints();
    }

    async function rejectChange(changeId) {
        const resp = await fetch('/reject-change', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ change_id: Number(changeId), conversation_id: currentConversationIdInput.value })
        });
        const data = await resp.json();
        if (data.error) { showToast(data.error, 'error'); return; }
        await reloadPending();
    }

    async function applyAllChanges() {
        const convId = currentConversationIdInput.value;
        const resp = await fetch('/apply-all-changes', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ conversation_id: convId })
        });
        const data = await resp.json();
        if (data.error) { showToast(data.error, 'error'); return; }
        showToast(data.message, 'success');
        await reloadPending();
        await reloadCheckpoints();
        if (currentFileTreePath) loadFileTree(currentFileTreePath);
    }

    async function reloadPending() {
        const convId = currentConversationIdInput.value;
        if (!convId) { showPendingChanges([]); return; }
        const resp = await fetch(`/pending-changes?conversation_id=${encodeURIComponent(convId)}`);
        const data = await resp.json();
        if (!resp.ok) { showToast(data.error || 'Could not load pending changes', 'error'); return; }
        showPendingChanges(data.changes || []);
    }

    function showCheckpoints(items) {
        const panel = $('checkpoint-panel');
        if (!panel) return;
        if (!items || !items.length) {
            panel.style.display = 'none';
            panel.innerHTML = '';
            refreshReviewSidebar();
            return;
        }
        const collapsed = panel.dataset.collapsed === '1';
        panel.style.display = 'block';
        panel.innerHTML = `<div class="pending-header checkpoint-header">
                <button class="collapse-toggle" aria-expanded="${collapsed ? 'false' : 'true'}" title="${collapsed ? 'Expand' : 'Collapse'} checkpoints">
                    <span class="collapse-chevron">${collapsed ? '▶' : '▼'}</span>
                </button>
                <strong>Checkpoints</strong>
                <span class="checkpoint-count">${items.length}</span>
            </div>` +
            items.slice(0, 8).map(item => `
                <div class="checkpoint-item">
                    <span>${CodeChatEmbed.escapeHtml(item.path || '')}</span>
                    <button class="secondary-btn undo-checkpoint" data-checkpoint-id="${item.id}">Undo</button>
                </div>
            `).join('');
        const body = panel.querySelectorAll('.checkpoint-item');
        body.forEach(el => { el.style.display = collapsed ? 'none' : ''; });
        const toggle = panel.querySelector('.collapse-toggle');
        if (toggle) {
            toggle.addEventListener('click', () => {
                const nowCollapsed = panel.dataset.collapsed !== '1';
                panel.dataset.collapsed = nowCollapsed ? '1' : '0';
                toggle.setAttribute('aria-expanded', nowCollapsed ? 'false' : 'true');
                toggle.title = nowCollapsed ? 'Expand' : 'Collapse';
                toggle.querySelector('.collapse-chevron').textContent = nowCollapsed ? '▶' : '▼';
                body.forEach(el => { el.style.display = nowCollapsed ? 'none' : ''; });
            });
        }
        panel.querySelectorAll('.undo-checkpoint').forEach(btn => {
            btn.addEventListener('click', () => undoCheckpoint(btn.dataset.checkpointId));
        });
        refreshReviewSidebar();
    }

    async function reloadCheckpoints() {
        const convId = currentConversationIdInput.value;
        if (!convId) { showCheckpoints([]); return; }
        const resp = await fetch(`/checkpoints?conversation_id=${encodeURIComponent(convId)}`);
        const data = await resp.json();
        if (!resp.ok) { showToast(data.error || 'Could not load checkpoints', 'error'); return; }
        showCheckpoints(data.checkpoints || []);
    }

    async function undoCheckpoint(checkpointId) {
        const resp = await fetch('/undo-checkpoint', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ checkpoint_id: Number(checkpointId), conversation_id: currentConversationIdInput.value })
        });
        const data = await resp.json();
        if (data.error) { showToast(data.error, 'error'); return; }
        showToast(data.message, 'success');
        if (currentFileTreePath) loadFileTree(currentFileTreePath);
        await reloadCheckpoints();
    }

    async function refreshBudget() {
        const convId = currentConversationIdInput.value;
        const resp = await fetch(`/context-budget?conversation_id=${encodeURIComponent(convId || '')}`);
        const data = await resp.json();
        if ($('budget-tokens')) $('budget-tokens').textContent = data.used_tokens || 0;
        if ($('budget-window')) $('budget-window').textContent = data.context_window || 0;
    }

    function isViewing(conversationId) {
        return currentConvId() === runKey(conversationId);
    }

    function appendStreamingMessage(role) {
        const container = getConversationContainer();
        const welcome = container.querySelector('.welcome-screen');
        if (welcome) welcome.remove();
        const message = createMessageElement({
            role,
            content: '',
            formatted_time: new Date().toLocaleTimeString()
        });
        const contentEl = message.querySelector('.message-content');
        contentEl.dataset.raw = '';
        container.appendChild(message);
        container.scrollTop = container.scrollHeight;
        return contentEl;
    }

    function renderThinking(contentEl) {
        const thinking = contentEl.dataset.thinking || '';
        const existing = contentEl.querySelector('.thinking-block');
        const wasOpen = existing ? existing.open : thinkingExpanded();
        if (!thinking) {
            if (existing) existing.remove();
            return;
        }
        const open = contentEl.dataset.thinkingLive === 'true' ? true : wasOpen;
        if (existing) {
            existing.open = open;
            const pre = existing.querySelector('pre');
            if (pre) {
                if (pre.textContent !== thinking) pre.textContent = thinking;
                pre.scrollTop = pre.scrollHeight;
            }
            if (existing !== contentEl.firstChild) contentEl.insertBefore(existing, contentEl.firstChild);
            return;
        }
        const think = document.createElement('details');
        think.className = 'thinking-block';
        think.open = open;
        think.innerHTML = '<summary>Thinking</summary><pre></pre>';
        think.querySelector('pre').textContent = thinking;
        contentEl.insertBefore(think, contentEl.firstChild);
        const pre = think.querySelector('pre');
        pre.scrollTop = pre.scrollHeight;
    }

    function bindInlineCodeButtons(rootEl) {
        if (!rootEl) return;
        rootEl.querySelectorAll('.inline-apply-btn').forEach(btn => {
            if (btn.dataset.bound === '1') return;
            btn.dataset.bound = '1';
            btn.addEventListener('click', () => {
                const block = btn.closest('.rich-preview-block') || btn.closest('.inline-code-block');
                const codeEl = block && block.querySelector('code');
                const path = btn.dataset.path;
                if (codeEl && typeof applyCodeToFile === 'function') applyCodeToFile(codeEl.textContent, path);
            });
        });
        rootEl.querySelectorAll('.inline-copy-btn').forEach(btn => {
            if (btn.dataset.bound === '1') return;
            btn.dataset.bound = '1';
            btn.addEventListener('click', async () => {
                const block = btn.closest('.rich-preview-block') || btn.closest('.inline-code-block');
                const codeEl = block && block.querySelector('code');
                if (!codeEl) return;
                try {
                    await navigator.clipboard.writeText(codeEl.textContent);
                    btn.innerHTML = '<i class="fas fa-check"></i>';
                    setTimeout(() => { btn.innerHTML = '<i class="fas fa-copy"></i>'; }, 2000);
                } catch (e) { console.error('Copy failed:', e); }
            });
        });
    }

    function cancelStreamingPaint(run) {
        if (!run || !run.streamPaintRaf) return;
        cancelAnimationFrame(run.streamPaintRaf);
        run.streamPaintRaf = 0;
    }

    function paintStreamingPlainText(contentEl) {
        if (!contentEl) return;
        const raw = contentEl.dataset.raw || '';
        const wait = contentEl.querySelector('.assistant-wait-status');
        if (wait && (String(raw).trim() || String(contentEl.dataset.thinking || '').trim())) wait.remove();
        Array.from(contentEl.childNodes).forEach(node => {
            if (node.nodeType !== 1) {
                node.remove();
                return;
            }
            if (!node.classList.contains('thinking-block')
                && !node.classList.contains('streaming-plain')
                && !node.classList.contains('assistant-wait-status')) {
                node.remove();
            }
        });
        let streamEl = contentEl.querySelector('.streaming-plain');
        if (!raw) {
            if (streamEl) streamEl.remove();
            return;
        }
        if (!streamEl) {
            streamEl = document.createElement('div');
            streamEl.className = 'streaming-plain';
            contentEl.appendChild(streamEl);
        }
        if (streamEl.textContent !== raw) streamEl.textContent = raw;
        const container = getConversationContainer();
        if (container) container.scrollTop = container.scrollHeight;
    }

    function renderFinishedAssistant(contentEl, raw, thinking) {
        if (!contentEl) return;
        contentEl.dataset.raw = raw || '';
        if (thinking != null) contentEl.dataset.thinking = thinking;
        contentEl.innerHTML = formatMessageContent(contentEl.dataset.raw);
        renderThinking(contentEl);
        if (window.CodeChatEmbed) CodeChatEmbed.hydrate(contentEl);
        bindInlineCodeButtons(contentEl);
    }

    function updateStreamingContent(contentEl, extra, run) {
        if (run) run.raw = (run.raw || '') + extra;
        if (!contentEl) return;
        contentEl.dataset.raw = run ? run.raw : ((contentEl.dataset.raw || '') + extra);
        if (String(contentEl.dataset.raw || '').trim() || String(contentEl.dataset.thinking || '').trim()) {
            const wait = contentEl.querySelector('.assistant-wait-status');
            if (wait) wait.remove();
        }
        if (run) {
            if (run.streamPaintRaf) return;
            run.streamPaintRaf = requestAnimationFrame(() => {
                run.streamPaintRaf = 0;
                paintStreamingPlainText(run.assistantEl || contentEl);
            });
            return;
        }
        paintStreamingPlainText(contentEl);
    }

    function localAttachments() {
        const staged = (window.CodeChatAttachments && CodeChatAttachments.staged)
            ? CodeChatAttachments.staged()
            : [];
        const picked = Array.from(fileInput.files || []).map(file => {
            const type = file.type || '';
            let kind = 'binary';
            if (type.startsWith('image/')) kind = 'image';
            else if (type.startsWith('video/')) kind = 'video';
            else if (type.startsWith('audio/')) kind = 'audio';
            else if (type === 'application/pdf' || file.name.toLowerCase().endsWith('.pdf')) kind = 'pdf';
            else kind = 'text';
            return {
                name: file.name,
                kind,
                url: kind === 'image' || kind === 'video' || kind === 'audio' || kind === 'pdf'
                    ? URL.createObjectURL(file)
                    : ''
            };
        });
        return staged.concat(picked);
    }

    function toolResultSummary(name, args, result) {
        const label = toolLabel(name, args || {});
        if (!result) return label;
        if (result.ok === false) return `${label} failed${result.error ? `: ${result.error}` : ''}`;
        const extra = result.path || result.command || '';
        if (extra && !label.includes(extra)) return `${label}: ${extra} finished`;
        return `${label} finished`;
    }

    function appendToolEvent(text, run, failed) {
        if (run) run.toolEvents.push({ text, failed: !!failed });
        if (run && !isViewing(run.conversationId)) return;
        const container = getConversationContainer();
        const el = document.createElement('div');
        el.className = failed ? 'tool-event tool-event-fail' : 'tool-event';
        el.textContent = text;
        const assistantMsg = run && run.assistantEl && run.assistantEl.closest('.message');
        if (assistantMsg && assistantMsg.parentNode === container) {
            container.insertBefore(el, assistantMsg);
        } else {
            container.appendChild(el);
        }
        container.scrollTop = container.scrollHeight;
    }

    function waitForApproval(event, run) {
        return new Promise(resolve => {
            const modal = $('approval-modal');
            const payload = event && typeof event === 'object' ? event : { command: event };
            if ($('approval-tool')) $('approval-tool').textContent = payload.tool || '';
            if ($('approval-reason')) $('approval-reason').textContent = payload.reason || '';
            if ($('approval-args-preview')) $('approval-args-preview').textContent = payload.args_preview || '';
            $('approval-command').textContent = payload.command || '';
            if ($('approval-arguments')) {
                try {
                    $('approval-arguments').textContent = JSON.stringify(payload.arguments || {}, null, 2);
                } catch (err) {
                    $('approval-arguments').textContent = '';
                }
            }
            modal.style.display = 'flex';
            $('approval-accept').focus();
            const finish = async (approved) => {
                modal.style.display = 'none';
                modal.onclick = null;
                document.removeEventListener('keydown', onKey);
                $('approval-accept').onclick = null;
                $('approval-reject').onclick = null;
                await fetch('/approve-command', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ run_id: run && run.runId, approved })
                });
                resolve(approved);
            };
            const onKey = (e) => { if (e.key === 'Escape') finish(false); };
            $('approval-accept').onclick = () => finish(true);
            $('approval-reject').onclick = () => finish(false);
            modal.onclick = (e) => { if (e.target === modal) finish(false); };
            document.addEventListener('keydown', onKey);
        });
    }

    function askConcurrentRun() {
        return new Promise(resolve => {
            const modal = $('concurrent-run-modal');
            if (!modal) {
                resolve('confirm');
                return;
            }
            modal.style.display = 'flex';
            const finish = (choice) => {
                modal.style.display = 'none';
                $('concurrent-run-confirm').onclick = null;
                $('concurrent-run-stop').onclick = null;
                modal.onclick = null;
                document.removeEventListener('keydown', onKey);
                resolve(choice);
            };
            const onKey = (e) => { if (e.key === 'Escape') finish('cancel'); };
            $('concurrent-run-confirm').onclick = () => finish('confirm');
            $('concurrent-run-stop').onclick = () => finish('stop');
            modal.onclick = (e) => { if (e.target === modal) finish('cancel'); };
            document.addEventListener('keydown', onKey);
        });
    }

    function restoreRunView(run) {
        if (!run || !isViewing(run.conversationId)) return;
        const container = getConversationContainer();
        run.toolEvents.forEach(item => {
            const text = typeof item === 'string' ? item : (item && item.text) || '';
            const el = document.createElement('div');
            el.className = item && item.failed ? 'tool-event tool-event-fail' : 'tool-event';
            el.textContent = text;
            container.appendChild(el);
        });
        run.assistantEl = appendStreamingMessage('assistant');
        run.assistantEl.dataset.thinking = run.thinking || '';
        run.assistantEl.dataset.thinkingLive = 'true';
        run.assistantEl.dataset.raw = run.raw || '';
        cancelStreamingPaint(run);
        if (run.raw) {
            paintStreamingPlainText(run.assistantEl);
            run.assistantEl.dataset.thinkingLive = 'true';
            renderThinking(run.assistantEl);
        } else {
            renderThinking(run.assistantEl);
        }
        syncAssistantWaitStatus(run);
        container.scrollTop = container.scrollHeight;
    }

    function onConversationShown(conversationId) {
        runs.forEach(run => {
            if (String(run.conversationId) !== String(conversationId)) run.assistantEl = null;
        });
        const run = getRun(conversationId);
        if (run) restoreRunView(run);
        syncRunUi();
        refreshBudget();
        reloadPending();
        reloadCheckpoints();
    }

    async function handleFormSubmit(submitEvent) {
        submitEvent.preventDefault();
        if (runtimeBusy) {
            showToast('Wait for the model reload to finish', 'warning');
            return;
        }
        const form = submitEvent.target;
        const formData = new FormData(form);
        const prompt = formData.get('prompt') || '';
        const attached = (window.CodeChatAttachments && CodeChatAttachments.count)
            ? CodeChatAttachments.count()
            : (fileInput.files && fileInput.files.length);
        if (!prompt.trim() && !attached) return;

        if (viewedRun()) {
            showToast('This chat already has a run in progress', 'warning');
            return;
        }
        if (anyRuns()) {
            const choice = await askConcurrentRun();
            if (choice === 'stop') {
                await stopAllRuns();
                return;
            }
            if (choice !== 'confirm') return;
        }

        try {
            if (!currentConversationIdInput.value) {
                const newName = generateConversationName(prompt || (fileInput.files[0] && fileInput.files[0].name) || 'New Chat');
                const body = new URLSearchParams({ name: newName });
                if (currentWorkspacePath) body.append('workspace_path', currentWorkspacePath);
                if (window.CodeChatPrivacy) {
                    await CodeChatPrivacy.persistModeIfNeeded();
                    body.append('mode', CodeChatPrivacy.selectedMode());
                    CodeChatPrivacy.appendConnectedConfirm(body);
                }
                const resp = await fetch('/new-conversation', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
                    body
                });
                const data = await resp.json();
                if (!resp.ok) throw new Error(data.error || 'Failed to create new conversation');
                currentConversationIdInput.value = data.conversation_id;
                insertConversationListItem(createConversationListItem(data));
                if (window.CodeChatPrivacy) CodeChatPrivacy.applyConversation({ mode: data.mode, messages: [] });
            }
        } catch (e) {
            showToast(e.message || 'Failed to create new conversation', 'error');
            return;
        }

        const convId = currentConvId();
        if (getRun(convId)) {
            showToast('This chat already has a run in progress', 'warning');
            return;
        }

        const run = {
            conversationId: convId,
            runId: '',
            abortController: new AbortController(),
            assistantEl: null,
            raw: '',
            thinking: '',
            streamPaintRaf: 0,
            toolEvents: [],
            plan: [],
            userText: String(prompt || '').trim(),
            hud: makeHud()
        };
        lastUserText = String(prompt || '').trim();
        runs.set(runKey(convId), run);
        formData.set('conversation_id', convId);
        if (window.CodeChatAttachments) CodeChatAttachments.appendTo(formData);
        if (window.CodeChatPrivacy) {
            try {
                await CodeChatPrivacy.persistModeIfNeeded();
                CodeChatPrivacy.appendConnectedConfirm(formData);
            } catch (err) {
                showToast(err.message || 'Could not store chat mode', 'error');
                runs.delete(runKey(convId));
                return;
            }
        }
        const planToggle = $('plan-mode-toggle');
        if (planToggle && planToggle.checked) formData.set('plan_mode', '1');
        const userContent = prompt || '[Attachment]';
        getConversationContainer().appendChild(createMessageElement({
            role: 'user',
            content: userContent,
            formatted_time: new Date().toLocaleTimeString(),
            metadata: { attachments: localAttachments() }
        }));
        run.assistantEl = appendStreamingMessage('assistant');
        run.assistantEl.dataset.thinking = '';
        syncAssistantWaitStatus(run);
        const privateToggle = $('private-mode-toggle');
        const planWasOn = planToggle && planToggle.checked;
        const privateWasOn = !privateToggle || privateToggle.checked;
        form.reset();
        if (privateToggle) privateToggle.checked = privateWasOn;
        if (planToggle) planToggle.checked = !!planWasOn;
        if (window.CodeChatAttachments) CodeChatAttachments.clear();
        else fileNameSpan.textContent = 'Attach File';
        syncRunUi();
        setStatus('Agent is working...', run);

        try {
            let resp = await fetch('/process', { method: 'POST', body: formData, signal: run.abortController.signal });
            if (resp.status === 409) {
                let conflict = {};
                try { conflict = await resp.json(); } catch (parseErr) { conflict = {}; }
                if (conflict.workspace_warning && window.CodeChatPrivacy) {
                    const confirmed = await CodeChatPrivacy.confirmWorkspace(conflict.workspace_warning);
                    if (!confirmed) throw new Error(conflict.error || 'Workspace confirmation cancelled');
                    formData.set('confirm_workspace', '1');
                    resp = await fetch('/process', { method: 'POST', body: formData, signal: run.abortController.signal });
                } else {
                    throw new Error(conflict.error || 'This chat already has a run in progress');
                }
            }
            if (!resp.ok || !resp.body) {
                let message = 'Failed to process request';
                try {
                    const err = await resp.json();
                    if (err && err.error) message = err.error;
                } catch (parseErr) { /* keep default */ }
                throw new Error(message);
            }
            if (window.CodeChatPrivacy) CodeChatPrivacy.lockAfterMessage();

            const reader = resp.body.getReader();
            const decoder = new TextDecoder();
            let buffer = '';
            let completed = null;

            while (true) {
                const { value, done } = await reader.read();
                if (done) break;
                buffer += decoder.decode(value, { stream: true });
                const parts = buffer.split('\n\n');
                buffer = parts.pop();
                for (const part of parts) {
                    const line = part.split('\n').find(item => item.startsWith('data: '));
                    if (!line) continue;
                    const event = JSON.parse(line.slice(6));
                    const viewing = isViewing(convId);
                    if (event.type === 'run') run.runId = event.run_id;
                    if (event.type === 'status') {
                        applyStatusEvent(event, run);
                        if (event.phase === 'compact') {
                            run.hud.phase = 'Caching';
                            run.hud.detail = event.message || pickRunLine('compact');
                            if (viewing) {
                                runHud = run.hud;
                                renderRunHud();
                            }
                        }
                    }
                    if (event.type === 'token') {
                        run.hud.outChars += (event.text || '').length;
                        run.hud.phase = 'Writing';
                        run.hud.detail = 'Streaming the reply';
                        run.hud.tool = '';
                        run.hud.prefill = false;
                        run.hud.liveDetail = true;
                        run.hud.outputStarted = true;
                        run.hud.thinkingLive = thinkingSnippet(run.thinking);
                        if (viewing) {
                            runHud = run.hud;
                            renderRunHud();
                        }
                        if (viewing && run.assistantEl) clearAssistantWaitStatus(run);
                        updateStreamingContent(viewing ? run.assistantEl : null, event.text, run);
                    }
                    if (event.type === 'thinking') {
                        run.hud.phase = 'Thinking';
                        run.thinking = (run.thinking || '') + event.text;
                        run.hud.thinkingLive = thinkingSnippet(run.thinking);
                        run.hud.detail = run.hud.thinkingLive || 'Thinking';
                        run.hud.tool = '';
                        run.hud.prefill = false;
                        run.hud.liveDetail = true;
                        run.hud.outputStarted = true;
                        if (viewing && run.assistantEl) {
                            runHud = run.hud;
                            renderRunHud();
                            run.assistantEl.dataset.thinking = run.thinking;
                            run.assistantEl.dataset.thinkingLive = 'true';
                            clearAssistantWaitStatus(run);
                            renderThinking(run.assistantEl);
                            getConversationContainer().scrollTop = getConversationContainer().scrollHeight;
                        }
                    }
                    if (event.type === 'tool_start') {
                        if (event.round) run.hud.round = event.round;
                        if (event.max_rounds) run.hud.maxRounds = event.max_rounds;
                        run.hud.phase = 'Tool';
                        run.hud.tool = toolLabel(event.name, event.arguments || {});
                        run.hud.detail = run.hud.tool;
                        run.hud.prefill = false;
                        run.hud.liveDetail = true;
                        run.hud.thinkingLive = thinkingSnippet(run.thinking);
                        if (viewing) {
                            runHud = run.hud;
                            renderRunHud();
                        }
                        appendToolEvent(run.hud.tool, run, false);
                    }
                    if (event.type === 'tool_result') {
                        if (viewing) showLiveCommandOutput(run, '');
                        const failed = !!(event.result && event.result.ok === false);
                        const summary = toolResultSummary(event.name, event.arguments || {}, event.result || {});
                        run.hud.tool = summary;
                        run.hud.detail = summary;
                        if (viewing) {
                            runHud = run.hud;
                            renderRunHud();
                        }
                        appendToolEvent(summary, run, failed);
                        if (event.pending_changes && viewing) showPendingChanges(event.pending_changes);
                    }
                    if (event.type === 'tool_output') {
                        const text = [event.stdout, event.stderr].filter(Boolean).join('\n').trim();
                        const tail = text.split('\n').slice(-3).join('\n');
                        run.hud.phase = 'Command';
                        run.hud.detail = `${event.seconds}s${tail ? ' · ' + tail.split('\n').pop().slice(0, 120) : ''}`;
                        if (viewing) {
                            runHud = run.hud;
                            renderRunHud();
                            showLiveCommandOutput(run, text);
                        }
                    }
                    if (event.type === 'approval_required') {
                        run.hud.phase = 'Approval';
                        run.hud.detail = 'Waiting for command approval';
                        if (viewing) {
                            runHud = run.hud;
                            renderRunHud();
                        }
                        await waitForApproval(event, run);
                    }
                    if (event.type === 'privacy_warning' && window.CodeChatPrivacy) {
                        CodeChatPrivacy.showPrivacyWarning(event.message);
                    }
                    if (event.type === 'plan') {
                        run.plan = event.tasks || [];
                        lastSessionPlan = run.plan;
                        const showPlan = isVisibleSessionPlan(run.plan, { userText: run.userText || lastUserText });
                        if (showPlan && run.plan.some(task => task.status !== 'done') && !isPrefillHud(run.hud) && !run.hud.thinkingLive) {
                            run.hud.detail = 'Working the remaining plan';
                            run.hud.liveDetail = true;
                        }
                        if (viewing) {
                            renderPlan(run.plan, true);
                            runHud = run.hud;
                            renderRunHud();
                        }
                    }
                    if (event.type === 'budget' && viewing) {
                        if ($('budget-tokens')) $('budget-tokens').textContent = event.used_tokens || 0;
                        if ($('budget-window')) $('budget-window').textContent = event.context_window || 0;
                        runHud = run.hud;
                        renderRunHud();
                    }
                    if (event.type === 'error') throw new Error(event.error);
                    if (event.type === 'stopped') {
                        showToast('Generation stopped', 'warning');
                    }
                    if (event.type === 'complete') completed = event;
                }
            }

            const viewing = isViewing(convId);
            if (completed) {
                run.raw = completed.response || run.raw || '';
                run.thinking = completed.thinking || run.thinking || '';
                if (viewing && run.assistantEl) {
                    cancelStreamingPaint(run);
                    renderFinishedAssistant(run.assistantEl, run.raw, run.thinking);
                    if (completed.artifacts && completed.artifacts.length) {
                        completed.artifacts.forEach((artifact, index) => {
                            getConversationContainer().appendChild(createCodeArtifact(
                                artifact.content, artifact.language, artifact.file_path,
                                index === completed.artifacts.length - 1
                            ));
                        });
                    }
                    showPendingChanges(completed.pending_changes || []);
                    updateTokenCounters(completed.total_tokens);
                    renderSessionPlan(completed.plan || (completed.session && completed.session.plan) || [], true, { userText: run.userText || lastUserText });
                    await reloadCheckpoints();
                    await refreshBudget();
                    if (window.CodeChatPrivacy && completed.mode) {
                        CodeChatPrivacy.applyConversation({ mode: completed.mode, messages: [{}] });
                    }
                } else if (viewing && typeof loadConversation === 'function') {
                    await loadConversation(convId);
                } else {
                    showToast(`${conversationName(convId)} finished`, 'success');
                }
                if (completed.stopped) showToast('Generation stopped', 'warning');
                if (completed.cutoff) showToast('Plan unfinished. Reply continue to resume the remaining steps.', 'warning');
            } else if ((run.raw || '').trim()) {
                if (viewing && run.assistantEl) {
                    cancelStreamingPaint(run);
                    renderFinishedAssistant(run.assistantEl, run.raw, run.thinking);
                }
                showToast('Kept the streamed output after the run ended', 'warning');
            } else {
                throw new Error('The run ended with no output.');
            }
        } catch (e) {
            const viewing = isViewing(convId);
            if (e.name !== 'AbortError') {
                if ((run.raw || '').trim()) {
                    if (viewing && run.assistantEl) {
                        cancelStreamingPaint(run);
                        renderFinishedAssistant(run.assistantEl, run.raw, run.thinking);
                    }
                    showToast(e.message || 'Kept the streamed output', 'warning');
                } else if (viewing) {
                    getConversationContainer().appendChild(createMessageElement({
                        role: 'error',
                        content: e.message,
                        formatted_time: new Date().toLocaleTimeString()
                    }));
                } else {
                    showToast(e.message || 'Background run failed', 'error');
                }
            }
        } finally {
            cancelStreamingPaint(run);
            clearAssistantWaitStatus(run);
            runs.delete(runKey(convId));
            markConversationRunning(convId, false);
            syncRunUi();
        }
    }

    async function applyContextUi(data) {
        const loaded = data.server_context || data.context_window || 16384;
        const modelId = data.model_id || data.model || '';
        if (window.CodeChatPrivacy) {
            await CodeChatPrivacy.populateRuntimeChoices(data);
        }
        if ($('context-size-select')) $('context-size-select').value = String(data.context_window || loaded);
        if ($('setting-context-window')) $('setting-context-window').value = String(data.context_window || loaded);
        if ($('model-select') && modelId) $('model-select').value = modelId;
        if ($('setting-local-model') && modelId) $('setting-local-model').value = modelId;
        if ($('budget-window')) $('budget-window').textContent = loaded;
        const badge = document.querySelector('.model-badge');
        if (badge && (data.model_alias || data.model)) badge.textContent = data.model_alias || data.model;
        if ($('setting-context-status')) {
            const modelText = data.server_model || data.model_alias || '—';
            const visionText = data.vision_detected ? 'vision' : 'text';
            const videoText = data.video_detected ? ' + video' : '';
            $('setting-context-status').textContent = data.server_ready
                ? `Loaded: ${modelText} / ${data.server_context} / ${visionText}${videoText}`
                : 'Loaded: —';
        }
    }

    async function refreshRuntime() {
        const resp = await fetch('/runtime/status');
        const data = await resp.json();
        await applyContextUi(data);
        return data;
    }

    function setRuntimeBusy(busy, message) {
        runtimeBusy = !!busy;
        document.body.classList.toggle('runtime-busy', runtimeBusy);
        const overlay = $('runtime-overlay');
        if (overlay) {
            overlay.classList.toggle('active', runtimeBusy);
            overlay.setAttribute('aria-busy', runtimeBusy ? 'true' : 'false');
        }
        if ($('runtime-overlay-status') && message) $('runtime-overlay-status').textContent = message;
        ['context-size-select', 'setting-context-window', 'model-select', 'setting-local-model', 'prompt', 'submitBtn', 'file', 'settings-save'].forEach(id => {
            if ($(id)) $(id).disabled = runtimeBusy;
        });
    }

    function runInProgress() {
        return anyRuns();
    }

    async function waitForRuntimeReady() {
        if (runtimePollTimer) return;
        setRuntimeBusy(true, 'Reloading model');
        runtimePollTimer = setInterval(async () => {
            try {
                const data = await refreshRuntime();
                if (data && !data.reloading) {
                    clearInterval(runtimePollTimer);
                    runtimePollTimer = null;
                    setRuntimeBusy(false);
                }
            } catch (err) {
                /* keep the lock until the server answers */
            }
        }, 1000);
    }

    async function reloadContext(contextWindow) {
        if (runInProgress()) {
            showToast('Stop the current run before reloading', 'warning');
            await refreshRuntime();
            return null;
        }
        setRuntimeBusy(true, 'Reloading context');
        try {
            const resp = await fetch('/runtime/context', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ context_window: contextWindow })
            });
            const data = await resp.json();
            if (!resp.ok) {
                showToast(data.error || 'Context reload failed', 'error');
                await refreshRuntime();
                return null;
            }
            await applyContextUi(data);
            if ($('setting-max-tokens') && data.max_tokens) $('setting-max-tokens').value = data.max_tokens;
            if ($('setting-model') && data.model) $('setting-model').value = data.model;
            showToast(`Context ${data.server_context}`, 'success');
            refreshBudget();
            return data;
        } catch (err) {
            showToast('Context reload failed', 'error');
            await refreshRuntime();
            return null;
        } finally {
            setRuntimeBusy(false);
        }
    }

    async function reloadModel(modelId) {
        if (runInProgress()) {
            showToast('Stop the current run before reloading', 'warning');
            await refreshRuntime();
            return null;
        }
        setRuntimeBusy(true, 'Reloading model');
        try {
            const resp = await fetch('/runtime/model', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ model_id: modelId })
            });
            const data = await resp.json();
            if (!resp.ok) {
                showToast(data.error || 'Model reload failed', 'error');
                await refreshRuntime();
                return null;
            }
            await applyContextUi(data);
            if ($('setting-model') && data.model) $('setting-model').value = data.model;
            showToast(data.model_alias || data.model_id, 'success');
            refreshBudget();
            return data;
        } catch (err) {
            showToast('Model reload failed', 'error');
            await refreshRuntime();
            return null;
        } finally {
            setRuntimeBusy(false);
        }
    }

    async function openSettings() {
        const resp = await fetch('/settings');
        const data = await resp.json();
        $('setting-base-url').value = data.base_url || '';
        $('setting-model').value = data.model || '';
        if ($('setting-local-model') && data.model_id) $('setting-local-model').value = data.model_id;
        $('setting-api-key').value = '';
        $('setting-temperature').value = data.temperature;
        $('setting-max-tokens').value = data.max_tokens;
        $('setting-context-window').value = data.context_window;
        $('setting-max-tool-rounds').value = data.max_tool_rounds;
        $('setting-command-timeout').value = data.command_timeout_sec;
        $('setting-vision-mode').value = data.vision_mode || 'auto';
        if ($('setting-show-thinking')) $('setting-show-thinking').checked = data.show_thinking !== false;
        if ($('setting-searxng-url')) $('setting-searxng-url').value = data.searxng_url || '';
        if ($('setting-max-tool-schema-tokens')) $('setting-max-tool-schema-tokens').value = data.max_tool_schema_tokens || '';
        if ($('setting-source-roots')) $('setting-source-roots').value = data.source_roots || '';
        if (window.CodeChatPrivacy) CodeChatPrivacy.populateRuntimeChoices(data);
        localStorage.setItem('showThinking', data.show_thinking === false ? 'false' : 'true');
        await applyContextUi(data);
        $('settings-modal').style.display = 'flex';
        const badge = document.querySelector('.model-badge');
        if (badge) badge.textContent = data.model || '';
    }

    async function saveSettings() {
        const payload = {
            base_url: $('setting-base-url').value,
            model: (() => {
                const typed = $('setting-model') ? $('setting-model').value : '';
                const local = $('setting-local-model') ? $('setting-local-model').value : '';
                const privateChat = window.CodeChatPrivacy && CodeChatPrivacy.isPrivate();
                if (!privateChat && typed && typed !== local) return typed;
                return local || typed;
            })(),
            temperature: $('setting-temperature').value,
            max_tokens: $('setting-max-tokens').value,
            context_window: $('setting-context-window').value,
            max_tool_rounds: $('setting-max-tool-rounds').value,
            command_timeout_sec: $('setting-command-timeout').value,
            vision_mode: $('setting-vision-mode').value,
            show_thinking: $('setting-show-thinking') ? $('setting-show-thinking').checked : true,
            searxng_url: $('setting-searxng-url') ? $('setting-searxng-url').value : '',
            max_tool_schema_tokens: $('setting-max-tool-schema-tokens') ? $('setting-max-tool-schema-tokens').value : '',
            source_roots: $('setting-source-roots') ? $('setting-source-roots').value : ''
        };
        localStorage.setItem('showThinking', payload.show_thinking ? 'true' : 'false');
        document.querySelectorAll('.thinking-block').forEach(block => { block.open = !!payload.show_thinking; });
        if ($('setting-api-key').value) payload.api_key = $('setting-api-key').value;
        const currentModel = $('model-select') ? $('model-select').value : '';
        const currentContext = $('context-size-select') ? $('context-size-select').value : '';
        const willReload = (payload.model && payload.model !== currentModel)
            || (payload.context_window && String(payload.context_window) !== String(currentContext));
        if (willReload && runInProgress()) {
            showToast('Stop the current run before reloading', 'warning');
            return;
        }
        if (willReload) setRuntimeBusy(true, 'Reloading model');
        try {
            const resp = await fetch('/settings', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload)
            });
            const data = await resp.json();
            if (!resp.ok) {
                showToast(data.error || 'Settings save failed', 'error');
                return;
            }
            $('settings-modal').style.display = 'none';
            const badge = document.querySelector('.model-badge');
            if (badge) badge.textContent = data.model || '';
            await applyContextUi(data);
            showToast('Settings saved', 'success');
            refreshBudget();
        } catch (err) {
            showToast('Settings save failed', 'error');
        } finally {
            if (willReload) setRuntimeBusy(false);
        }
    }

    async function addSourceFolder() {
        try {
            const resp = await fetch('/pick-folder', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ purpose: 'source_root' })
            });
            const data = await resp.json().catch(() => ({}));
            if (data.cancelled) return;
            if (!resp.ok || !data.path) {
                showToast(data.error || 'Could not add source folder', 'error');
                return;
            }
            const box = $('setting-source-roots');
            if (!box) return;
            const current = box.value.split(/\n+/).map(line => line.trim()).filter(Boolean);
            if (!current.includes(data.path)) current.push(data.path);
            box.value = current.join('\n');
            const saved = await fetch('/settings', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ source_roots: box.value })
            });
            const savedData = await saved.json().catch(() => ({}));
            if (!saved.ok) {
                showToast(savedData.error || 'Could not save source folder', 'error');
                return;
            }
            if (savedData.source_roots != null) box.value = savedData.source_roots;
            showToast('Source folder saved', 'success');
        } catch (err) {
            showToast(err.message || 'Could not add source folder', 'error');
        }
    }

    async function pollWorkspace() {
        if (!currentWorkspacePath) return;
        const convId = currentConversationIdInput.value || '';
        const resp = await fetch(`/workspace-revision?workspace=${encodeURIComponent(currentWorkspacePath)}&conversation_id=${encodeURIComponent(convId)}`);
        const data = await resp.json();
        if (watchRevision && data.revision !== watchRevision) {
            if (currentFileTreePath) loadFileTree(currentFileTreePath);
            if (data.refreshed_contexts && data.refreshed_contexts.length) loadContextFiles();
        }
        watchRevision = data.revision || 0;
    }

    function initialize() {
        const stopBtn = $('stopBtn');
        const overlayStop = $('overlay-stop-btn');
        if (stopBtn) stopBtn.addEventListener('click', () => stopRun());
        if (overlayStop) overlayStop.addEventListener('click', () => stopRun());
        if ($('overlay-open-run-btn')) {
            $('overlay-open-run-btn').addEventListener('click', () => {
                const hudRun = Array.from(runs.values())[0];
                if (hudRun && typeof loadConversation === 'function') loadConversation(hudRun.conversationId);
            });
        }
        const reviewCollapsed = localStorage.getItem('reviewSidebarCollapsed') === 'true';
        setReviewSidebarCollapsed(reviewCollapsed);
        if ($('collapse-review-sidebar')) {
            $('collapse-review-sidebar').addEventListener('click', () => {
                setReviewSidebarCollapsed(!reviewSidebarCollapsed());
            });
        }
        if ($('toggle-review-sidebar')) {
            $('toggle-review-sidebar').addEventListener('click', () => {
                setReviewSidebarCollapsed(!reviewSidebarCollapsed());
            });
        }
        refreshReviewSidebar();
        setSessionPlanCollapsed(sessionPlanCollapsed());
        if ($('session-plan-header')) {
            $('session-plan-header').addEventListener('click', () => {
                setSessionPlanCollapsed(!sessionPlanCollapsed());
            });
        }
        if ($('open-settings')) $('open-settings').addEventListener('click', openSettings);
        if ($('settings-save')) $('settings-save').addEventListener('click', saveSettings);
        if ($('setting-source-roots-browse')) {
            $('setting-source-roots-browse').addEventListener('click', addSourceFolder);
        }
        if ($('settings-close')) $('settings-close').addEventListener('click', () => { $('settings-modal').style.display = 'none'; });
        if ($('settings-modal')) {
            $('settings-modal').addEventListener('click', (event) => {
                if (event.target === $('settings-modal')) $('settings-modal').style.display = 'none';
            });
        }
        if ($('context-size-select')) {
            $('context-size-select').addEventListener('change', () => reloadContext($('context-size-select').value));
        }
        if ($('model-select')) {
            $('model-select').addEventListener('change', () => reloadModel($('model-select').value));
        }
        if ($('setting-local-model')) {
            $('setting-local-model').addEventListener('change', () => {
                if ($('setting-model')) $('setting-model').value = $('setting-local-model').value;
            });
        }
        refreshRuntime().then(data => {
            if (window.CodeChatPrivacy) CodeChatPrivacy.populateRuntimeChoices(data);
            if (data && data.reloading) waitForRuntimeReady();
        }).catch((err) => { showToast(err.message || 'Runtime status unavailable', 'error'); });
        if (localStorage.getItem('showThinking') == null) localStorage.setItem('showThinking', 'true');
        if ($('toggle-thinking')) {
            $('toggle-thinking').addEventListener('click', () => {
                const next = thinkingExpanded() ? 'false' : 'true';
                localStorage.setItem('showThinking', next);
                document.querySelectorAll('.thinking-block').forEach(block => { block.open = next === 'true'; });
                document.querySelectorAll('.message-content').forEach(contentEl => {
                    if (contentEl.dataset.thinking) renderThinking(contentEl);
                });
            });
        }
        fetch('/settings').then(resp => resp.json()).then(data => {
            if (localStorage.getItem('showThinking') == null) {
                localStorage.setItem('showThinking', data.show_thinking === false ? 'false' : 'true');
            }
            if ($('budget-window')) $('budget-window').textContent = data.server_context || data.context_window || 0;
        }).catch(() => {});
        refreshBudget();
        watchTimer = setInterval(pollWorkspace, 2000);
    }

    window.CodeChatHarness = {
        initialize,
        handleFormSubmit,
        showPendingChanges,
        showCheckpoints,
        refreshBudget,
        reloadPending,
        onConversationShown,
        showSessionPlan: (session) => renderSessionPlan((session && session.plan) || session || [], true, { restored: true, userText: lastUserText }),
        stopConversationRun: (conversationId) => stopRun(conversationId),
        isConversationRunning: (conversationId) => !!getRun(conversationId),
        runInProgress,
        renderThinking,
        toolLabel,
        thinkingExpanded
    };
})();
