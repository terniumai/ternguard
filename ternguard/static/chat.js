(() => {
  "use strict";

  const messagesEl = document.getElementById("messages");
  const welcomeEl = document.getElementById("welcome");
  const pendingEl = document.getElementById("pending");
  const replyStatusEl = document.getElementById("reply-status");
  const replyStatusText = pendingEl.querySelector(".chat-typing > span").textContent;
  const errorEl = document.getElementById("error-banner");
  const errorTextEl = document.getElementById("error-text");
  const errorDismissBtn = document.getElementById("error-dismiss");
  const statusEl = document.getElementById("connection-status");
  const scrollLatestBtn = document.getElementById("scroll-to-latest");
  const form = document.getElementById("composer");
  const input = document.getElementById("chat-input");
  const sendButton = document.getElementById("send-btn");
  const newChatButton = document.getElementById("new-chat");
  const endChatButton = document.getElementById("end-chat");
  const endedEl = document.getElementById("chat-ended");
  const endedNewChatButton = document.getElementById("ended-new-chat");

  const AVATAR_SVG =
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" ' +
    'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
    '<path d="M12 2 4 5v6c0 5 3.4 8.7 8 9 4.6-.3 8-4 8-9V5z"/></svg>';

  const RISK_LABELS = { low: "Risk level: low", medium: "Risk level: medium", high: "Risk level: high" };

  let sessionId = sessionStorage.getItem("ternguard_chat_session_id");
  let sending = false;
  let ending = false;

  function isNearBottom() {
    return messagesEl.scrollHeight - messagesEl.scrollTop - messagesEl.clientHeight < 80;
  }

  function scrollToBottom(smooth) {
    if (smooth && !window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
      messagesEl.scrollTo({ top: messagesEl.scrollHeight, behavior: "smooth" });
    } else {
      messagesEl.scrollTop = messagesEl.scrollHeight;
    }
    scrollLatestBtn.hidden = true;
  }

  function setStatus(text, state) {
    statusEl.textContent = text;
    statusEl.classList.remove("is-live", "is-error");
    if (state) {
      statusEl.classList.add(state);
    }
  }

  function addBubble(role, text, { risk = null, restored = false } = {}) {
    const stickToBottom = !restored && isNearBottom();
    welcomeEl.classList.add("is-hidden");

    const row = document.createElement("div");
    row.className = `chat-row ${role}`;
    row.classList.toggle("is-new", !restored);
    const riskLabel = role === "assistant" ? RISK_LABELS[risk] : undefined;
    if (role === "assistant") {
      const avatar = document.createElement("div");
      avatar.className = "chat-row-avatar";
      avatar.setAttribute("aria-hidden", "true");
      avatar.innerHTML = AVATAR_SVG;
      if (riskLabel) {
        row.dataset.risk = risk;
        avatar.title = riskLabel;
      }
      // Only the newest shield pulses.
      for (const current of messagesEl.querySelectorAll(".chat-row.is-current")) {
        current.classList.remove("is-current");
      }
      row.classList.add("is-current");
      row.appendChild(avatar);
    }

    const group = document.createElement("div");
    group.className = "chat-bubble-group";

    const bubble = document.createElement("div");
    bubble.className = `chat-bubble ${role}`;

    const author = document.createElement("span");
    author.className = "sr-only";
    author.textContent = role === "assistant" ? "ternguard: " : "You: ";
    bubble.appendChild(author);
    if (riskLabel) {
      const riskText = document.createElement("span");
      riskText.className = "sr-only";
      riskText.textContent = `${riskLabel}. `;
      bubble.appendChild(riskText);
    }
    const content = document.createElement("div");
    content.className = "chat-bubble-text";
    content.textContent = text;
    bubble.appendChild(content);
    group.appendChild(bubble);

    // Restored turns do not carry timestamps in the chat API.
    if (!restored && window.TernGuardTime) {
      const time = document.createElement("time");
      time.className = "chat-timestamp";
      const sentAt = new Date();
      time.dateTime = sentAt.toISOString();
      time.textContent = window.TernGuardTime.formatTime(sentAt) || "";
      time.title = window.TernGuardTime.formatExact(sentAt) || "";
      group.appendChild(time);
    }

    row.appendChild(group);
    messagesEl.insertBefore(row, pendingEl);

    if (restored) return;
    if (stickToBottom) {
      scrollToBottom(false);
    } else {
      scrollLatestBtn.hidden = false;
    }
  }

  function showError(message) {
    errorTextEl.textContent = message;
    errorEl.hidden = false;
  }

  function clearError() {
    errorEl.hidden = true;
    errorTextEl.textContent = "";
  }

  function setPending(isPending) {
    const stickToBottom = isNearBottom();
    pendingEl.hidden = !isPending;
    replyStatusEl.textContent = isPending ? replyStatusText : "";
    if (stickToBottom) scrollToBottom(false);
  }

  function updateComposerState() {
    const hasText = input.value.trim().length > 0;
    sendButton.disabled = sending || ending || !hasText || !sessionId;
    newChatButton.disabled = sending || ending;
    endChatButton.disabled = sending || ending || !sessionId;
  }

  function autoGrow() {
    const stickToBottom = isNearBottom();
    input.style.height = "auto";
    const maxHeight = parseFloat(getComputedStyle(input).maxHeight);
    const borderHeight = input.offsetHeight - input.clientHeight;
    const nextHeight = Math.min(input.scrollHeight + borderHeight, maxHeight);
    input.style.height = `${nextHeight}px`;
    input.style.overflowY = input.scrollHeight > input.clientHeight ? "auto" : "hidden";
    if (stickToBottom) scrollToBottom(false);
  }

  async function api(path, options) {
    const response = await fetch(path, {
      ...options,
      credentials: "same-origin",
      headers: { "Content-Type": "application/json", ...(options && options.headers) },
    });
    let body = null;
    try {
      body = await response.json();
    } catch (err) {
      body = null;
    }
    if (!response.ok) {
      const message = (body && body.error && body.error.message) || "Something went wrong.";
      const error = new Error(message);
      error.status = response.status;
      throw error;
    }
    return body;
  }

  async function ensureSession() {
    setStatus("Connecting…");
    if (sessionId) {
      try {
        const state = await api(`/api/sessions/${encodeURIComponent(sessionId)}`, { method: "GET" });
        if (state.status === "active") {
          messagesEl.setAttribute("aria-busy", "true");
          for (const turn of state.turns) {
            addBubble(turn.role, turn.text, { risk: turn.risk_indicator, restored: true });
          }
          scrollToBottom(false);
          setStatus("Online", "is-live");
          updateComposerState();
          return;
        }
        sessionId = null;
        sessionStorage.removeItem("ternguard_chat_session_id");
      } catch (err) {
        sessionId = null;
        sessionStorage.removeItem("ternguard_chat_session_id");
      } finally {
        messagesEl.removeAttribute("aria-busy");
      }
    }
    const created = await api("/api/sessions", { method: "POST", body: JSON.stringify({}) });
    sessionId = created.session_id;
    sessionStorage.setItem("ternguard_chat_session_id", sessionId);
    if (created.greeting) {
      addBubble("assistant", created.greeting, { risk: created.risk_indicator });
    }
    setStatus("Online", "is-live");
    updateComposerState();
  }

  function randomId() {
    if (window.crypto && window.crypto.randomUUID) {
      return window.crypto.randomUUID();
    }
    return `${Date.now()}-${Math.random().toString(16).slice(2)}`;
  }

  async function sendMessage(text) {
    if (sending || !sessionId) {
      return;
    }
    sending = true;
    clearError();
    addBubble("user", text);
    setPending(true);
    scrollToBottom(false);
    updateComposerState();
    const clientTurnId = randomId();
    try {
      const result = await api(`/api/sessions/${encodeURIComponent(sessionId)}/messages`, {
        method: "POST",
        body: JSON.stringify({ text, client_turn_id: clientTurnId }),
      });
      addBubble("assistant", result.text, { risk: result.risk_indicator });
    } catch (err) {
      if (err.status === 404) {
        sessionStorage.removeItem("ternguard_chat_session_id");
        sessionId = null;
        setStatus("Chat ended");
        showError("This chat is no longer active. Start a new chat to continue.");
      } else {
        if (!input.value) input.value = text;
        autoGrow();
        showError(err.status ? err.message : "Could not send that message. Check your connection and try again.");
      }
    } finally {
      setPending(false);
      sending = false;
      updateComposerState();
    }
  }

  form.addEventListener("submit", (event) => {
    event.preventDefault();
    const text = input.value.trim();
    if (!text || sending || ending || !sessionId) {
      return;
    }
    input.value = "";
    input.focus({ preventScroll: true });
    autoGrow();
    updateComposerState();
    sendMessage(text);
  });

  input.addEventListener("input", () => {
    autoGrow();
    updateComposerState();
  });

  input.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      form.requestSubmit();
    }
  });

  messagesEl.addEventListener("scroll", () => {
    if (isNearBottom()) {
      scrollLatestBtn.hidden = true;
    }
  });
  scrollLatestBtn.addEventListener("click", () => {
    messagesEl.focus({ preventScroll: true });
    scrollToBottom(true);
  });
  errorDismissBtn.addEventListener("click", () => {
    clearError();
    (input.disabled || !sessionId ? newChatButton : input).focus({ preventScroll: true });
  });

  async function newChat() {
    if (sending) return;

    const previousSessionId = sessionId;
    newChatButton.disabled = true;
    input.disabled = true;
    clearError();
    setPending(false);
    try {
      if (previousSessionId) {
        await api(`/api/sessions/${encodeURIComponent(previousSessionId)}/complete`, {
          method: "POST",
          body: JSON.stringify({}),
        });
      }
    } catch (err) {
      // Best effort -- the idle reaper finalizes the session server-side
      // even if this request fails.
    }
    sessionStorage.removeItem("ternguard_chat_session_id");
    sessionId = null;
    for (const row of messagesEl.querySelectorAll(".chat-row")) {
      row.remove();
    }
    endedEl.hidden = true;
    welcomeEl.classList.remove("is-hidden");
    scrollLatestBtn.hidden = true;
    input.value = "";
    autoGrow();
    setStatus("Connecting…");
    try {
      await ensureSession();
      input.disabled = false;
      input.focus();
    } catch (err) {
      setStatus("Connection issue", "is-error");
      showError(err.status ? err.message : "Could not start a new chat. Check your connection and try again.");
    } finally {
      newChatButton.disabled = false;
      updateComposerState();
    }
  }

  // Ends the chat on the server and keeps the conversation on screen.
  async function endChat() {
    if (sending || ending || !sessionId) return;
    ending = true;
    clearError();
    endChatButton.setAttribute("aria-busy", "true");
    endChatButton.querySelector("span").textContent = "Ending…";
    updateComposerState();
    try {
      await api(`/api/sessions/${encodeURIComponent(sessionId)}/complete`, { method: "POST", body: JSON.stringify({}) });
      sessionStorage.removeItem("ternguard_chat_session_id");
      sessionId = null;
      input.disabled = true;
      setStatus("Chat ended");
      endedEl.hidden = false;
      endedNewChatButton.focus();
    } catch (err) {
      showError(err.status ? `${err.message} Try ending the chat again.` : "Could not end the chat. Check your connection and try again.");
    } finally {
      ending = false;
      endChatButton.removeAttribute("aria-busy");
      endChatButton.querySelector("span").textContent = "End chat";
      updateComposerState();
    }
  }

  newChatButton.addEventListener("click", newChat);
  endedNewChatButton.addEventListener("click", newChat);
  endChatButton.addEventListener("click", endChat);

  updateComposerState();
  ensureSession().catch((err) => {
    setStatus("Connection issue", "is-error");
    showError(err.status ? err.message : "Could not connect. Check your connection and reload to try again.");
  });
})();
