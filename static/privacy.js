/* Private mode, privacy status, MCP, skills, local models, and related dialogs. */
(function (root) {
    const DISMISS_PREFIX = 'codechat.privacyBanner.';
    const CONNECTED_WARNING = 'Connected chat: outside tools and networks can read or record this chat. CodeChat is not collecting it.';
    let currentMode = 'private';
    let chatEmpty = true;
    let localOnly = false;
    let connectedAcknowledged = false;
    let lastStatus = null;
    let pendingApprove = null;

    function $(id) { return document.getElementById(id); }

    function escapeHtml(value) {
        return String(value == null ? '' : value)
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;')
            .replace(/'/g, '&#39;');
    }

    function toast(message, type) {
        if (typeof root.showToast === 'function') root.showToast(message, type || 'info');
    }

    function convId() {
        const input = $('current-conversation-id');
        return input && input.value ? String(input.value) : '';
    }

    function isPrivate() {
        return localOnly || currentMode !== 'connected';
    }

    function selectedMode() {
        if (localOnly) return 'private';
        const box = $('private-mode-toggle');
        if (box && !box.disabled) return box.checked ? 'private' : 'connected';
        return currentMode === 'connected' ? 'connected' : 'private';
    }

    async function readJson(resp) {
        let data = {};
        try { data = await resp.json(); } catch (err) { data = {}; }
        if (!resp.ok) {
            const error = new Error((data && data.error) || ('Request failed (' + resp.status + ')'));
            error.status = resp.status;
            error.payload = data;
            throw error;
        }
        return data;
    }

    function setModeUi() {
        const box = $('private-mode-toggle');
        const wrap = $('private-mode-control');
        const badge = $('privacy-mode-badge');
        const note = $('connected-mode-note');
        const locked = localOnly || !chatEmpty;
        if (wrap) wrap.classList.toggle('is-locked', locked);
        if (box) {
            box.checked = isPrivate();
            box.disabled = locked;
            box.setAttribute('aria-disabled', locked ? 'true' : 'false');
        }
        if (wrap) {
            wrap.title = localOnly
                ? 'Local-only install keeps Private mode on'
                : (chatEmpty
                    ? 'Private mode keeps this chat on this machine'
                    : 'Mode is locked after the first message');
        }
        if (badge) {
            badge.hidden = false;
            badge.textContent = isPrivate() ? 'Private' : 'Connected';
            badge.dataset.mode = isPrivate() ? 'private' : 'connected';
            badge.title = isPrivate()
                ? 'Private chat: model and tools stay on this machine'
                : CONNECTED_WARNING;
        }
        if (note) {
            note.hidden = isPrivate();
            note.textContent = CONNECTED_WARNING;
        }
        document.body.dataset.chatMode = isPrivate() ? 'private' : 'connected';
        document.body.classList.toggle('local-only-install', localOnly);
        applyModelPickerScope();
        applyPreviewSandbox();
        applyConnectedSettingsVisibility();
    }

    function applyConnectedSettingsVisibility() {
        document.querySelectorAll('[data-connected-only]').forEach(function (el) {
            el.hidden = localOnly;
        });
        const baseNote = $('setting-base-url-note');
        if (baseNote) {
            baseNote.textContent = 'Applies to connected chats only. A remote Base URL can send this chat to an outside model, which can read or record it. Private chats use the local llama-server.';
        }
    }

    function applyPreviewSandbox() {
        const frame = $('file-viewer-frame');
        if (!frame) return;
        if (isPrivate()) frame.setAttribute('sandbox', '');
        else frame.setAttribute('sandbox', 'allow-scripts');
    }

    function markerLabel(mode) {
        return mode === 'connected' ? 'Connected' : 'Private';
    }

    function decorateConversationItem(item, mode) {
        if (!item) return;
        const value = mode === 'connected' ? 'connected' : 'private';
        item.dataset.mode = value;
        let marker = item.querySelector('.conversation-mode-marker');
        if (!marker) {
            marker = document.createElement('small');
            marker.className = 'conversation-mode-marker';
            const info = item.querySelector('.conversation-info');
            if (info) info.appendChild(marker);
        }
        marker.dataset.mode = value;
        marker.textContent = markerLabel(value);
        marker.title = value === 'connected' ? CONNECTED_WARNING : 'Private chat';
    }

    function decorateExistingList() {
        document.querySelectorAll('.conversation-item').forEach(function (item) {
            decorateConversationItem(item, item.dataset.mode || 'private');
        });
    }

    function applyConversation(data) {
        currentMode = (data && data.mode) === 'connected' ? 'connected' : 'private';
        connectedAcknowledged = currentMode === 'connected';
        const messages = (data && data.messages) || [];
        chatEmpty = !messages.length;
        setModeUi();
        const item = document.querySelector('.conversation-item[data-conv-id="' + convId() + '"]');
        decorateConversationItem(item, currentMode);
        hideBannerIfDismissed();
        refreshStatus().catch(function (err) { toast(err.message, 'error'); });
        refreshSkills().catch(function (err) { toast(err.message, 'error'); });
    }

    function resetForWelcome() {
        currentMode = 'private';
        chatEmpty = true;
        connectedAcknowledged = false;
        setModeUi();
        hideStartupModals();
    }

    function lockAfterMessage() {
        chatEmpty = false;
        setModeUi();
    }

    function showOverlay(modal) {
        if (!modal) return;
        modal.hidden = false;
        modal.style.display = 'flex';
    }

    function hideOverlay(modal) {
        if (!modal) return;
        modal.style.display = 'none';
        modal.hidden = true;
    }

    function hideStartupModals() {
        [
            'connected-confirm-modal',
            'remote-confirm-modal',
            'workspace-warning-modal',
            'mcp-approve-modal',
            'privacy-modal'
        ].forEach(function (id) { hideOverlay($(id)); });
        hideBanner(true);
    }

    function confirmRemote(href) {
        return new Promise(function (resolve) {
            const modal = $('remote-confirm-modal');
            const cancel = $('remote-confirm-cancel');
            const accept = $('remote-confirm-accept');
            const url = $('remote-confirm-url');
            if (!modal || !cancel || !accept) {
                resolve(false);
                return;
            }
            if (url) url.textContent = href || '';
            showOverlay(modal);
            cancel.focus();
            const finish = function (ok) {
                hideOverlay(modal);
                cancel.onclick = null;
                accept.onclick = null;
                modal.onclick = null;
                modal._cancelRemote = null;
                resolve(ok);
            };
            cancel.onclick = function () { finish(false); };
            accept.onclick = function () { finish(true); };
            modal.onclick = function (event) { if (event.target === modal) finish(false); };
            modal._cancelRemote = function () { finish(false); };
        });
    }

    function confirmConnected() {
        return new Promise(function (resolve) {
            const modal = $('connected-confirm-modal');
            const cancel = $('connected-confirm-cancel');
            const accept = $('connected-confirm-accept');
            if (!modal || !cancel || !accept) {
                resolve(false);
                return;
            }
            showOverlay(modal);
            cancel.focus();
            const finish = function (ok) {
                hideOverlay(modal);
                cancel.onclick = null;
                accept.onclick = null;
                modal.onclick = null;
                modal._cancelConnected = null;
                resolve(ok);
            };
            cancel.onclick = function () { finish(false); };
            accept.onclick = function () { finish(true); };
            modal.onclick = function (event) { if (event.target === modal) finish(false); };
            modal._cancelConnected = function () { finish(false); };
        });
    }

    async function ensureConnectedChoice() {
        if (localOnly || selectedMode() !== 'connected') {
            connectedAcknowledged = false;
            return 'private';
        }
        if (connectedAcknowledged) return 'connected';
        const ok = await confirmConnected();
        if (!ok) {
            currentMode = 'private';
            connectedAcknowledged = false;
            setModeUi();
            const error = new Error('Connected chat cancelled. Private mode stays on.');
            error.cancelled = true;
            throw error;
        }
        connectedAcknowledged = true;
        currentMode = 'connected';
        setModeUi();
        return 'connected';
    }

    function appendConnectedConfirm(body) {
        if (selectedMode() === 'connected' && connectedAcknowledged && body) {
            body.append('confirm_connected', '1');
        }
        return body;
    }

    async function persistModeIfNeeded() {
        const mode = await ensureConnectedChoice();
        currentMode = mode;
        const id = convId();
        if (!id || !chatEmpty) return mode;
        const payload = { conversation_id: Number(id), mode: mode };
        if (mode === 'connected') payload.confirm_connected = '1';
        const resp = await fetch('/conversation-mode', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload)
        });
        if (resp.status === 409) {
            const locked = await resp.json().catch(function () { return {}; });
            const stored = locked.mode === 'connected' ? 'connected' : 'private';
            if (locked.mode && stored === mode) {
                currentMode = stored;
                setModeUi();
                return currentMode;
            }
            throw new Error(locked.error || 'Mode can only change on an empty chat');
        }
        const data = await readJson(resp);
        currentMode = data.mode === 'connected' ? 'connected' : 'private';
        setModeUi();
        const item = document.querySelector('.conversation-item[data-conv-id="' + id + '"]');
        decorateConversationItem(item, currentMode);
        return currentMode;
    }

    async function onModeToggle() {
        if (localOnly || !chatEmpty) {
            setModeUi();
            return;
        }
        const turningConnected = selectedMode() === 'connected';
        if (!turningConnected) connectedAcknowledged = false;
        try {
            await ensureConnectedChoice();
            if (convId()) await persistModeIfNeeded();
            else setModeUi();
        } catch (err) {
            if (!err.cancelled) toast(err.message || 'Could not change chat mode', 'error');
            currentMode = 'private';
            connectedAcknowledged = false;
            setModeUi();
        }
    }

    function bannerKey() {
        return DISMISS_PREFIX + (convId() || 'none');
    }

    function hideBanner(force) {
        const banner = $('privacy-warning-banner');
        if (!banner) return;
        if (force) {
            banner.hidden = true;
            return;
        }
        hideBannerIfDismissed();
    }

    function hideBannerIfDismissed() {
        const banner = $('privacy-warning-banner');
        if (!banner) return;
        if (sessionStorage.getItem(bannerKey()) === '1') banner.hidden = true;
    }

    function showPrivacyWarning(message) {
        const banner = $('privacy-warning-banner');
        const text = $('privacy-warning-text');
        if (!banner || !text) return;
        if (sessionStorage.getItem(bannerKey()) === '1') return;
        text.textContent = message || 'Shell network isolation is not verified.';
        banner.hidden = false;
    }

    function dismissBanner() {
        sessionStorage.setItem(bannerKey(), '1');
        const banner = $('privacy-warning-banner');
        if (banner) banner.hidden = true;
    }

    function confirmWorkspace(warning) {
        return new Promise(function (resolve) {
            const modal = $('workspace-warning-modal');
            const copy = $('workspace-warning-copy');
            if (!modal || !copy) {
                resolve(false);
                return;
            }
            copy.textContent = (warning && (warning.message || warning.detail)) ||
                'This folder was used by a private chat. A connected chat can let outside tools and networks read files from it. CodeChat is not collecting that data. Continue?';
            showOverlay(modal);
            const confirmBtn = $('workspace-warning-confirm');
            const cancelBtn = $('workspace-warning-cancel');
            if (cancelBtn) cancelBtn.focus();
            const finish = async function (ok) {
                hideOverlay(modal);
                if (confirmBtn) confirmBtn.onclick = null;
                if (cancelBtn) cancelBtn.onclick = null;
                modal.onclick = null;
                modal._cancelWorkspace = null;
                if (!ok) {
                    resolve(false);
                    return;
                }
                try {
                    if (convId()) {
                        const resp = await fetch('/confirm-workspace', {
                            method: 'POST',
                            headers: { 'Content-Type': 'application/json' },
                            body: JSON.stringify({ conversation_id: Number(convId()) })
                        });
                        await readJson(resp);
                    }
                    resolve(true);
                } catch (err) {
                    toast(err.message || 'Workspace confirm failed', 'error');
                    resolve(false);
                }
            };
            if (confirmBtn) confirmBtn.onclick = function () { finish(true); };
            if (cancelBtn) cancelBtn.onclick = function () { finish(false); };
            modal.onclick = function (event) { if (event.target === modal) finish(false); };
            modal._cancelWorkspace = function () { finish(false); };
        });
    }

    async function refreshStatus() {
        const id = convId();
        const url = id ? ('/privacy/status?conversation_id=' + encodeURIComponent(id)) : '/privacy/status';
        const resp = await fetch(url);
        const data = await readJson(resp);
        lastStatus = data;
        localOnly = !!(data.install && data.install.local_only);
        if (!id) currentMode = data.mode === 'connected' ? 'connected' : 'private';
        setModeUi();
        renderChecks(data);
        return data;
    }

    function renderChecks(data) {
        const list = $('privacy-checks');
        const summary = $('privacy-status-summary');
        if (summary) {
            const sandbox = data.sandbox || {};
            const local = data.local_server || {};
            summary.textContent = (data.mode || 'private') +
                ' · sandbox ' + (sandbox.verified ? 'verified' : 'not verified') +
                ' · local server ' + (local.ok ? 'ok' : 'not verified');
        }
        if (!list) return;
        list.replaceChildren();
        (data.checks || []).forEach(function (check) {
            const li = document.createElement('li');
            li.className = check.ok ? 'privacy-check ok' : 'privacy-check fail';
            const name = document.createElement('strong');
            name.textContent = check.name || 'check';
            const detail = document.createElement('span');
            detail.textContent = check.detail || '';
            li.appendChild(name);
            li.appendChild(detail);
            list.appendChild(li);
        });
        const limits = $('privacy-limits');
        if (limits) {
            limits.textContent = isPrivate()
                ? 'Private mode covers CodeChat, its tools, and the processes it starts, except an unsandboxed shell. It does not cover the OS, antivirus, GPU drivers, browser extensions, or someone with disk access.'
                : CONNECTED_WARNING + ' Private mode covers CodeChat only. A connected chat can be read by the model provider, websites, MCP servers, and the networks between them.';
        }
    }

    async function refreshSkills() {
        const list = $('skills-list');
        if (!list) return;
        const params = new URLSearchParams();
        if (convId()) params.set('conversation_id', convId());
        const workspaceInput = $('workspace-path-input');
        const workspace = (workspaceInput && workspaceInput.value) || '';
        if (workspace) params.set('workspace', workspace);
        const resp = await fetch('/skills?' + params.toString());
        const data = await readJson(resp);
        list.replaceChildren();
        const skills = data.skills || [];
        if (!skills.length) {
            const empty = document.createElement('p');
            empty.className = 'privacy-empty';
            empty.textContent = 'No skills found';
            list.appendChild(empty);
            return;
        }
        skills.forEach(function (skill) {
            const row = document.createElement('div');
            row.className = 'privacy-row';
            const title = document.createElement('strong');
            title.textContent = skill.name || '';
            const meta = document.createElement('small');
            meta.textContent = [skill.scope, skill.description, skill.path].filter(Boolean).join(' · ');
            row.appendChild(title);
            row.appendChild(meta);
            list.appendChild(row);
        });
    }

    function fillSelect(select, choices, valueKey, labelKey) {
        if (!select) return;
        const current = select.value;
        select.replaceChildren();
        (choices || []).forEach(function (choice) {
            const option = document.createElement('option');
            if (typeof choice === 'object') {
                option.value = String(choice[valueKey] || choice.id || '');
                option.textContent = String(choice[labelKey] || choice.label || choice.id || '');
                if (choice.available === false) option.disabled = true;
            } else {
                option.value = String(choice);
                option.textContent = String(choice);
            }
            select.appendChild(option);
        });
        if (current) select.value = current;
    }

    function applyModelPickerScope() {
        const picker = $('model-select');
        const setting = $('setting-local-model');
        [picker, setting].forEach(function (select) {
            if (!select) return;
            Array.from(select.options).forEach(function (option) {
                option.hidden = false;
            });
        });
        const remoteModel = $('setting-model-wrap');
        if (remoteModel) remoteModel.hidden = isPrivate() || localOnly;
    }

    async function populateRuntimeChoices(data) {
        const payload = data || {};
        let choices = payload.model_choices;
        let contexts = payload.context_choices;
        if (!choices || !contexts) {
            try {
                const resp = await fetch('/runtime/status');
                const status = await readJson(resp);
                choices = choices || status.model_choices;
                contexts = contexts || status.context_choices;
            } catch (err) {
                toast(err.message || 'Could not load model list', 'error');
            }
        }
        fillSelect($('model-select'), choices || [], 'id', 'label');
        fillSelect($('setting-local-model'), choices || [], 'id', 'label');
        fillSelect($('context-size-select'), contexts || [], null, null);
        fillSelect($('setting-context-window'), contexts || [], null, null);
        applyModelPickerScope();
    }

    async function refreshLocalModels() {
        const list = $('local-models-list');
        if (!list) return;
        const resp = await fetch('/local-models');
        const data = await readJson(resp);
        list.replaceChildren();
        (data.models || []).forEach(function (model) {
            const row = document.createElement('div');
            row.className = 'privacy-row';
            const title = document.createElement('strong');
            title.textContent = (model.label || model.id || '') + (model.available === false ? ' (missing file)' : '');
            const meta = document.createElement('small');
            meta.textContent = model.path || '';
            row.appendChild(title);
            row.appendChild(meta);
            if (!model.builtin) {
                const remove = document.createElement('button');
                remove.type = 'button';
                remove.className = 'secondary-btn';
                remove.textContent = 'Remove';
                remove.addEventListener('click', function () { removeLocalModel(model.id); });
                row.appendChild(remove);
            }
            list.appendChild(row);
        });
        await populateRuntimeChoices();
    }

    async function addLocalModel(event) {
        event.preventDefault();
        const path = ($('local-model-path') && $('local-model-path').value || '').trim();
        const label = ($('local-model-label') && $('local-model-label').value || '').trim();
        const mmproj = ($('local-model-mmproj') && $('local-model-mmproj').value || '').trim();
        if (!path) {
            toast('Model path is required', 'error');
            return;
        }
        try {
            const resp = await fetch('/local-models/add', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ path: path, label: label || undefined, mmproj: mmproj || undefined })
            });
            await readJson(resp);
            $('local-model-form').reset();
            toast('Local model added', 'success');
            await refreshLocalModels();
        } catch (err) {
            toast(err.message || 'Could not add model', 'error');
        }
    }

    async function removeLocalModel(modelId) {
        try {
            const resp = await fetch('/local-models/remove', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ model_id: modelId })
            });
            await readJson(resp);
            toast('Local model removed', 'success');
            await refreshLocalModels();
        } catch (err) {
            toast(err.message || 'Could not remove model', 'error');
        }
    }

    function commandPreview(server) {
        if (server.command_line) return server.command_line;
        if (server.url) return server.url;
        return '';
    }

    async function refreshMcp() {
        const list = $('mcp-server-list');
        const presetSelect = $('mcp-preset-select');
        if (!list) return;
        try {
            const [serversResp, presetsResp] = await Promise.all([
                fetch('/mcp/servers'),
                fetch('/mcp/presets')
            ]);
            const serversData = await readJson(serversResp);
            const presetsData = await readJson(presetsResp);
            if (presetSelect) {
                presetSelect.replaceChildren();
                const blank = document.createElement('option');
                blank.value = '';
                blank.textContent = 'Choose a preset';
                presetSelect.appendChild(blank);
                (presetsData.presets || []).forEach(function (preset) {
                    const option = document.createElement('option');
                    option.value = preset.id || preset.name || '';
                    option.textContent = preset.title || preset.name || preset.id || '';
                    option.dataset.preset = JSON.stringify(preset);
                    presetSelect.appendChild(option);
                });
            }
            list.replaceChildren();
            const servers = serversData.servers || [];
            if (!servers.length) {
                const empty = document.createElement('p');
                empty.className = 'privacy-empty';
                empty.textContent = 'No MCP servers configured';
                list.appendChild(empty);
                return;
            }
            servers.forEach(function (server) {
                list.appendChild(renderMcpServer(server));
            });
        } catch (err) {
            toast(err.message || 'Could not load MCP servers', 'error');
        }
    }

    function renderMcpServer(server) {
        const row = document.createElement('div');
        row.className = 'privacy-row mcp-server-row';
        if (server.changed) row.classList.add('mcp-changed');
        const title = document.createElement('strong');
        title.textContent = server.name || '';
        const meta = document.createElement('small');
        const bits = [
            server.transport,
            server.status,
            server.approved ? 'approved' : 'not approved',
            server.changed ? 'definition changed' : ''
        ].filter(Boolean);
        meta.textContent = bits.join(' · ');
        const command = document.createElement('pre');
        command.className = 'mcp-command';
        command.textContent = commandPreview(server);
        row.appendChild(title);
        row.appendChild(meta);
        row.appendChild(command);
        if (server.error) {
            const err = document.createElement('small');
            err.className = 'privacy-error';
            err.textContent = server.error;
            row.appendChild(err);
        }
        const tools = document.createElement('ul');
        tools.className = 'mcp-tools';
        (server.tools || []).forEach(function (tool) {
            const li = document.createElement('li');
            li.textContent = typeof tool === 'string' ? tool : (tool.name || JSON.stringify(tool));
            tools.appendChild(li);
        });
        row.appendChild(tools);
        const actions = document.createElement('div');
        actions.className = 'privacy-row-actions';
        const approve = document.createElement('button');
        approve.type = 'button';
        approve.className = 'primary-btn';
        approve.textContent = server.changed ? 'Re-approve' : 'Approve';
        approve.addEventListener('click', function () { openMcpApprove(server); });
        const revoke = document.createElement('button');
        revoke.type = 'button';
        revoke.className = 'secondary-btn';
        revoke.textContent = 'Revoke';
        revoke.addEventListener('click', function () { mcpAction('/mcp/revoke', server.name); });
        const remove = document.createElement('button');
        remove.type = 'button';
        remove.className = 'secondary-btn';
        remove.textContent = 'Remove';
        remove.addEventListener('click', function () { mcpAction('/mcp/remove', server.name); });
        actions.appendChild(approve);
        actions.appendChild(revoke);
        actions.appendChild(remove);
        row.appendChild(actions);
        return row;
    }

    function openMcpApprove(server) {
        pendingApprove = server;
        const modal = $('mcp-approve-modal');
        const preview = $('mcp-approve-command');
        const name = $('mcp-approve-name');
        if (!modal || !preview) return;
        if (name) name.textContent = server.name || '';
        preview.textContent = commandPreview(server) || '(no command or URL)';
        showOverlay(modal);
        if ($('mcp-approve-confirm')) $('mcp-approve-confirm').focus();
    }

    function closeMcpApprove() {
        hideOverlay($('mcp-approve-modal'));
        pendingApprove = null;
    }

    async function confirmMcpApprove() {
        if (!pendingApprove) return;
        const name = pendingApprove.name;
        try {
            const body = { name: name };
            if (convId()) body.conversation_id = Number(convId());
            const resp = await fetch('/mcp/approve', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(body)
            });
            const data = await readJson(resp);
            closeMcpApprove();
            toast('Approved ' + (data.name || name), 'success');
            await refreshMcp();
        } catch (err) {
            toast(err.message || 'MCP approve failed', 'error');
        }
    }

    async function mcpAction(url, name) {
        try {
            const resp = await fetch(url, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ name: name })
            });
            await readJson(resp);
            await refreshMcp();
        } catch (err) {
            toast(err.message || 'MCP request failed', 'error');
        }
    }

    async function addMcpFromForm(event) {
        event.preventDefault();
        const name = ($('mcp-add-name') && $('mcp-add-name').value || '').trim();
        const transport = ($('mcp-add-transport') && $('mcp-add-transport').value) || 'stdio';
        if (!name) {
            toast('Server name is required', 'error');
            return;
        }
        const config = {};
        if (transport === 'http') {
            config.url = ($('mcp-add-url') && $('mcp-add-url').value || '').trim();
        } else {
            config.command = ($('mcp-add-command') && $('mcp-add-command').value || '').trim();
            const argsRaw = ($('mcp-add-args') && $('mcp-add-args').value || '').trim();
            config.args = argsRaw ? argsRaw.split(/\s+/) : [];
        }
        try {
            const resp = await fetch('/mcp/add', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ name: name, config: config })
            });
            await readJson(resp);
            $('mcp-add-form').reset();
            toast('MCP server added. Approve it to run.', 'success');
            await refreshMcp();
        } catch (err) {
            toast(err.message || 'Could not add MCP server', 'error');
        }
    }

    async function addMcpFromPreset() {
        const select = $('mcp-preset-select');
        if (!select || !select.value) {
            toast('Choose a preset first', 'error');
            return;
        }
        const option = select.options[select.selectedIndex];
        let preset = {};
        try { preset = JSON.parse(option.dataset.preset || '{}'); } catch (err) { preset = {}; }
        const name = preset.name || preset.id;
        const config = preset.config || {};
        try {
            const resp = await fetch('/mcp/add', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ name: name, config: config })
            });
            await readJson(resp);
            toast('Preset added. Review the command, then approve.', 'success');
            await refreshMcp();
        } catch (err) {
            toast(err.message || 'Could not add preset', 'error');
        }
    }

    function syncMcpTransportFields() {
        const transport = ($('mcp-add-transport') && $('mcp-add-transport').value) || 'stdio';
        const stdio = $('mcp-stdio-fields');
        const http = $('mcp-http-fields');
        if (stdio) stdio.hidden = transport !== 'stdio';
        if (http) http.hidden = transport !== 'http' || localOnly;
    }

    async function openPrivacyPanel() {
        const modal = $('privacy-modal');
        if (!modal) return;
        showOverlay(modal);
        try {
            await refreshStatus();
            await refreshMcp();
            await refreshSkills();
            await refreshLocalModels();
        } catch (err) {
            toast(err.message || 'Could not load privacy status', 'error');
        }
        const closeBtn = $('privacy-close');
        if (closeBtn) closeBtn.focus();
    }

    function closePrivacyPanel() {
        hideOverlay($('privacy-modal'));
    }

    function bind() {
        const toggle = $('private-mode-toggle');
        if (toggle) toggle.addEventListener('change', onModeToggle);
        if ($('open-privacy')) $('open-privacy').addEventListener('click', openPrivacyPanel);
        if ($('privacy-close')) $('privacy-close').addEventListener('click', closePrivacyPanel);
        if ($('privacy-warning-dismiss')) $('privacy-warning-dismiss').addEventListener('click', dismissBanner);
        if ($('mcp-add-form')) $('mcp-add-form').addEventListener('submit', addMcpFromForm);
        if ($('mcp-preset-add')) $('mcp-preset-add').addEventListener('click', addMcpFromPreset);
        if ($('mcp-add-transport')) $('mcp-add-transport').addEventListener('change', syncMcpTransportFields);
        if ($('mcp-approve-confirm')) $('mcp-approve-confirm').addEventListener('click', confirmMcpApprove);
        if ($('mcp-approve-cancel')) $('mcp-approve-cancel').addEventListener('click', closeMcpApprove);
        if ($('mcp-approve-modal')) {
            $('mcp-approve-modal').addEventListener('click', function (event) {
                if (event.target === $('mcp-approve-modal')) closeMcpApprove();
            });
        }
        if ($('privacy-modal')) {
            $('privacy-modal').addEventListener('click', function (event) {
                if (event.target === $('privacy-modal')) closePrivacyPanel();
            });
        }
        if ($('workspace-warning-cancel')) {
            $('workspace-warning-cancel').addEventListener('click', function () {
                const modal = $('workspace-warning-modal');
                if (modal && modal._cancelWorkspace) modal._cancelWorkspace();
                else hideOverlay(modal);
            });
        }
        if ($('workspace-warning-confirm')) {
            $('workspace-warning-confirm').addEventListener('click', function () {
                const modal = $('workspace-warning-modal');
                if (modal && modal._cancelWorkspace) return;
                hideOverlay(modal);
            });
        }
        if ($('workspace-warning-modal')) {
            $('workspace-warning-modal').addEventListener('click', function (event) {
                const modal = $('workspace-warning-modal');
                if (event.target !== modal) return;
                if (modal._cancelWorkspace) modal._cancelWorkspace();
                else hideOverlay(modal);
            });
        }
        if ($('local-model-form')) $('local-model-form').addEventListener('submit', addLocalModel);
        if ($('welcome-browse-btn')) {
            $('welcome-browse-btn').addEventListener('click', function () {
                if (typeof openFolder === 'function') openFolder();
                else {
                    const btn = $('browse-workspace-btn');
                    if (btn) btn.click();
                }
            });
        }
        if ($('welcome-new-chat-btn')) {
            $('welcome-new-chat-btn').addEventListener('click', function () {
                if (window.createChatInWorkspace) window.createChatInWorkspace();
            });
        }
        document.addEventListener('keydown', function (event) {
            if (event.key !== 'Escape') return;
            closePrivacyPanel();
            closeMcpApprove();
            const warn = $('workspace-warning-modal');
            if (warn && warn._cancelWorkspace) warn._cancelWorkspace();
            else hideOverlay(warn);
            const connected = $('connected-confirm-modal');
            if (connected && connected._cancelConnected) connected._cancelConnected();
            else hideOverlay(connected);
            const remote = $('remote-confirm-modal');
            if (remote && remote._cancelRemote) remote._cancelRemote();
            else hideOverlay(remote);
        });
        decorateExistingList();
        syncMcpTransportFields();
        setModeUi();
    }

    async function initialize() {
        currentMode = 'private';
        chatEmpty = true;
        connectedAcknowledged = false;
        hideStartupModals();
        bind();
        setModeUi();
        try {
            await refreshStatus();
            await populateRuntimeChoices();
        } catch (err) {
            toast(err.message || 'Privacy status unavailable', 'error');
        }
        currentMode = currentMode === 'connected' && convId() ? 'connected' : 'private';
        if (!convId()) currentMode = 'private';
        setModeUi();
        hideStartupModals();
    }

    root.CodeChatPrivacy = {
        initialize: initialize,
        isPrivate: isPrivate,
        currentMode: function () { return isPrivate() ? 'private' : 'connected'; },
        selectedMode: selectedMode,
        persistModeIfNeeded: persistModeIfNeeded,
        appendConnectedConfirm: appendConnectedConfirm,
        ensureConnectedChoice: ensureConnectedChoice,
        applyConversation: applyConversation,
        resetForWelcome: resetForWelcome,
        lockAfterMessage: lockAfterMessage,
        decorateConversationItem: decorateConversationItem,
        showPrivacyWarning: showPrivacyWarning,
        confirmWorkspace: confirmWorkspace,
        confirmRemote: confirmRemote,
        populateRuntimeChoices: populateRuntimeChoices,
        applyPreviewSandbox: applyPreviewSandbox,
        escapeHtml: escapeHtml,
        localOnly: function () { return localOnly; }
    };
})(window);
