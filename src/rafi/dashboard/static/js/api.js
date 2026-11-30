// 서버 API와 실시간 연결

(function (RaFi) {
  "use strict";

  const API = "/api/v1";
  const RECONNECT_MS = 3000;

  async function getJson(path) {
    const response = await fetch(`${API}${path}`);
    if (!response.ok) throw new Error(`${path}: ${response.status}`);
    return response.json();
  }

  async function loadSnapshot() {
    const [rooms, devices, alerts, occupancy, demo] = await Promise.all([
      getJson("/rooms"),
      getJson("/devices"),
      getJson("/alerts?limit=500"),
      getJson("/occupancy"),
      getJson("/demo"),
    ]);
    return { rooms, devices, alerts, occupancy, demo };
  }

  function getDevices() {
    return getJson("/devices");
  }

  // 서버가 받은 원본 메시지, 최근 것부터
  function getMessages(limit = 100) {
    return getJson(`/messages?limit=${limit}`);
  }

  // 응답 본문의 detail을 사람이 읽을 문장으로 (422 검사 실패 등)
  async function failure(response, what) {
    let reason = `${response.status}`;
    try {
      const body = await response.json();
      if (Array.isArray(body.detail)) reason = body.detail.map((d) => d.msg.replace(/^Value error, /, "")).join(" · ");
      else if (body.detail) reason = body.detail;
    } catch {
      // 본문이 JSON이 아니면 상태 코드만 보인다
    }
    const error = new Error(`${what}: ${reason}`);
    error.reason = reason;
    return error;
  }

  function getCleaning() {
    return getJson("/cleaning-windows");
  }

  // windows: [{ start: "10:00", end: "10:30" }, ...]
  async function putCleaning(windows) {
    const response = await fetch(`${API}/cleaning-windows`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ windows }),
    });
    if (!response.ok) throw await failure(response, "청소 시간대 저장");
    return response.json();
  }

  async function resetCleaning() {
    const response = await fetch(`${API}/cleaning-windows`, { method: "DELETE" });
    if (!response.ok) throw await failure(response, "청소 시간대 되돌리기");
    return response.json();
  }

  // 자세 프로그램 연동 상태. 서버가 연동을 안 켰으면 { enabled: false }, 오래된 서버(404)도 같게 본다
  async function getPoseStatus() {
    const response = await fetch(`${API}/pose/status`);
    if (response.status === 404) return { enabled: false };
    if (!response.ok) throw new Error(`/pose/status: ${response.status}`);
    return response.json();
  }

  // 시연 모드 { enabled, running }. 서버를 다시 켜면 꺼진다
  function getDemo() {
    return getJson("/demo");
  }

  async function putDemo(enabled) {
    const response = await fetch(`${API}/demo`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ enabled }),
    });
    if (!response.ok) throw await failure(response, "시연 모드 바꾸기");
    return response.json();
  }

  // kind: "radar" | "rf" | "pose". 서버가 가짜 송신기를 돌려 실제 경보 흐름으로 보낸다
  async function runDemo(kind) {
    const response = await fetch(`${API}/demo/run`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ kind }),
    });
    if (!response.ok) throw await failure(response, "시연 신호 보내기");
    return response.json();
  }

  async function postAck(alertId) {
    const response = await fetch(`${API}/alerts/${alertId}/ack`, { method: "POST" });
    if (!response.ok) throw new Error(`ack ${alertId}: ${response.status}`);
    return response.json();
  }

  // 끊기면 onClose를 부르고 RECONNECT_MS 뒤에 다시 연결한다
  function connectLive(handlers) {
    const scheme = location.protocol === "https:" ? "wss" : "ws";
    const ws = new WebSocket(`${scheme}://${location.host}${API}/ws`);
    ws.onopen = () => handlers.onOpen(ws);
    ws.onmessage = (event) => handlers.onMessage(JSON.parse(event.data));
    ws.onclose = () => {
      handlers.onClose();
      setTimeout(() => connectLive(handlers), RECONNECT_MS);
    };
  }

  RaFi.api = { getJson, loadSnapshot, getDevices, getMessages, postAck, getCleaning, putCleaning, resetCleaning, getDemo, putDemo, runDemo, getPoseStatus, connectLive };
})((window.RaFi = window.RaFi || {}));
