/* Scoped User Chatbot UI Controller for RESQ360 */

(function initUserChatbot() {
  if (document.getElementById("resqChatFab")) return;

  const fab = document.createElement("button");
  fab.id = "resqChatFab";
  fab.type = "button";
  fab.className = "resq-chat-fab";
  fab.setAttribute("aria-label", "Open RESQ360 Assistant");
  fab.innerHTML = "&#128172;";

  const hint = document.createElement("div");
  hint.id = "resqChatHint";
  hint.className = "resq-chat-hint";
  hint.textContent = "Need help? Ask me";

  const panel = document.createElement("section");
  panel.id = "resqChatPanel";
  panel.className = "resq-chat-panel hidden";
  panel.setAttribute("role", "dialog");
  panel.setAttribute("aria-modal", "false");
  panel.setAttribute("aria-label", "RESQ360 Assistant Chat");
  panel.innerHTML = `
    <div class="resq-chat-header">
      <div>
        <div class="fw-bold">RESQ360 Assistant</div>
        <div style="font-size:0.74rem; opacity:0.8;">Ambulance, Status, Hospitals &amp; First-Aid</div>
      </div>
      <button id="resqChatClose" type="button" class="btn btn-outline-light btn-sm" aria-label="Close chat">Close</button>
    </div>
    <div id="resqChatMessages" class="resq-chat-messages" aria-live="polite"></div>
    <div id="resqChatChips" class="chat-chips"></div>
    <form id="resqChatForm" class="resq-chat-form">
      <input id="resqChatInput" type="text" maxlength="300" class="resq-chat-input"
             placeholder="Ask about your ambulance, status, hospitals..." aria-label="Chat message" />
      <button id="resqChatSend" type="submit" class="btn btn-danger btn-sm" disabled>Send</button>
    </form>
  `;

  document.body.appendChild(fab);
  document.body.appendChild(hint);
  document.body.appendChild(panel);

  // Show hint bubble after 2.5s, stay 6s, then fade out
  setTimeout(() => {
    if (panel.classList.contains("hidden")) {
      hint.classList.add("visible");
      setTimeout(() => hint.classList.remove("visible"), 6000);
    }
  }, 2500);

  const msgsEl = document.getElementById("resqChatMessages");
  const chipsEl = document.getElementById("resqChatChips");
  const inputEl = document.getElementById("resqChatInput");
  const sendEl = document.getElementById("resqChatSend");
  const closeEl = document.getElementById("resqChatClose");

  let isSending = false;
  let initialized = false;

  function appendMsg(role, text, actions = []) {
    const bubble = document.createElement("div");
    bubble.className = `chat-msg ${role === "user" ? "chat-msg-user" : "chat-msg-bot"}`;
    const body = document.createElement("div");
    body.textContent = text;
    bubble.appendChild(body);

    if (Array.isArray(actions) && actions.length) {
      const actWrap = document.createElement("div");
      actWrap.className = "chat-actions";
      actions.forEach((a) => {
        const link = document.createElement("a");
        link.className = "btn btn-sm " + (a.type === "call" ? "btn-success" : "btn-primary");
        link.textContent = a.label;
        link.href = a.value;
        if (String(a.value).startsWith("http")) {
          link.target = "_blank";
          link.rel = "noopener noreferrer";
        }
        actWrap.appendChild(link);
      });
      bubble.appendChild(actWrap);
    }

    const ts = document.createElement("span");
    ts.className = "chat-msg-time";
    ts.textContent = typeof formatClockIST === "function" ? formatClockIST() : new Date().toLocaleTimeString();
    bubble.appendChild(ts);

    msgsEl.appendChild(bubble);
    msgsEl.scrollTop = msgsEl.scrollHeight;
  }

  function renderChips(chips) {
    chipsEl.innerHTML = "";
    (chips || []).forEach((label) => {
      const b = document.createElement("button");
      b.type = "button";
      b.className = "chat-chip-btn";
      b.textContent = label;
      b.onclick = () => sendMessage(label);
      chipsEl.appendChild(b);
    });
  }

  function syncSendBtn() {
    sendEl.disabled = isSending || !inputEl.value.trim();
  }

  async function sendMessage(text) {
    const clean = (text || "").trim();
    if (!clean || isSending) return;
    isSending = true;
    syncSendBtn();
    appendMsg("user", clean);
    inputEl.value = "";

    const typing = document.createElement("div");
    typing.className = "chat-msg chat-msg-bot";
    typing.innerHTML = `<span class="typing-dots" aria-label="Typing"><span></span><span></span><span></span></span>`;
    msgsEl.appendChild(typing);
    msgsEl.scrollTop = msgsEl.scrollHeight;

    try {
      const res = await apiFetch("/api/chat", {
        method: "POST",
        body: JSON.stringify({ message: clean }),
      });
      typing.remove();
      appendMsg("bot", res.reply, res.actions || []);
      renderChips(res.chips || []);
    } catch (err) {
      typing.remove();
      appendMsg("bot", err.message || "Unable to reach assistant right now. Please try again.");
    } finally {
      isSending = false;
      syncSendBtn();
    }
  }

  function openPanel() {
    hint.classList.remove("visible");
    panel.classList.remove("hidden");
    fab.classList.add("hidden");
    if (!initialized) {
      initialized = true;
      appendMsg(
        "bot",
        "Hi! I can help with your ambulance location, driver details, request status, nearby hospitals, emergency numbers (112/108), Medical ID, and first-aid basics."
      );
      renderChips([
        "Where is my ambulance?",
        "My request status",
        "Available ambulances",
        "Nearby hospitals",
        "Emergency numbers",
      ]);
    }
    setTimeout(() => inputEl.focus(), 50);
  }

  function closePanel() {
    panel.classList.add("hidden");
    fab.classList.remove("hidden");
    fab.focus();
  }

  fab.addEventListener("click", openPanel);
  closeEl.addEventListener("click", closePanel);
  inputEl.addEventListener("input", syncSendBtn);
  document.getElementById("resqChatForm").addEventListener("submit", (e) => {
    e.preventDefault();
    sendMessage(inputEl.value);
  });
  panel.addEventListener("keydown", (e) => {
    if (e.key === "Escape") closePanel();
  });
})();
