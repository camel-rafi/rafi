// RaFi 관리자 대시보드 시작점
//
// 연결 순서 (데이터 규칙 '대시보드 연동'):
//   1. WebSocket 연결
//   2. GET /rooms, /devices, /alerts로 현재 상태 읽기
//   3. 이후 변경은 WebSocket 메시지로 반영
//   4. 끊기면 화면에 표시하고 1번부터 다시
//
// 파일 구성
//   js/dom.js      화면 도우미, 등급·시각 표시, 목록 갱신(syncList)
//   js/notify.js   탭 제목의 미확인 수, 새 L2 경보 소리
//   js/api.js      서버 조회·확인 처리·WebSocket
//   js/store.js    상태 보관과 변경 알림
//   js/views/*.js  화면 (home 개요, alerts 경보 목록, detail 경보 상세, space 공간 보기, devices 장비·수신 기록,
//                  settings 설정)
//                  과 그리기 부품 (plan 평면도, room3d 칸 3D)
//   js/router.js   해시 주소 → 화면
//
// import(모듈) 대신 일반 script를 index.html에 적힌 순서대로 읽고 window.RaFi에 모은다.
// Windows에서는 레지스트리 설정에 따라 .js가 text/plain으로 제공될 수 있는데,
// 그러면 모듈 script는 브라우저가 실행하지 않기 때문이다.

(function (RaFi) {
  "use strict";

  const { api, store, router, views, notify } = RaFi;
  const { element, link, hhmm, clock, refreshRelative } = RaFi.dom;

  const DEVICE_POLL_MS = 10000;
  const TICK_MS = 30000; // "3분 전" 같은 표시와 개요의 "지금" 위치를 옮기는 간격
  const ONGOING_CHECK_MS = 1000; // 진행 중이던 사건이 끝났는지 확인하는 간격 (바뀔 때만 다시 그린다)
  const KIND = { radar: "행동 감지 센서", rf: "전파 감지 센서" };

  function handleMessage(message) {
    if (message.type === "alert.created" || message.type === "alert.updated") {
      const previous = store.state.alerts.get(message.payload.alert_id);
      store.putAlert(message.payload);
      notify.onAlert(previous, message.payload);
    } else if (message.type === "device.status") {
      store.putDevice(message.payload);
    } else if (message.type === "room.occupancy") {
      store.putOccupancy(message.payload);
    } else if (message.type === "cleaning.updated") {
      store.putCleaning(message.payload);
    }
  }

  async function pollDevices() {
    // device.status는 연결 여부가 바뀔 때만 오므로, 마지막 수신 시각은 따로 읽어 온다
    try {
      store.setDevices(await api.getDevices());
    } catch {
      // 서버가 꺼져 있으면 WebSocket 쪽에서 끊김을 표시한다
    }
  }

  // ---------- 머리글 (모든 화면 공통) ----------

  function renderHeader(change) {
    const { state } = store;

    if (change.kind === "connection") {
      // 끊긴 동안에는 화면을 흐리게 하고 확인 버튼을 막는다. 보이는 내용이 언제 기준인지 알린다
      const offline = !state.connected && state.loaded;
      document.body.classList.toggle("offline", offline);
      const banner = document.getElementById("connection");
      banner.textContent = offline
        ? `서버 연결 끊김 · ${hhmm(clock(state.disconnectedAt))} 기준 화면 · 다시 연결하는 중…`
        : "서버 연결 끊김 · 다시 연결하는 중…";
      banner.hidden = state.connected;
    }

    if (["all", "devices", "connection"].includes(change.kind)) renderDeviceWarning();

    if (change.kind === "all" && state.room) {
      document.getElementById("room-name").textContent = `화장실 ${state.room.name}`;
    }

    // 청소 칩은 지금이 청소 시간대일 때만 보인다. 일정 전체는 설정 화면에서 본다
    if (["all", "cleaning", "tick"].includes(change.kind) && state.room) {
      const chip = document.getElementById("cleaning");
      const now = clock(new Date().toISOString());
      // 끝 시각은 포함하지 않는다. 자정을 넘는 시간대는 설정에서 둘로 나눠 저장된다
      const current = state.room.cleaning_windows.find((w) => w.start <= now && now < w.end);
      chip.hidden = !current;
      if (current) chip.textContent = `청소 중 ~${hhmm(current.end)}`;
    }

    if ((change.kind === "all" || change.kind === "devices") && state.room) {
      const box = document.getElementById("devices");
      box.replaceChildren();
      for (const deviceId of Object.keys(state.room.devices)) {
        const device = state.devices.get(deviceId);
        const online = Boolean(device && device.online);
        const chip = element("span", `chip ${online ? "ok" : "bad"}`);
        chip.append(element("span", "dot"));
        chip.append(`${KIND[device ? device.kind : ""] || deviceId} ${online ? "연결" : "끊김"}`);
        if (device && device.error) chip.title = device.error;
        box.append(chip);
      }
    }

    if (["all", "occupancy", "connection"].includes(change.kind)) renderOccupancy();

    if (change.kind === "all" || change.kind === "alert") {
      const count = store.unackedAlerts().length;
      const badge = document.getElementById("nav-unacked");
      badge.textContent = count;
      badge.hidden = count === 0;
      notify.setUnackedCount(count);
    }
  }

  // 칸 사용 여부 (레이더의 사람 있음 판단). 구역은 쓰지 않는다.
  // 레이더 정보가 끊겼거나 서버와 끊겼으면 숨긴다. 끊긴 건 장비 칩과 경고 띠가 따로 알린다
  function renderOccupancy() {
    const chip = document.getElementById("occupancy");
    const occupied = store.state.connected ? store.roomOccupied() : null;
    chip.hidden = occupied === null;
    if (occupied === null) return;
    chip.className = `chip occupancy ${occupied ? "in-use" : "vacant"}`;
    chip.replaceChildren(element("span", "occupancy-mark"), occupied ? "칸 사용 중" : "칸 비어 있음");
    chip.querySelector(".occupancy-mark").setAttribute("aria-hidden", "true");
  }

  // 장비가 끊기면 무엇을 판단하지 못하는지 한 줄로 알린다 (융합 규칙: L2는 레이더와 RF가 모두 있어야 한다).
  // 장비 ID·끊긴 이유·마지막 수신 시각은 장비 화면에서 본다
  const DOWN_TEXT = {
    radar: "행동 감지 센서가 끊겨 위치를 알 수 없습니다.",
    rf: "전파 감지 센서가 끊겨 카메라 여부를 알 수 없습니다.",
    both: "센서가 모두 끊겨 감지가 멈췄습니다.",
  };

  function renderDeviceWarning() {
    const { state } = store;
    const box = document.getElementById("device-warning");
    // 서버와 끊겼을 때는 장비 상태도 오래된 값이므로 서버 끊김 배너만 보인다
    if (!state.loaded || !state.connected || !state.room) {
      box.hidden = true;
      return;
    }
    const down = new Set();
    for (const deviceId of Object.keys(state.room.devices)) {
      const device = state.devices.get(deviceId);
      if (device && !device.online) down.add(device.kind === "radar" ? "radar" : "rf");
    }
    const key = down.size === 2 ? "both" : [...down][0];
    box.hidden = !key;
    if (key) box.replaceChildren(element("span", "", DOWN_TEXT[key]), link("#/devices", "", "장비 상태 보기 →"));
  }

  function setActiveNav(routeName) {
    for (const navLink of document.querySelectorAll(".nav a")) {
      if (navLink.dataset.route === routeName) navLink.setAttribute("aria-current", "page");
      else navLink.removeAttribute("aria-current");
    }
  }

  // ---------- 시작 ----------

  const screen = router.create(
    document.getElementById("view"),
    [
      { name: "home", pattern: /^#\/?$/, view: views.home },
      { name: "alerts", pattern: /^#\/alerts\/?$/, view: views.alerts },
      { name: "alerts", pattern: /^#\/alerts\/(\d+)\/?$/, view: views.detail },
      { name: "space", pattern: /^#\/space(?:\/([\w-]+))?\/?$/, view: views.space },
      { name: "devices", pattern: /^#\/devices\/?$/, view: views.devices },
      { name: "settings", pattern: /^#\/settings\/?$/, view: views.settings },
    ],
    setActiveNav,
  );

  store.subscribe((change) => {
    renderHeader(change);
    if (change.kind === "occupancy") return; // 사용 여부는 머리글만 쓴다. 화면을 다시 그리지 않는다
    screen.update(change);
  });

  api.connectLive({
    onOpen: async (ws) => {
      try {
        const { rooms, devices, alerts, occupancy } = await api.loadSnapshot();
        store.setSnapshot(rooms, devices, alerts, occupancy);
        store.setConnected(true);
      } catch (error) {
        console.error(error);
        ws.close();
      }
    },
    onMessage: handleMessage,
    onClose: () => store.setConnected(false),
  });

  notify.bindToggle(document.getElementById("sound"));
  setInterval(pollDevices, DEVICE_POLL_MS);
  setInterval(() => {
    refreshRelative();
    store.tick();
  }, TICK_MS);
  setInterval(store.checkOngoing, ONGOING_CHECK_MS);
})((window.RaFi = window.RaFi || {}));
