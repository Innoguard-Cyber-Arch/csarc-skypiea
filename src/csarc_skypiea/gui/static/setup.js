// The first-run setup page: two answers, then the full GUI on the same page.

const form = document.getElementById("setup-form");
const errorLine = document.getElementById("setup-error");
const go = document.getElementById("setup-go");

async function readDefaults() {
  const response = await fetch("/api/setup");
  if (!response.ok) {
    errorLine.textContent = "讀不到預設值，請重新開啟網址。";
    return;
  }
  const data = await response.json();
  document.getElementById("notes").value = data.notes;
  document.getElementById("sources").value = data.sources;
  document.getElementById("setup-config").textContent =
    "設定會寫到：" + data.config;
}

// The setup server stops and the GUI starts on the same port, so the first
// requests can fail while the port changes hands.
async function waitForGui() {
  for (let attempt = 0; attempt < 60; attempt += 1) {
    try {
      const response = await fetch("/api/workspace");
      if (response.ok) {
        window.location.replace("/");
        return;
      }
    } catch (error) {
      // The port is between servers: try again.
    }
    await new Promise((resolve) => setTimeout(resolve, 500));
  }
  errorLine.textContent =
    "設定已寫好，但畫面沒有啟動。請看執行 csarc-skypiea gui 的終端機。";
}

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  errorLine.textContent = "";
  go.disabled = true;
  const body = {
    notes: document.getElementById("notes").value,
    sources: document.getElementById("sources").value,
  };
  let response;
  try {
    response = await fetch("/api/write/setup", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
  } catch (error) {
    errorLine.textContent = "連不到程式，請看執行 csarc-skypiea gui 的終端機。";
    go.disabled = false;
    return;
  }
  if (!response.ok) {
    let message = "沒有寫入設定。";
    try {
      message = (await response.json()).error || message;
    } catch (error) {
      // Keep the general message.
    }
    errorLine.textContent = message;
    go.disabled = false;
    return;
  }
  go.textContent = "正在開啟…";
  await waitForGui();
});

readDefaults();
