(function () {
  const form = document.getElementById("chat-form");
  const input = document.getElementById("chat-input");
  const messages = document.getElementById("messages");
  const error = document.getElementById("error");
  const button = document.getElementById("send-button");

  function getSessionId() {
    const key = "drone-chat-session-v1";
    const bytes = globalThis.crypto.getRandomValues(new Uint8Array(16));
    const freshId = Array.from(bytes, (value) => value.toString(16).padStart(2, "0")).join("");
    try {
      const existingId = sessionStorage.getItem(key);
      if (existingId && /^[a-f0-9]{32}$/.test(existingId)) return existingId;
      sessionStorage.setItem(key, freshId);
    } catch (_) {
      // 存储被禁用时，当前页面仍可以继续对话。
    }
    return freshId;
  }

  const sessionId = getSessionId();

  function addMessage(role, text) {
    const article = document.createElement("article");
    article.className = "message " + role;
    const speaker = document.createElement("span");
    speaker.className = "speaker";
    speaker.textContent = role === "user" ? "你" : "助手";
    const body = document.createElement("p");
    body.textContent = text;
    article.append(speaker, body);
    messages.appendChild(article);
    messages.scrollTop = messages.scrollHeight;
  }

  fetch("/config/llm")
    .then((response) => response.json())
    .then((payload) => {
      const data = payload.data || {};
      document.getElementById("model-status").textContent = data.model
        ? (data.provider || "LLM") + " · " + data.model
        : "模型配置不可用";
    })
    .catch(() => { document.getElementById("model-status").textContent = "模型配置不可用"; });

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const text = input.value.trim();
    if (!text || button.disabled) return;
    error.hidden = true;
    addMessage("user", text);
    input.value = "";
    button.disabled = true;
    try {
      const response = await fetch("/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ message: text, session_id: sessionId }),
      });
      const payload = await response.json();
      if (!response.ok) throw new Error(payload.detail || payload.message || "请求失败");
      addMessage("assistant", payload.response || "没有收到回复。");
    } catch (err) {
      error.textContent = "请求失败：" + (err.message || "请确认服务运行并检查 PyCharm 控制台日志。");
      error.hidden = false;
    } finally {
      button.disabled = false;
      input.focus();
    }
  });
})();
