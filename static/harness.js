(function () {
    const runs = new Map();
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
        tool: ''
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
        const background = !viewed && anyRuns();
        const hudRun = viewed || Array.from(runs.values())[0] || null;
        if (submitBtn) submitBtn.style.display = viewed ? 'none' : '';
        if (stopBtn) stopBtn.style.display = viewed ? '' : 'none';
        if (overlay) overlay.classList.toggle('active', !!hudRun);
        if ($('overlay-open-run-btn')) $('overlay-open-run-btn').hidden = !background;
        if (hudRun) {
            runHud = hudRun.hud;
            startRunHud();
            renderRunHud();
            renderPlan(hudRun.plan || [], !background);
            if (background) {
                if ($('processing-phase')) $('processing-phase').textContent = 'Background';
                if ($('processing-status')) $('processing-status').textContent = `${conversationName(hudRun.conversationId)} is still running`;
            }
        } else {
            renderPlan([], false);
            stopRunHud();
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
            run_command: 'Running command',
            update_plan: 'Updating plan'
        };
        const label = labels[name] || name;
        return path ? `${label}: ${path}` : label;
    }

    function renderRunHud() {
        const elapsed = runHud.startedAt ? (Date.now() - runHud.startedAt) / 1000 : 0;
        const outTokens = Math.max(0, Math.round(runHud.outChars / 4));
        const speed = elapsed > 0.4 ? (outTokens / elapsed) : 0;
        const used = $('budget-tokens') ? $('budget-tokens').textContent : '0';
        const windowSize = $('budget-window') ? $('budget-window').textContent : '0';
        if ($('processing-phase')) $('processing-phase').textContent = runHud.phase;
        if ($('processing-status')) $('processing-status').textContent = runHud.detail;
        if ($('processing-elapsed')) $('processing-elapsed').textContent = `${elapsed.toFixed(1)}s`;
        if ($('processing-step')) $('processing-step').textContent = `${runHud.round}/${runHud.maxRounds}`;
        if ($('processing-out')) $('processing-out').textContent = String(outTokens);
        if ($('processing-speed')) $('processing-speed').textContent = `${speed.toFixed(1)} t/s`;
        if ($('processing-context')) $('processing-context').textContent = `${used}/${windowSize}`;
        if ($('processing-meter-fill')) {
            const pct = Math.max(8, Math.min(100, (runHud.round / Math.max(1, runHud.maxRounds)) * 100));
            $('processing-meter-fill').style.width = `${pct}%`;
        }
        const toolEl = $('processing-tool');
        if (toolEl) {
            toolEl.hidden = !runHud.tool;
            toolEl.textContent = runHud.tool;
        }
    }

    function makeHud() {
        return {
            startedAt: Date.now(),
            phase: 'Generating',
            detail: pickRunLine('generate'),
            round: 1,
            maxRounds: Number(($('setting-max-tool-rounds') && $('setting-max-tool-rounds').value) || 12),
            outChars: 0,
            tool: ''
        };
    }

    function startRunHud() {
        renderRunHud();
        if (runHudTimer) return;
        runHudTimer = setInterval(() => {
            const viewed = viewedRun();
            const hudRun = viewed || Array.from(runs.values())[0] || null;
            if (!hudRun) return;
            runHud = hudRun.hud;
            if (viewed && !runHud.tool && (runHud.phase === 'Generating' || runHud.phase === 'Continuing' || runHud.phase === 'Thinking' || runHud.phase === 'Writing')) {
                const kind = runHud.phase === 'Thinking' ? 'thinking' : runHud.phase === 'Writing' ? 'writing' : runHud.phase === 'Continuing' ? 'continue' : 'generate';
                runHud.detail = pickRunLine(kind);
            }
            renderRunHud();
            if (!viewed) {
                if ($('processing-phase')) $('processing-phase').textContent = 'Background';
                if ($('processing-status')) $('processing-status').textContent = `${conversationName(hudRun.conversationId)} is still running`;
            }
        }, 400);
    }

    function stopRunHud() {
        if (runHudTimer) clearInterval(runHudTimer);
        runHudTimer = null;
    }

    function hudFor(run) {
        return (run && run.hud) || runHud;
    }

    function renderPlan(tasks, visible) {
        const planEl = $('processing-plan');
        if (!planEl) return;
        const items = tasks || [];
        planEl.hidden = !visible || !items.length;
        planEl.innerHTML = items.map(task => `<li data-status="${task.status || 'pending'}">${task.status === 'done' ? 'Done' : 'Next'}: ${task.title || ''}</li>`).join('');
    }

    function setStatus(text, run) {
        const hud = hudFor(run || viewedRun());
        hud.detail = text || hud.detail;
        if (!run || String(run.conversationId) === currentConvId() || !viewedRun()) {
            runHud = hud;
            renderRunHud();
        }
    }

    function applyStatusEvent(event, run) {
        const hud = hudFor(run);
        if (event.round) hud.round = event.round;
        if (event.max_rounds) hud.maxRounds = event.max_rounds;
        if (event.phase === 'continue') {
            hud.phase = 'Continuing';
            hud.detail = pickRunLine('continue');
            hud.tool = '';
        } else if (event.phase === 'tools_fallback') {
            hud.phase = 'Tool mode';
            hud.detail = event.message || 'Switching tool mode';
        } else if (event.phase === 'compact') {
            hud.phase = 'Caching';
            hud.detail = event.message || pickRunLine('compact');
            hud.tool = '';
        } else if (event.phase === 'limit') {
            hud.phase = 'Limit';
            hud.detail = event.message || 'Round limit reached';
        } else if (event.phase === 'generate') {
            hud.phase = 'Generating';
            hud.detail = pickRunLine('generate');
        } else if (event.message) {
            hud.detail = event.message;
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
        for (const run of targets) {
            if (run.abortController) run.abortController.abort();
            if (run.runId) {
                await fetch('/stop-run', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
                    body: new URLSearchParams({ run_id: run.runId })
                });
            }
        }
    }

    async function stopAllRuns() {
        const targets = Array.from(runs.values());
        for (const run of targets) {
            if (run.abortController) run.abortController.abort();
            if (run.runId) {
                await fetch('/stop-run', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
                    body: new URLSearchParams({ run_id: run.runId })
                });
            }
        }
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
                        <span class="change-path">${change.path}</span>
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
            body: JSON.stringify({ change_id: Number(changeId), hunk_ids: selectedHunks(changeId) })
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
            body: JSON.stringify({ change_id: Number(changeId) })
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
                    <span>${item.path}</span>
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
        showCheckpoints(data.checkpoints || []);
    }

    async function undoCheckpoint(checkpointId) {
        const resp = await fetch('/undo-checkpoint', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ checkpoint_id: Number(checkpointId) })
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
        if (existing) existing.remove();
        if (!thinking || localStorage.getItem('showThinking') !== 'true') return;
        const think = document.createElement('details');
        think.className = 'thinking-block';
        think.open = true;
        think.innerHTML = '<summary>Thinking</summary><pre></pre>';
        think.querySelector('pre').textContent = thinking;
        contentEl.appendChild(think);
    }

    function updateStreamingContent(contentEl, extra, run) {
        if (run) run.raw = (run.raw || '') + extra;
        if (!contentEl) return;
        contentEl.dataset.raw = run ? run.raw : ((contentEl.dataset.raw || '') + extra);
        contentEl.innerHTML = formatMessageContent(contentEl.dataset.raw);
        renderThinking(contentEl);
        if (window.CodeChatEmbed) CodeChatEmbed.hydrate(contentEl);
        getConversationContainer().scrollTop = getConversationContainer().scrollHeight;
    }

    function localAttachments() {
        return Array.from(fileInput.files || []).map(file => {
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
    }

    function appendToolEvent(text, run) {
        if (run) run.toolEvents.push(text);
        if (run && !isViewing(run.conversationId)) return;
        const container = getConversationContainer();
        const el = document.createElement('div');
        el.className = 'tool-event';
        el.textContent = text;
        container.appendChild(el);
        container.scrollTop = container.scrollHeight;
    }

    function waitForApproval(command, run) {
        return new Promise(resolve => {
            const modal = $('approval-modal');
            $('approval-command').textContent = command;
            modal.style.display = 'flex';
            const finish = async (approved) => {
                modal.style.display = 'none';
                await fetch('/approve-command', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ run_id: run && run.runId, approved })
                });
                resolve(approved);
            };
            $('approval-accept').onclick = () => finish(true);
            $('approval-reject').onclick = () => finish(false);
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
        run.toolEvents.forEach(text => {
            const el = document.createElement('div');
            el.className = 'tool-event';
            el.textContent = text;
            container.appendChild(el);
        });
        run.assistantEl = appendStreamingMessage('assistant');
        run.assistantEl.dataset.thinking = run.thinking || '';
        run.assistantEl.dataset.raw = run.raw || '';
        if (run.raw) {
            run.assistantEl.innerHTML = formatMessageContent(run.raw);
            if (window.CodeChatEmbed) CodeChatEmbed.hydrate(run.assistantEl);
        }
        renderThinking(run.assistantEl);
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
        const attached = fileInput.files && fileInput.files.length;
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
                const resp = await fetch('/new-conversation', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
                    body
                });
                if (!resp.ok) throw new Error('Failed to create new conversation');
                const data = await resp.json();
                currentConversationIdInput.value = data.conversation_id;
                conversationList.insertBefore(createConversationListItem(data), conversationList.firstChild);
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
            toolEvents: [],
            plan: [],
            hud: makeHud()
        };
        runs.set(runKey(convId), run);
        formData.set('conversation_id', convId);
        const userContent = prompt || '[Attachment]';
        getConversationContainer().appendChild(createMessageElement({
            role: 'user',
            content: userContent,
            formatted_time: new Date().toLocaleTimeString(),
            metadata: { attachments: localAttachments() }
        }));
        run.assistantEl = appendStreamingMessage('assistant');
        run.assistantEl.dataset.thinking = '';
        form.reset();
        fileNameSpan.textContent = 'Attach File';
        syncRunUi();
        setStatus('Agent is working...', run);

        try {
            const resp = await fetch('/process', { method: 'POST', body: formData, signal: run.abortController.signal });
            if (!resp.ok || !resp.body) {
                let message = 'Failed to process request';
                try {
                    const err = await resp.json();
                    if (err && err.error) message = err.error;
                } catch (parseErr) { /* keep default */ }
                throw new Error(message);
            }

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
                        run.hud.detail = pickRunLine('writing');
                        run.hud.tool = '';
                        if (viewing) {
                            runHud = run.hud;
                            renderRunHud();
                        }
                        updateStreamingContent(viewing ? run.assistantEl : null, event.text, run);
                    }
                    if (event.type === 'thinking') {
                        run.hud.phase = 'Thinking';
                        run.hud.detail = pickRunLine('thinking');
                        run.thinking = (run.thinking || '') + event.text;
                        if (viewing && run.assistantEl) {
                            runHud = run.hud;
                            renderRunHud();
                            run.assistantEl.dataset.thinking = run.thinking;
                            renderThinking(run.assistantEl);
                        }
                    }
                    if (event.type === 'tool_start') {
                        if (event.round) run.hud.round = event.round;
                        if (event.max_rounds) run.hud.maxRounds = event.max_rounds;
                        run.hud.phase = 'Tool';
                        run.hud.tool = toolLabel(event.name, event.arguments || {});
                        run.hud.detail = pickRunLine('tool');
                        if (viewing) {
                            runHud = run.hud;
                            renderRunHud();
                        }
                        appendToolEvent(`Tool ${event.name}`, run);
                    }
                    if (event.type === 'tool_result') {
                        run.hud.tool = `${event.name} ${event.result && event.result.ok === false ? 'failed' : 'finished'}`;
                        if (viewing) {
                            runHud = run.hud;
                            renderRunHud();
                        }
                        appendToolEvent(`Tool ${event.name} ${event.result && event.result.ok === false ? 'failed' : 'finished'}`, run);
                        if (event.pending_changes && viewing) showPendingChanges(event.pending_changes);
                    }
                    if (event.type === 'approval_required') {
                        run.hud.phase = 'Approval';
                        run.hud.detail = 'Waiting for command approval';
                        if (viewing) {
                            runHud = run.hud;
                            renderRunHud();
                        }
                        await waitForApproval(event.command, run);
                    }
                    if (event.type === 'plan') {
                        run.plan = event.tasks || [];
                        run.hud.detail = run.plan.some(task => task.status !== 'done') ? 'Working the remaining plan' : run.hud.detail;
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
                    run.assistantEl.innerHTML = formatMessageContent(run.raw);
                    run.assistantEl.dataset.thinking = run.thinking;
                    renderThinking(run.assistantEl);
                    if (window.CodeChatEmbed) CodeChatEmbed.hydrate(run.assistantEl);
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
                    await reloadCheckpoints();
                    await refreshBudget();
                } else if (viewing && typeof loadConversation === 'function') {
                    await loadConversation(convId);
                } else {
                    showToast(`${conversationName(convId)} finished`, 'success');
                }
                if (completed.stopped) showToast('Generation stopped', 'warning');
                if (completed.cutoff) showToast('Plan unfinished. Reply continue to resume the remaining steps.', 'warning');
            } else if ((run.raw || '').trim()) {
                if (viewing && run.assistantEl) {
                    run.assistantEl.innerHTML = formatMessageContent(run.raw);
                    if (window.CodeChatEmbed) CodeChatEmbed.hydrate(run.assistantEl);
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
                        run.assistantEl.innerHTML = formatMessageContent(run.raw);
                        if (window.CodeChatEmbed) CodeChatEmbed.hydrate(run.assistantEl);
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
            runs.delete(runKey(convId));
            markConversationRunning(convId, false);
            syncRunUi();
        }
    }

    function applyContextUi(data) {
        const loaded = data.server_context || data.context_window || 16384;
        const modelId = data.model_id || data.model || 'ornith-uncensored';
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
        applyContextUi(data);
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
            applyContextUi(data);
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
            applyContextUi(data);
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
        if ($('setting-show-thinking')) $('setting-show-thinking').checked = !!data.show_thinking;
        if (data.show_thinking) localStorage.setItem('showThinking', 'true');
        applyContextUi(data);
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
                if (typed && typed !== local && typed !== 'ornith-uncensored' && typed !== 'unbound-v2') return typed;
                return local || typed;
            })(),
            temperature: $('setting-temperature').value,
            max_tokens: $('setting-max-tokens').value,
            context_window: $('setting-context-window').value,
            max_tool_rounds: $('setting-max-tool-rounds').value,
            command_timeout_sec: $('setting-command-timeout').value,
            vision_mode: $('setting-vision-mode').value,
            show_thinking: $('setting-show-thinking') ? $('setting-show-thinking').checked : false
        };
        localStorage.setItem('showThinking', payload.show_thinking ? 'true' : 'false');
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
            applyContextUi(data);
            showToast('Settings saved', 'success');
            refreshBudget();
        } catch (err) {
            showToast('Settings save failed', 'error');
        } finally {
            if (willReload) setRuntimeBusy(false);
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
        if ($('open-settings')) $('open-settings').addEventListener('click', openSettings);
        if ($('settings-save')) $('settings-save').addEventListener('click', saveSettings);
        if ($('settings-close')) $('settings-close').addEventListener('click', () => { $('settings-modal').style.display = 'none'; });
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
            if (data && data.reloading) waitForRuntimeReady();
        }).catch(() => {});
        if ($('toggle-thinking')) {
            $('toggle-thinking').addEventListener('click', () => {
                const next = localStorage.getItem('showThinking') === 'true' ? 'false' : 'true';
                localStorage.setItem('showThinking', next);
                document.querySelectorAll('.thinking-block').forEach(block => { block.open = next === 'true'; });
                document.querySelectorAll('.message-content').forEach(contentEl => {
                    if (contentEl.dataset.thinking) renderThinking(contentEl);
                });
            });
        }
        fetch('/settings').then(resp => resp.json()).then(data => {
            if (data.show_thinking) localStorage.setItem('showThinking', 'true');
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
        stopConversationRun: (conversationId) => stopRun(conversationId),
        isConversationRunning: (conversationId) => !!getRun(conversationId),
        runInProgress
    };
})();
