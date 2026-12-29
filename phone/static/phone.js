(() => {
  const pairScreen = document.getElementById("pair-screen");
  const appShell = document.getElementById("app-shell");
  const pairForm = document.getElementById("pair-form");
  const pinInput = document.getElementById("pin-input");
  const pairError = document.getElementById("pair-error");
  const thread = document.getElementById("thread");
  const emptyState = document.getElementById("empty-state");
  const chatList = document.getElementById("chat-list");
  const chatTitle = document.getElementById("chat-title");
  const modelStatus = document.getElementById("model-status");
  const composer = document.getElementById("composer");
  const promptEl = document.getElementById("prompt");
  const sendBtn = document.getElementById("send-btn");
  const stopBtn = document.getElementById("stop-btn");
  const photoBtn = document.getElementById("photo-btn");
  const imageInput = document.getElementById("image-input");
  const photoPreview = document.getElementById("photo-preview");
  const photoPreviewImg = document.getElementById("photo-preview-img");
  const clearPhoto = document.getElementById("clear-photo");
  const micBtn = document.getElementById("mic-btn");
  const speakToggle = document.getElementById("speak-toggle");
  const liveStatus = document.getElementById("live-status");
  const drawer = document.getElementById("drawer");
  const drawerBackdrop = document.getElementById("drawer-backdrop");
  const menuBtn = document.getElementById("menu-btn");
  const newChatBtn = document.getElementById("new-chat-btn");
  const closeDrawerBtn = document.getElementById("close-drawer-btn");
  const replyAudio = document.getElementById("reply-audio");

  const state = {
    conversationId: null,
    photo: null,
    recorder: null,
    chunks: [],
    speak: localStorage.getItem("codechat-phone-speak") !== "0",
    busy: false,
  };

  function setSpeakUi() {
    speakToggle.setAttribute("aria-pressed", state.speak ? "true" : "false");
    speakToggle.textContent = state.speak ? "🔊" : "🔇";
  }

  function showStatus(text) {
    liveStatus.hidden = !text;
    liveStatus.textContent = text || "";
  }

  function renderMarkdown(text) {
    const raw = window.marked ? marked.parse(text || "", { breaks: true }) : (text || "");
    const clean = window.DOMPurify ? DOMPurify.sanitize(raw) : raw;
    const wrap = document.createElement("div");
    wrap.innerHTML = clean;
    wrap.querySelectorAll("a, img, iframe, video, audio, source, link").forEach((node) => {
      const url = node.getAttribute("href") || node.getAttribute("src") || "";
      const local = url.startsWith("/") || url.startsWith("blob:") || url.startsWith("data:");
      if (!local) {
        const replacement = document.createTextNode(node.textContent || node.getAttribute("alt") || "");
        node.replaceWith(replacement);
      }
    });
    return wrap.innerHTML;
  }

  function addBubble(role, content, extras = {}) {
    emptyState.hidden = true;
    const bubble = document.createElement("article");
    bubble.className = `bubble ${role}`;
    if (extras.thinking) {
      const think = document.createElement("div");
      think.className = "thinking";
      think.textContent = extras.thinking;
      bubble.appendChild(think);
    }
    const body = document.createElement("div");
    body.className = "bubble-body";
    if (role === "assistant") {
      body.innerHTML = renderMarkdown(content || "");
    } else {
      body.textContent = content || "";
    }
    bubble.appendChild(body);
    (extras.attachments || []).forEach((item) => {
      if (item.kind === "image" && item.id) {
        const img = document.createElement("img");
        img.className = "attach";
        img.alt = item.name || "Photo";
        img.src = `/uploads/${item.id}`;
        bubble.appendChild(img);
      }
    });
    thread.appendChild(bubble);
    thread.scrollTop = thread.scrollHeight;
    return bubble;
  }

  async function api(path, options = {}) {
    const response = await fetch(path, { credentials: "same-origin", ...options });
    if (response.status === 401) {
      showPair();
      throw new Error("Pair this phone first");
    }
    return response;
  }

  function showPair() {
    closeDrawer();
    pairScreen.hidden = false;
    appShell.hidden = true;
  }

  function showApp() {
    pairScreen.hidden = true;
    appShell.hidden = false;
  }

  async function refreshStatus() {
    const response = await api("/api/status");
    const data = await response.json();
    const model = data.model || {};
    const modelName = model.model_label || model.model || "Local model";
    const hostName = model.pc_name || "PC";
    modelStatus.textContent = model.ok
      ? `${modelName} connected to ${hostName}`
      : (model.detail || "Model offline");
  }

  async function refreshChats() {
    const response = await api("/api/conversations");
    const data = await response.json();
    chatList.replaceChildren();
    (data.conversations || []).forEach((chat) => {
      const item = document.createElement("button");
      item.type = "button";
      item.className = "chat-item" + (chat.id === state.conversationId ? " active" : "");
      item.innerHTML = `<strong></strong><small></small>`;
      item.querySelector("strong").textContent = chat.name || "Chat";
      item.querySelector("small").textContent = chat.last_updated || "";
      item.addEventListener("click", () => openChat(chat.id));
      chatList.appendChild(item);
    });
  }

  async function openChat(id) {
    const response = await api(`/api/conversations/${id}`);
    if (!response.ok) return;
    const data = await response.json();
    state.conversationId = data.id;
    chatTitle.textContent = data.name || "Chat";
    thread.querySelectorAll(".bubble").forEach((node) => node.remove());
    emptyState.hidden = (data.messages || []).length > 0;
    (data.messages || []).forEach((message) => {
      addBubble(message.role, message.content, message);
    });
    closeDrawer();
    refreshChats();
  }

  async function newChat() {
    const response = await api("/api/conversations", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name: "New chat" }),
    });
    const data = await response.json();
    await openChat(data.id);
  }

  function openDrawer() {
    drawer.hidden = false;
    drawerBackdrop.hidden = false;
    refreshChats();
  }

  function closeDrawer() {
    drawer.hidden = true;
    drawerBackdrop.hidden = true;
  }

  function setBusy(busy) {
    state.busy = busy;
    sendBtn.hidden = busy;
    stopBtn.hidden = !busy;
    promptEl.disabled = busy;
  }

  async function speakText(text) {
    if (!state.speak || !text) return;
    const response = await api("/api/speak", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text }),
    });
    if (!response.ok) return;
    const blob = await response.blob();
    replyAudio.src = URL.createObjectURL(blob);
    try { await replyAudio.play(); } catch (_err) { /* iOS may require a tap */ }
  }

  async function sendTurn({ prompt = "", voiceBlob = null } = {}) {
    if (state.busy) return;
    const text = (prompt || "").trim();
    if (!text && !state.photo && !voiceBlob) return;
    setBusy(true);
    showStatus(voiceBlob ? "Listening…" : "Sending…");
    const body = new FormData();
    if (state.conversationId) body.append("conversation_id", String(state.conversationId));
    if (text) body.append("prompt", text);
    if (state.photo) body.append("image", state.photo, state.photo.name || "photo.jpg");
    if (voiceBlob) body.append("voice", voiceBlob, voiceBlob.name || "voice.m4a");
    promptEl.value = "";
    clearSelectedPhoto();

    const userBubble = addBubble("user", text || (voiceBlob ? "Voice message" : "Photo"));
    const assistant = addBubble("assistant", "");
    const assistantBody = assistant.querySelector(".bubble-body");

    try {
      const response = await api("/api/chat", { method: "POST", body });
      if (!response.ok) {
        const err = await response.json().catch(() => ({ error: "Could not send" }));
        throw new Error(err.error || "Could not send");
      }
      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      let visible = "";
      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const parts = buffer.split("\n\n");
        buffer = parts.pop() || "";
        for (const part of parts) {
          const line = part.split("\n").find((item) => item.startsWith("data: "));
          if (!line) continue;
          const event = JSON.parse(line.slice(6));
          if (event.type === "conversation") {
            state.conversationId = event.id;
          } else if (event.type === "transcript") {
            userBubble.querySelector(".bubble-body").textContent = event.text;
          } else if (event.type === "status") {
            showStatus(event.message || "");
          } else if (event.type === "thinking") {
            let think = assistant.querySelector(".thinking");
            if (!think) {
              think = document.createElement("div");
              think.className = "thinking";
              assistant.insertBefore(think, assistantBody);
            }
            think.textContent = event.text || "";
          } else if (event.type === "token") {
            visible = event.text || "";
            assistantBody.innerHTML = renderMarkdown(visible);
            thread.scrollTop = thread.scrollHeight;
          } else if (event.type === "done") {
            visible = event.text || visible;
            assistantBody.innerHTML = renderMarkdown(visible);
            showStatus("");
            await speakText(visible);
          } else if (event.type === "error") {
            throw new Error(event.error || "The model failed");
          }
        }
      }
      await refreshChats();
      if (state.conversationId) {
        const loaded = await api(`/api/conversations/${state.conversationId}`);
        const data = await loaded.json();
        chatTitle.textContent = data.name || "Chat";
      }
    } catch (err) {
      assistantBody.textContent = err.message || "Could not send";
      showStatus("");
    } finally {
      setBusy(false);
    }
  }

  function clearSelectedPhoto() {
    state.photo = null;
    photoPreview.hidden = true;
    photoPreviewImg.removeAttribute("src");
    imageInput.value = "";
  }

  async function toggleMic() {
    if (state.recorder && state.recorder.state === "recording") {
      state.recorder.stop();
      return;
    }
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      showStatus("This browser needs HTTPS for the microphone.");
      return;
    }
    const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    const mime = MediaRecorder.isTypeSupported("audio/mp4")
      ? "audio/mp4"
      : (MediaRecorder.isTypeSupported("audio/webm") ? "audio/webm" : "");
    const recorder = mime ? new MediaRecorder(stream, { mimeType: mime }) : new MediaRecorder(stream);
    state.chunks = [];
    recorder.ondataavailable = (event) => {
      if (event.data && event.data.size) state.chunks.push(event.data);
    };
    recorder.onstop = async () => {
      micBtn.classList.remove("recording");
      stream.getTracks().forEach((track) => track.stop());
      const blob = new Blob(state.chunks, { type: recorder.mimeType || "audio/mp4" });
      blob.name = (recorder.mimeType || "").includes("webm") ? "voice.webm" : "voice.m4a";
      await sendTurn({ voiceBlob: blob });
    };
    state.recorder = recorder;
    recorder.start();
    micBtn.classList.add("recording");
    showStatus("Listening… tap the mic again to send");
  }

  pairForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    pairError.hidden = true;
    const response = await fetch("/api/pair", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      credentials: "same-origin",
      body: JSON.stringify({ pin: pinInput.value.trim() }),
    });
    if (!response.ok) {
      const data = await response.json().catch(() => ({ error: "Wrong PIN" }));
      pairError.hidden = false;
      pairError.textContent = data.error || "Wrong PIN";
      return;
    }
    showApp();
    await bootApp();
  });

  composer.addEventListener("submit", (event) => {
    event.preventDefault();
    sendTurn({ prompt: promptEl.value });
  });
  promptEl.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      sendTurn({ prompt: promptEl.value });
    }
  });
  photoBtn.addEventListener("click", () => imageInput.click());
  imageInput.addEventListener("change", () => {
    const file = imageInput.files && imageInput.files[0];
    if (!file) return;
    state.photo = file;
    photoPreview.hidden = false;
    photoPreviewImg.src = URL.createObjectURL(file);
  });
  clearPhoto.addEventListener("click", clearSelectedPhoto);
  micBtn.addEventListener("click", () => toggleMic().catch((err) => showStatus(err.message)));
  stopBtn.addEventListener("click", async () => {
    if (!state.conversationId) return;
    await api("/api/stop", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ conversation_id: state.conversationId }),
    });
  });
  speakToggle.addEventListener("click", () => {
    state.speak = !state.speak;
    localStorage.setItem("codechat-phone-speak", state.speak ? "1" : "0");
    setSpeakUi();
  });
  menuBtn.addEventListener("click", openDrawer);
  drawerBackdrop.addEventListener("click", closeDrawer);
  closeDrawerBtn.addEventListener("click", closeDrawer);
  newChatBtn.addEventListener("click", () => newChat());

  async function bootApp() {
    setSpeakUi();
    await refreshStatus();
    await refreshChats();
    if ("serviceWorker" in navigator) {
      navigator.serviceWorker.register("/sw.js").catch(() => {});
    }
  }

  async function boot() {
    const response = await fetch("/api/session", { credentials: "same-origin" });
    if (response.ok) {
      showApp();
      await bootApp();
    } else {
      showPair();
    }
  }

  function fitAppToScreen() {
    const viewport = window.visualViewport;
    const height = Math.round(viewport ? viewport.height : window.innerHeight);
    const width = Math.round(viewport ? viewport.width : window.innerWidth);
    document.documentElement.style.setProperty("--app-height", `${height}px`);
    document.documentElement.style.setProperty("--app-width", `${width}px`);
  }

  fitAppToScreen();
  window.addEventListener("resize", fitAppToScreen);
  window.addEventListener("orientationchange", fitAppToScreen);
  if (window.visualViewport) {
    window.visualViewport.addEventListener("resize", fitAppToScreen);
    window.visualViewport.addEventListener("scroll", fitAppToScreen);
  }
  promptEl.addEventListener("focus", () => {
    fitAppToScreen();
    window.setTimeout(fitAppToScreen, 250);
  });

  boot().catch(() => showPair());
})();
