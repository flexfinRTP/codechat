/* CodeChat rich output renderer: media, diagrams, HTML preview, Markdown, code. */
(function (root) {
    const IMAGE_EXT = ['.png', '.jpg', '.jpeg', '.gif', '.webp', '.svg', '.bmp', '.ico', '.avif'];
    const VIDEO_EXT = ['.mp4', '.webm', '.ogv', '.mov', '.m4v', '.mkv'];
    const AUDIO_EXT = ['.mp3', '.wav', '.ogg', '.oga', '.flac', '.m4a', '.aac', '.opus', '.wma'];
    const PDF_EXT = ['.pdf'];
    const MEDIA_EXT_PATTERN = 'png|jpe?g|gif|webp|svg|bmp|ico|avif|mp4|webm|ogv|mov|m4v|mkv|mp3|wav|ogg|oga|flac|m4a|aac|opus|wma|pdf';

    function escapeHtml(value) {
        return String(value == null ? '' : value)
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;')
            .replace(/'/g, '&#39;');
    }

    function extensionOf(src) {
        const clean = String(src || '').split('?')[0].split('#')[0];
        const match = clean.toLowerCase().match(/\.[a-z0-9]+$/);
        return match ? match[0] : '';
    }

    function classifyMedia(src) {
        const ext = extensionOf(src);
        if (IMAGE_EXT.indexOf(ext) !== -1) return 'image';
        if (VIDEO_EXT.indexOf(ext) !== -1) return 'video';
        if (AUDIO_EXT.indexOf(ext) !== -1) return 'audio';
        if (PDF_EXT.indexOf(ext) !== -1) return 'pdf';
        if (/^data:image\//i.test(src)) return 'image';
        if (/^data:video\//i.test(src)) return 'video';
        if (/^data:audio\//i.test(src)) return 'audio';
        if (/^data:application\/pdf/i.test(src)) return 'pdf';
        return null;
    }

    function isAbsolutePath(path) {
        return /^[A-Za-z]:[\\/]/.test(path) || path.startsWith('/') || path.startsWith('\\\\');
    }

    function joinWorkspace(workspace, relative) {
        if (!workspace) return relative;
        const sep = workspace.indexOf('\\') !== -1 ? '\\' : '/';
        return workspace.replace(/[\\/]$/, '') + sep + relative.replace(/^[\\/]/, '');
    }

    function isRemoteHttp(src) {
        return /^https?:\/\//i.test(String(src || '').trim());
    }

    function isPrivateMode(options) {
        if (options && options.mode === 'connected') return false;
        if (options && options.mode === 'private') return true;
        if (options && options.privateMode === false) return false;
        if (options && options.privateMode === true) return true;
        if (root.CodeChatPrivacy && typeof root.CodeChatPrivacy.isPrivate === 'function') {
            return root.CodeChatPrivacy.isPrivate();
        }
        return true;
    }

    function mediaUrl(src, workspacePath) {
        const value = String(src || '').trim();
        if (!value) return '';
        if (/^(data:|blob:)/i.test(value)) return value;
        if (isRemoteHttp(value)) return value;
        if (value.indexOf('/workspace-media') === 0 || value.indexOf('/workspace-image') === 0) return value;

        let path = value.replace(/^file:\/\//i, '');
        if (/^\/[A-Za-z]:\//.test(path)) path = path.slice(1);
        if (!isAbsolutePath(path) && workspacePath) {
            path = joinWorkspace(workspacePath, path);
        }
        const params = new URLSearchParams({ path: path });
        if (workspacePath) params.set('workspace', workspacePath);
        return '/workspace-media?' + params.toString();
    }

    function youtubeId(url) {
        const match = String(url).match(/(?:youtube\.com\/(?:watch\?v=|embed\/|shorts\/)|youtu\.be\/)([A-Za-z0-9_-]{11})/i);
        return match ? match[1] : null;
    }

    function vimeoId(url) {
        const match = String(url).match(/vimeo\.com\/(?:video\/)?(\d+)/i);
        return match ? match[1] : null;
    }

    function renderRemoteReference(url, caption, options) {
        const href = String(url || '').trim();
        if (!href) return '';
        const label = caption || href;
        const privateMode = isPrivateMode(options);
        const safeUrl = escapeHtml(href);
        const safeLabel = escapeHtml(label);
        const confirmAttr = privateMode ? ' data-remote-confirm="1"' : '';
        const target = privateMode ? '' : ' target="_blank" rel="noopener noreferrer"';
        const hint = privateMode
            ? 'Remote content stays blocked in Private mode'
            : 'Opens in the system browser; CodeChat does not load remote media';
        return (
            '<div class="chat-media-container chat-remote-link">' +
            '<a class="chat-remote-anchor" href="' + safeUrl + '"' + target + confirmAttr +
            ' title="' + escapeHtml(hint) + '">' + safeLabel + '</a>' +
            '<span class="chat-media-caption">' + safeUrl + '</span></div>'
        );
    }

    function renderHostedVideo(url, caption, options) {
        const yt = youtubeId(url);
        const vim = vimeoId(url);
        if (!yt && !vim) return null;
        return renderRemoteReference(url, caption || (yt ? 'YouTube video' : 'Vimeo video'), options);
    }

    function renderMediaEmbed(kind, src, caption, workspacePath, options) {
        const hosted = renderHostedVideo(src, caption, options);
        if (hosted) return hosted;
        if (isRemoteHttp(src)) {
            return renderRemoteReference(src, caption, options);
        }

        const url = mediaUrl(src, workspacePath);
        if (isRemoteHttp(url)) {
            return renderRemoteReference(url, caption || src, options);
        }
        const label = caption || String(src).split(/[/\\]/).pop() || kind;
        const safeSrc = escapeHtml(src);
        const safeUrl = escapeHtml(url);
        const safeLabel = escapeHtml(label);

        if (kind === 'image') {
            return (
                '<div class="chat-media-container chat-image-container">' +
                '<img src="' + safeUrl + '" alt="' + safeLabel + '" class="chat-image" data-media-src="' + safeSrc +
                '" data-media-kind="image" data-media-caption="' + safeLabel + '">' +
                '<span class="chat-media-caption chat-image-caption">' + safeLabel + '</span></div>'
            );
        }
        if (kind === 'video') {
            return (
                '<div class="chat-media-container chat-video-container">' +
                '<video class="chat-video" controls preload="metadata" playsinline data-media-src="' + safeSrc +
                '" data-media-kind="video" data-media-caption="' + safeLabel + '">' +
                '<source src="' + safeUrl + '">Video</video>' +
                '<span class="chat-media-caption">' + safeLabel + '</span></div>'
            );
        }
        if (kind === 'audio') {
            return (
                '<div class="chat-media-container chat-audio-container">' +
                '<audio class="chat-audio" controls preload="metadata" src="' + safeUrl + '"></audio>' +
                '<span class="chat-media-caption">' + safeLabel + '</span></div>'
            );
        }
        if (kind === 'pdf') {
            return (
                '<div class="chat-media-container chat-pdf-container">' +
                '<iframe class="chat-pdf-frame" src="' + safeUrl + '" title="' + safeLabel + '"></iframe>' +
                '<a class="chat-media-caption" href="' + safeUrl + '" target="_blank" rel="noopener">' + safeLabel + '</a></div>'
            );
        }
        return null;
    }

    function sanitizeHtml(html) {
        if (root.DOMPurify) {
            return root.DOMPurify.sanitize(html, { USE_PROFILES: { html: true } });
        }
        return String(html)
            .replace(/<script[\s\S]*?>[\s\S]*?<\/script>/gi, '')
            .replace(/\son\w+="[^"]*"/gi, '')
            .replace(/\son\w+='[^']*'/gi, '');
    }

    function highlightCode(code, lang, Prism) {
        if (Prism && lang && Prism.languages[lang]) {
            return Prism.highlight(code, Prism.languages[lang], lang);
        }
        return escapeHtml(code);
    }

    function prismLanguage(lang) {
        const map = {
            html: 'markup', htm: 'markup', xml: 'markup', svg: 'markup',
            md: 'markdown', markdown: 'markdown', shell: 'bash', sh: 'bash'
        };
        const key = String(lang || 'text').toLowerCase();
        return map[key] || key;
    }

    function renderStandardCode(block, index, Prism) {
        const prismLang = prismLanguage(block.lang);
        const highlighted = highlightCode(block.code, prismLang, Prism);
        const pathLabel = block.path ? '<span class="code-path-label">' + escapeHtml(block.path) + '</span>' : '';
        const applyBtnHtml = block.path
            ? '<button class="inline-apply-btn" data-path="' + escapeHtml(block.path) + '" data-code-idx="' + index + '"><i class="fas fa-file-import"></i> Apply</button>'
            : '';
        const copyBtnHtml = '<button class="inline-copy-btn" data-code-idx="' + index + '"><i class="fas fa-copy"></i></button>';
        return (
            '<div class="inline-code-block">' +
            '<div class="inline-code-header">' +
            '<span class="inline-code-lang">' + escapeHtml(block.lang || 'text') + '</span>' +
            pathLabel +
            '<div class="inline-code-actions">' + applyBtnHtml + copyBtnHtml + '</div>' +
            '</div>' +
            '<pre><code class="language-' + escapeHtml(prismLang) + '">' + highlighted + '</code></pre>' +
            '</div>'
        );
    }

    function previewToggleHeader(block, index, previewLabel) {
        const pathLabel = block.path ? '<span class="code-path-label">' + escapeHtml(block.path) + '</span>' : '';
        const applyBtnHtml = block.path
            ? '<button class="inline-apply-btn" data-path="' + escapeHtml(block.path) + '" data-code-idx="' + index + '"><i class="fas fa-file-import"></i> Apply</button>'
            : '';
        return (
            '<div class="inline-code-header">' +
            '<span class="inline-code-lang">' + escapeHtml(block.lang || previewLabel) + '</span>' +
            pathLabel +
            '<div class="inline-code-actions">' +
            '<button class="inline-preview-toggle active" data-preview-mode="preview">Preview</button>' +
            '<button class="inline-preview-toggle" data-preview-mode="source">Source</button>' +
            applyBtnHtml +
            '<button class="inline-copy-btn" data-code-idx="' + index + '"><i class="fas fa-copy"></i></button>' +
            '</div></div>'
        );
    }

    function renderHtmlPreview(block, index, Prism, options) {
        const lang = String(block.lang || 'html').toLowerCase();
        let srcdoc = block.code;
        if (lang === 'svg' && !/<html[\s>]/i.test(block.code)) {
            srcdoc = '<!DOCTYPE html><html><body style="margin:0;display:flex;justify-content:center;align-items:center;min-height:100%;background:#111">' +
                block.code + '</body></html>';
        }
        const source = renderStandardCode(block, index, Prism);
        const sandbox = isPrivateMode(options) ? '' : 'allow-scripts';
        return (
            '<div class="inline-code-block rich-preview-block" data-preview-block="html">' +
            previewToggleHeader(block, index, 'html') +
            '<div class="rich-preview-pane" data-pane="preview">' +
            '<iframe class="html-preview-frame" sandbox="' + sandbox + '" referrerpolicy="no-referrer" srcdoc="' +
            escapeHtml(srcdoc) + '"></iframe></div>' +
            '<div class="rich-preview-pane" data-pane="source" hidden>' + source + '</div>' +
            '</div>'
        );
    }

    function renderMarkdownPreview(block, index, options) {
        const markedLib = options.marked;
        let rendered = escapeHtml(block.code).replace(/\n/g, '<br>');
        if (markedLib && typeof markedLib.parse === 'function') {
            rendered = sanitizeHtml(markedLib.parse(block.code));
        }
        const source = renderStandardCode(block, index, options.Prism);
        return (
            '<div class="inline-code-block rich-preview-block" data-preview-block="markdown">' +
            previewToggleHeader(block, index, 'markdown') +
            '<div class="rich-preview-pane markdown-preview-pane message-content" data-pane="preview">' + rendered + '</div>' +
            '<div class="rich-preview-pane" data-pane="source" hidden>' + source + '</div>' +
            '</div>'
        );
    }

    function renderMermaid(block, index, Prism) {
        const source = renderStandardCode(block, index, Prism);
        return (
            '<div class="inline-code-block rich-preview-block" data-preview-block="mermaid">' +
            previewToggleHeader(block, index, 'mermaid') +
            '<div class="rich-preview-pane mermaid-preview-pane" data-pane="preview"><pre class="mermaid">' +
            escapeHtml(block.code) + '</pre></div>' +
            '<div class="rich-preview-pane" data-pane="source" hidden>' + source + '</div>' +
            '</div>'
        );
    }

    function renderCodeBlock(block, index, options) {
        const lang = String(block.lang || 'text').toLowerCase();
        if (lang === 'mermaid') return renderMermaid(block, index, options.Prism);
        if (lang === 'html' || lang === 'htm' || lang === 'svg') return renderHtmlPreview(block, index, options.Prism, options);
        if (lang === 'markdown' || lang === 'md') return renderMarkdownPreview(block, index, options);
        return renderStandardCode(block, index, options.Prism);
    }

    function takePlaceholder(store, html) {
        const token = '%%EMBED_' + store.length + '%%';
        store.push(html);
        return token;
    }

    function formatMessageContent(content, options) {
        options = options || {};
        const workspacePath = options.workspacePath || '';
        const markedLib = options.marked;
        const Prism = options.Prism;
        const embeds = [];
        let formatted = String(content == null ? '' : content);

        const codeBlocks = [];
        formatted = formatted.replace(/```(\w+)?(?::([^\n]+))?\n([\s\S]*?)```/g, function (match, lang, path, code) {
            const placeholder = '%%CODEBLOCK_' + codeBlocks.length + '%%';
            codeBlocks.push({ lang: lang || 'text', path: path || null, code: String(code || '').trim() });
            return placeholder;
        });

        formatted = formatted.replace(/!\[([^\]]*)\]\(([^)]+)\)/g, function (match, alt, src) {
            const hosted = renderHostedVideo(src, alt, options);
            if (hosted) return takePlaceholder(embeds, hosted);
            if (isRemoteHttp(src)) return takePlaceholder(embeds, renderRemoteReference(src, alt, options));
            const kind = classifyMedia(src);
            if (!kind) return match;
            return takePlaceholder(embeds, renderMediaEmbed(kind, src, alt, workspacePath, options));
        });

        formatted = formatted.replace(/\[([^\]]+)\]\(([^)]+)\)/g, function (match, label, src) {
            const hosted = renderHostedVideo(src, label, options);
            if (hosted) return takePlaceholder(embeds, hosted);
            if (isRemoteHttp(src) && classifyMedia(src)) {
                return takePlaceholder(embeds, renderRemoteReference(src, label, options));
            }
            const kind = classifyMedia(src);
            if (!kind) return match;
            return takePlaceholder(embeds, renderMediaEmbed(kind, src, label, workspacePath, options));
        });

        formatted = formatted.replace(/https?:\/\/[^\s<>"']+/gi, function (url) {
            const hosted = renderHostedVideo(url, '', options);
            if (hosted) return takePlaceholder(embeds, hosted);
            const kind = classifyMedia(url);
            if (!kind) return url;
            return takePlaceholder(embeds, renderRemoteReference(url, '', options));
        });

        const bareMedia = new RegExp('(^|[\\s>(])((?:[A-Za-z]:[\\\\/]|\\\\\\\\|\\.{1,2}[\\\\/]|/)?[^\\s`"\'<>|*?]+\\.(?:' + MEDIA_EXT_PATTERN + '))(?=$|[\\s<).,;:!?])', 'gi');
        formatted = formatted.replace(bareMedia, function (match, prefix, src) {
            const kind = classifyMedia(src);
            if (!kind) return match;
            return prefix + takePlaceholder(embeds, renderMediaEmbed(kind, src, '', workspacePath, options));
        });

        if (markedLib && typeof markedLib.parse === 'function') {
            formatted = sanitizeHtml(markedLib.parse(formatted));
        } else {
            formatted = escapeHtml(formatted).replace(/\n\n/g, '</p><p>').replace(/\n/g, '<br>');
            if (formatted.indexOf('<p>') !== 0) formatted = '<p>' + formatted + '</p>';
        }

        formatted = formatted.replace(/<img\b([^>]*?)src=["']([^"']+)["']([^>]*)>/gi, function (match, pre, src, post) {
            const kind = classifyMedia(src) || 'image';
            const altMatch = (pre + post).match(/alt=["']([^"']*)["']/i);
            if (isRemoteHttp(src)) return renderRemoteReference(src, altMatch ? altMatch[1] : '', options);
            return renderMediaEmbed(kind, src, altMatch ? altMatch[1] : '', workspacePath, options);
        });

        formatted = formatted.replace(/<a\b([^>]*?)href=["']([^"']+)["']([^>]*)>([\s\S]*?)<\/a>/gi, function (match, pre, href, post, label) {
            const hosted = renderHostedVideo(href, label.replace(/<[^>]+>/g, ''), options);
            if (hosted) return hosted;
            if (isRemoteHttp(href) && classifyMedia(href)) {
                return renderRemoteReference(href, label.replace(/<[^>]+>/g, ''), options);
            }
            const kind = classifyMedia(href);
            if (!kind) {
                if (isRemoteHttp(href) && isPrivateMode(options)) {
                    return '<a href="' + escapeHtml(href) + '" data-remote-confirm="1">' + label + '</a>';
                }
                return match;
            }
            return renderMediaEmbed(kind, href, label.replace(/<[^>]+>/g, ''), workspacePath, options);
        });

        codeBlocks.forEach(function (block, i) {
            formatted = formatted.replace('%%CODEBLOCK_' + i + '%%', renderCodeBlock(block, i, options));
            formatted = formatted.replace('<p>%%CODEBLOCK_' + i + '%%</p>', renderCodeBlock(block, i, options));
        });

        embeds.forEach(function (html, i) {
            formatted = formatted.split('%%EMBED_' + i + '%%').join(html);
            formatted = formatted.split('<p>%%EMBED_' + i + '%%</p>').join(html);
        });

        return formatted;
    }

    const MERMAID_SRC = '/static/vendor/mermaid/mermaid.min.js';
    let mermaidLoadPromise = null;

    function mermaidTheme() {
        const theme = (typeof document !== 'undefined' && document.body)
            ? document.body.getAttribute('data-theme')
            : 'dark';
        return theme === 'light' ? 'default' : 'dark';
    }

    function initializeMermaid() {
        if (!root.mermaid || typeof root.mermaid.initialize !== 'function') return;
        root.mermaid.initialize({
            startOnLoad: false,
            securityLevel: 'strict',
            theme: mermaidTheme()
        });
    }

    function loadMermaid() {
        if (root.mermaid && typeof root.mermaid.run === 'function') {
            initializeMermaid();
            return Promise.resolve(root.mermaid);
        }
        if (mermaidLoadPromise) return mermaidLoadPromise;
        mermaidLoadPromise = new Promise(function (resolve, reject) {
            if (typeof document === 'undefined') {
                mermaidLoadPromise = null;
                reject(new Error('Mermaid loader needs a document'));
                return;
            }
            const script = document.createElement('script');
            script.src = MERMAID_SRC;
            script.async = true;
            script.onload = function () {
                if (root.mermaid && typeof root.mermaid.run === 'function') {
                    initializeMermaid();
                    resolve(root.mermaid);
                } else {
                    mermaidLoadPromise = null;
                    reject(new Error('Mermaid failed to load'));
                }
            };
            script.onerror = function () {
                mermaidLoadPromise = null;
                reject(new Error('Mermaid failed to load'));
            };
            (document.head || document.documentElement).appendChild(script);
        });
        return mermaidLoadPromise;
    }

    function runMermaidNodes(rootEl) {
        const nodes = rootEl.querySelectorAll('.mermaid');
        if (!nodes.length) return;
        const paint = function () {
            const live = rootEl.querySelectorAll('.mermaid');
            if (!live.length || !root.mermaid || typeof root.mermaid.run !== 'function') return;
            try {
                initializeMermaid();
                root.mermaid.run({ nodes: live });
            } catch (err) {
                console.error('Mermaid render failed:', err);
            }
        };
        if (root.mermaid && typeof root.mermaid.run === 'function') {
            paint();
            return;
        }
        loadMermaid().then(paint).catch(function () {
            /* leave escaped source visible */
        });
    }

    function hydrate(rootEl) {
        if (!rootEl) return;
        rootEl.querySelectorAll('.inline-preview-toggle').forEach(function (btn) {
            if (btn.dataset.bound === '1') return;
            btn.dataset.bound = '1';
            btn.addEventListener('click', function () {
                const block = btn.closest('.rich-preview-block');
                if (!block) return;
                const mode = btn.dataset.previewMode;
                block.querySelectorAll('.inline-preview-toggle').forEach(function (other) {
                    other.classList.toggle('active', other === btn);
                });
                block.querySelectorAll('.rich-preview-pane').forEach(function (pane) {
                    pane.hidden = pane.dataset.pane !== mode;
                });
            });
        });

        rootEl.querySelectorAll('a[data-remote-confirm="1"]').forEach(function (anchor) {
            if (anchor.dataset.bound === '1') return;
            anchor.dataset.bound = '1';
            anchor.addEventListener('click', function (event) {
                event.preventDefault();
                const href = anchor.getAttribute('href') || '';
                const ask = root.CodeChatPrivacy && root.CodeChatPrivacy.confirmRemote
                    ? root.CodeChatPrivacy.confirmRemote(href)
                    : Promise.resolve(false);
                ask.then(function (ok) {
                    if (ok && href) root.open(href, '_blank', 'noopener,noreferrer');
                });
            });
        });

        runMermaidNodes(rootEl);
    }

    const api = {
        classifyMedia: classifyMedia,
        mediaUrl: mediaUrl,
        formatMessageContent: formatMessageContent,
        hydrate: hydrate,
        escapeHtml: escapeHtml,
        renderMediaEmbed: renderMediaEmbed,
        isRemoteHttp: isRemoteHttp
    };

    root.CodeChatEmbed = api;
    if (typeof module !== 'undefined' && module.exports) {
        module.exports = api;
    }
})(typeof window !== 'undefined' ? window : globalThis);
