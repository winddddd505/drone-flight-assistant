(function () {
  const form = document.getElementById("chat-form");
  const input = document.getElementById("chat-input");
  const messages = document.getElementById("messages");
  const error = document.getElementById("error");
  const button = document.getElementById("send-button");
  const historyList = document.getElementById("history-list");
  const historyStatus = document.getElementById("history-status");
  const activeTask = document.getElementById("active-task");
  const refreshHistoryButton = document.getElementById("refresh-history");
  const newChatButton = document.getElementById("new-chat");

  const SESSION_KEY = "drone-chat-session-v1";
  let selectedTaskId = null;

  function createSessionId() {
    const bytes = globalThis.crypto.getRandomValues(new Uint8Array(16));
    return Array.from(bytes, (value) => value.toString(16).padStart(2, "0")).join("");
  }

  function getSessionId() {
    const freshId = createSessionId();
    try {
      const existingId = sessionStorage.getItem(SESSION_KEY);
      if (existingId && /^[a-f0-9]{32}$/.test(existingId)) return existingId;
      sessionStorage.setItem(SESSION_KEY, freshId);
    } catch (_) {
      // 存储被禁用时，当前页面仍可以继续对话。
    }
    return freshId;
  }

  let sessionId = getSessionId();

  function resetSessionId() {
    sessionId = createSessionId();
    try {
      sessionStorage.setItem(SESSION_KEY, sessionId);
    } catch (_) {
      // 存储被禁用时仅在当前页面保留新会话标识。
    }
  }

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

  function statusLabel(status) {
    const labels = {
      awaiting_confirmation: "等待确认",
      confirmed: "已确认",
      needs_reassessment: "需要重新评估",
      incomplete: "评估未完成",
    };
    return labels[status] || status || "状态未知";
  }

  function formatDate(value) {
    if (!value) return "";
    const date = new Date(value);
    return Number.isNaN(date.getTime()) ? value : date.toLocaleString("zh-CN", { hour12: false });
  }

  function setActiveTask(task) {
    selectedTaskId = task ? task.task_id : null;
    activeTask.textContent = task
      ? `任务${String(task.task_no).padStart(2, "0")} · 第 ${task.current_revision} 版`
      : "新对话";
    activeTask.title = task ? task.task_id : "";
    historyList.querySelectorAll(".history-item").forEach((item) => {
      item.classList.toggle("selected", item.dataset.taskId === selectedTaskId);
    });
  }

  async function selectHistoryTask(task) {
    setActiveTask(task);
    error.hidden = true;
    try {
      const [detailResponse, messagesResponse] = await Promise.all([
        fetch(`/api/tasks/${task.task_id}`),
        fetch(`/api/tasks/${task.task_id}/messages?limit=100`),
      ]);
      const detailPayload = await detailResponse.json();
      const messagesPayload = await messagesResponse.json();
      if (!detailResponse.ok) {
        throw new Error(detailPayload.detail || "历史任务读取失败");
      }
      if (!messagesResponse.ok) {
        throw new Error(messagesPayload.detail || "历史对话读取失败");
      }
      const detail = detailPayload.data || task;
      const evaluations = detail.evaluations || [];
      const evaluation = evaluations[evaluations.length - 1];
      const historyMessages = (messagesPayload.data && messagesPayload.data.messages) || [];
      messages.replaceChildren();
      historyMessages.forEach((message) => addMessage(message.role, message.content));
      addMessage(
        "assistant",
        `${historyMessages.length ? "以上是该任务保存的历史对话。" : "该任务暂无可显示的历史对话。"}\n已载入任务${String(detail.task_no).padStart(2, "0")}\n当前版本：第 ${detail.current_revision} 版\n任务状态：${statusLabel(detail.task_status)}\n评估状态：${statusLabel(evaluation && evaluation.evaluation_status)}\n\n你可以继续输入，例如“把电量改成65%”。`
      );
      input.focus();
    } catch (err) {
      setActiveTask(null);
      error.textContent = "载入历史任务失败：" + (err.message || "请稍后重试。");
      error.hidden = false;
    }
  }

  function renderHistory(tasks) {
    historyList.replaceChildren();
    historyStatus.hidden = tasks.length > 0;
    historyStatus.textContent = tasks.length ? "" : "暂无已确认的历史任务";
    tasks.forEach((task) => {
      const item = document.createElement("button");
      item.type = "button";
      item.className = "history-item";
      item.dataset.taskId = task.task_id;

      const title = document.createElement("strong");
      title.textContent = `任务${String(task.task_no).padStart(2, "0")}`;
      const meta = document.createElement("span");
      meta.textContent = `第 ${task.current_revision} 版 · ${statusLabel(task.task_status)}`;
      const date = document.createElement("small");
      date.textContent = formatDate(task.updated_at);
      item.append(title, meta, date);
      item.addEventListener("click", () => selectHistoryTask(task));
      historyList.appendChild(item);
    });
    setActiveTask(tasks.find((task) => task.task_id === selectedTaskId) || null);
  }

  async function loadHistory() {
    refreshHistoryButton.disabled = true;
    historyStatus.hidden = false;
    historyStatus.textContent = "正在加载历史任务……";
    try {
      const response = await fetch("/api/tasks?limit=20");
      const payload = await response.json();
      if (!response.ok) throw new Error(payload.detail || "历史任务加载失败");
      renderHistory(payload.data || []);
    } catch (err) {
      historyStatus.hidden = false;
      historyStatus.textContent = "历史任务加载失败";
      error.textContent = "历史任务加载失败：" + (err.message || "请稍后重试。");
      error.hidden = false;
    } finally {
      refreshHistoryButton.disabled = false;
    }
  }

  function startNewChat() {
    selectedTaskId = null;
    resetSessionId();
    setActiveTask(null);
    messages.replaceChildren();
    addMessage("assistant", "已开始新对话。你可以描述新的飞行任务或查询天气信息。");
    error.hidden = true;
    input.value = "";
    input.focus();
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

  refreshHistoryButton.addEventListener("click", loadHistory);
  newChatButton.addEventListener("click", startNewChat);
  loadHistory();

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const text = input.value.trim();
    if (!text || button.disabled) return;
    error.hidden = true;
    addMessage("user", text);
    input.value = "";
    button.disabled = true;
    try {
      const requestBody = selectedTaskId
        ? { message: text, task_id: selectedTaskId }
        : { message: text, session_id: sessionId };
      const response = await fetch("/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(requestBody),
      });
      const payload = await response.json();
      if (!response.ok) throw new Error(payload.detail || payload.message || "请求失败");
      addMessage("assistant", payload.response || "没有收到回复。");
      if (payload.task_id) {
        selectedTaskId = payload.task_id;
        activeTask.textContent = `当前任务 · 第 ${payload.task_revision || 1} 版`;
        activeTask.title = payload.task_id;
        await loadHistory();
      }
    } catch (err) {
      error.textContent = "请求失败：" + (err.message || "请确认服务运行并检查 PyCharm 控制台日志。");
      error.hidden = false;
    } finally {
      button.disabled = false;
      input.focus();
    }
  });
})();
