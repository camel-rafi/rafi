// 5 · 설정: 청소 시간대를 바꾼다
//
// 바꾼 값은 서버 DB에 저장되고(서버를 다시 켜도 유지), 열려 있는 모든 대시보드에 cleaning.updated로 알린다.
// 저장된 값이 없으면 설정 파일(config/rafi.yaml) 값을 쓴다. "설정 파일 값으로 되돌리기"는 저장된 값을 지운다.
// 이미 만들어진 경보의 "청소 시간대" 표시는 바뀌지 않는다 (서버가 경보를 만들거나 갱신할 때 정한다).

(function (RaFi) {
  "use strict";

  const { element, dateTime } = RaFi.dom;
  const { api, store } = RaFi;

  function mount(root) {
    let saved = null; // 서버의 지금 값 { windows, source, updated_at }
    let rows = []; // 편집 중인 값 [{ start: "10:00", end: "10:30" }]
    let busy = false;
    let changedElsewhere = false;

    const panel = element("section", "panel settings");
    panel.setAttribute("aria-labelledby", "cleaning-title");
    const title = element("h2", "", "청소 시간대");
    title.id = "cleaning-title";
    const intro = element(
      "p",
      "muted small-text",
      "이 시간대에 시작한 경보에는 '청소 시간대' 표시가 붙고, 개요에서 접혀 보입니다. 등급은 바뀌지 않습니다. 저장한 뒤 새로 생기거나 갱신되는 경보부터 적용되며, 이미 있는 경보의 표시는 그대로입니다.",
    );
    const source = element("p", "settings-source");
    const list = element("ol", "cleaning-rows");
    const empty = element("p", "muted cleaning-empty", "청소 시간대가 없습니다. 모든 경보를 평소처럼 보입니다.");
    const add = button("+ 시간대 추가", "cleaning-add");
    const hint = element("p", "muted small", "자정을 넘는 시간대는 둘로 나눠 넣습니다 (예: 23:00~23:59와 00:00~01:00). 끝 시각은 포함하지 않습니다. 최대 10개.");

    const actions = element("div", "settings-actions");
    const save = button("저장", "settings-save");
    const discard = button("바꾼 내용 취소");
    const reset = button("설정 파일 값으로 되돌리기");
    actions.append(save, discard, reset);
    const status = element("p", "settings-status");
    status.setAttribute("role", "status");
    const error = element("p", "error settings-error");
    error.setAttribute("role", "alert");
    error.hidden = true;

    const offline = element("p", "muted settings-offline", "서버와 끊겨 있어 저장할 수 없습니다. 다시 연결되면 저장할 수 있습니다.");
    panel.append(title, intro, source, list, empty, add, hint, actions, offline, status, error);
    root.append(panel);

    // ----- 동작 -----
    add.addEventListener("click", () => {
      const last = rows.at(-1);
      rows.push(last ? { start: last.end, end: addMinutes(last.end, 30) } : { start: "10:00", end: "10:30" });
      clearMessages();
      draw();
      list.querySelector("li:last-child input").focus();
    });
    discard.addEventListener("click", () => {
      fromSaved();
      clearMessages();
      draw();
    });
    save.addEventListener("click", async () => {
      const problem = check(rows);
      if (problem) {
        showError(problem);
        return;
      }
      await submit(() => api.putCleaning(rows.map(({ start, end }) => ({ start, end }))), "저장했습니다.");
    });
    reset.addEventListener("click", async () => {
      await submit(() => api.resetCleaning(), "설정 파일 값으로 되돌렸습니다.");
    });

    async function submit(request, done) {
      busy = true;
      clearMessages();
      draw();
      try {
        const schedule = await request();
        saved = schedule;
        fromSaved();
        store.putCleaning(schedule); // 이 화면과 머리글을 바로 바꾼다 (다른 화면엔 서버가 알린다)
        status.textContent = done;
      } catch (e) {
        showError(e.reason ? `저장하지 못했습니다: ${e.reason}` : "저장하지 못했습니다. 서버 연결을 확인하세요.");
      } finally {
        busy = false;
        draw();
      }
    }

    async function load() {
      try {
        const first = saved === null;
        saved = await api.getCleaning();
        if (first || !dirty()) fromSaved(); // 편집 중이던 값은 덮어쓰지 않는다
        draw();
      } catch {
        source.textContent = "서버에서 청소 시간대를 읽지 못했습니다.";
      }
    }

    function fromSaved() {
      rows = saved ? saved.windows.map((w) => ({ start: w.start.slice(0, 5), end: w.end.slice(0, 5) })) : [];
      changedElsewhere = false;
    }

    function dirty() {
      if (!saved) return false;
      const current = saved.windows.map((w) => `${w.start.slice(0, 5)}-${w.end.slice(0, 5)}`).join(",");
      return rows.map((r) => `${r.start}-${r.end}`).join(",") !== current;
    }

    function clearMessages() {
      status.textContent = "";
      error.textContent = "";
      error.hidden = true;
    }

    function showError(text) {
      status.textContent = "";
      error.textContent = text;
      error.hidden = false;
    }

    // ----- 그리기 -----
    function draw() {
      const online = store.state.connected;
      if (saved) {
        source.textContent =
          saved.source === "admin"
            ? `지금 적용 중: 관리자가 바꾼 값 · ${dateTime(saved.updated_at)} 저장`
            : "지금 적용 중: 설정 파일(config/rafi.yaml) 값";
      }
      if (changedElsewhere) source.textContent += " · 다른 화면에서 값이 바뀌었습니다. '바꾼 내용 취소'를 누르면 새 값을 불러옵니다.";

      const problems = rowProblems(rows);
      list.replaceChildren(...rows.map((row, i) => rowItem(row, i, problems[i])));
      empty.hidden = rows.length > 0;
      add.disabled = busy || rows.length >= 10;

      const changed = dirty();
      save.disabled = busy || !online || !changed;
      save.textContent = busy ? "저장 중…" : "저장";
      discard.disabled = busy || !changed;
      reset.disabled = busy || !online || !saved || saved.source !== "admin";
      offline.hidden = online;
    }

    function rowItem(row, i, problem) {
      const item = element("li", "cleaning-row");
      const startField = timeField("시작", row.start, (value) => (row.start = value));
      const endField = timeField("끝", row.end, (value) => (row.end = value));
      const remove = button("삭제", "cleaning-remove");
      remove.setAttribute("aria-label", `${row.start}~${row.end} 시간대 삭제`);
      remove.disabled = busy;
      remove.addEventListener("click", () => {
        rows.splice(i, 1);
        clearMessages();
        draw();
        const next = list.querySelectorAll(".cleaning-remove")[Math.min(i, rows.length - 1)];
        (next || add).focus();
      });
      item.append(element("span", "cleaning-index", `${i + 1}`), startField.label, element("span", "cleaning-dash", "~"), endField.label, remove);
      if (problem) {
        for (const input of [startField.input, endField.input]) input.setAttribute("aria-invalid", "true");
        const note = element("span", "cleaning-problem", problem);
        note.id = `cleaning-problem-${i}`;
        startField.input.setAttribute("aria-describedby", note.id);
        endField.input.setAttribute("aria-describedby", note.id);
        item.append(note);
      }
      return item;
    }

    function timeField(name, value, onChange) {
      const label = element("label", "cleaning-time");
      const input = element("input");
      input.type = "time";
      input.step = "60";
      input.value = value;
      input.required = true;
      input.disabled = busy;
      // 입력 중에는 다시 그리지 않는다 (초점이 사라진다). 다 입력하고 나가면 검사 결과를 다시 그린다
      input.addEventListener("input", () => {
        onChange(input.value);
        clearMessages();
        save.disabled = busy || !store.state.connected || !dirty();
        discard.disabled = busy || !dirty();
      });
      input.addEventListener("change", () => {
        const position = [...list.querySelectorAll("input")].indexOf(input);
        draw();
        const again = list.querySelectorAll("input")[position];
        if (again && document.activeElement === document.body) again.focus();
      });
      label.append(element("span", "field-name", name), input);
      return { label, input };
    }

    function update(change) {
      if (change.kind === "cleaning") {
        // 다른 화면이나 다른 관리자가 바꾼 값. 편집 중이면 덮어쓰지 않고 알리기만 한다
        const editing = dirty(); // 새 값을 받기 전 기준으로 편집 중인지 본다
        if (store.state.cleaning) saved = store.state.cleaning;
        if (editing && !busy) changedElsewhere = true;
        else fromSaved();
        draw();
      } else if (change.kind === "connection") {
        if (store.state.connected) load(); // 끊긴 동안 바뀌었을 수 있다
        else draw();
      } else if (change.kind === "all") {
        load();
      }
    }

    draw();
    load();
    mountThemeToggle(root);
    mountDevicesToggle(root);
    const demo = mountDemo(root);
    const experiment = RaFi.views.experiment.mountPanel(root);
    return {
      update(change) {
        update(change);
        demo.update(change);
        experiment.update(change);
      },
    };
  }

  // ---------- 다크 모드: 이 브라우저에만 저장한다 ----------
  function mountThemeToggle(root) {
    const panel = element("section", "panel settings");
    panel.setAttribute("aria-labelledby", "theme-title");
    const title = element("h2", "", "다크 모드");
    title.id = "theme-title";
    const intro = element("p", "muted small-text", "어두운 화면으로 바꿉니다. 정하지 않으면 컴퓨터의 화면 설정을 따릅니다. 이 브라우저에만 저장됩니다.");
    const toggle = button("", "demo-toggle");
    const reset = button("컴퓨터 설정 따르기", "theme-reset");
    const actions = element("div", "theme-actions");
    actions.append(toggle, reset);
    panel.append(title, intro, actions);
    root.append(panel);

    function draw() {
      const dark = RaFi.theme.effective() === "dark";
      toggle.setAttribute("aria-pressed", String(dark));
      toggle.textContent = dark ? "다크 모드 켜짐 (누르면 끔)" : "다크 모드 꺼짐 (누르면 켬)";
      reset.hidden = !RaFi.theme.isOverridden();
    }
    toggle.addEventListener("click", () => {
      RaFi.theme.set(RaFi.theme.effective() === "dark" ? "light" : "dark");
    });
    reset.addEventListener("click", () => RaFi.theme.set(null));
    RaFi.theme.onChange(draw); // 컴퓨터 설정이 바뀌어도 맞춘다
    draw();
  }

  // ---------- 장비 화면 보기: 이 브라우저에만 저장한다 ----------
  function mountDevicesToggle(root) {
    const panel = element("section", "panel settings");
    panel.setAttribute("aria-labelledby", "devices-title");
    const title = element("h2", "", "장비 화면");
    title.id = "devices-title";
    const intro = element("p", "muted small-text", "장비 ID와 수신 기록을 보는 점검용 화면입니다. 보이게 하면 메뉴에 '장비'가 나타납니다. 이 브라우저에만 저장됩니다.");
    const toggle = button("", "demo-toggle");
    panel.append(title, intro, toggle);
    root.append(panel);

    function draw() {
      const on = store.state.showDevices;
      toggle.setAttribute("aria-pressed", String(on));
      toggle.textContent = on ? "장비 화면 보이는 중 (누르면 숨김)" : "장비 화면 숨김 (누르면 보임)";
    }
    toggle.addEventListener("click", () => {
      store.setShowDevices(!store.state.showDevices);
      draw();
    });
    draw();
  }

  // ---------- 시연 모드: 가짜 신호를 서버로 보낸다 ----------
  // 켜짐 상태는 서버 메모리에만 있어서 서버를 다시 켜면 꺼진다.
  // 가짜 신호도 실제 경보 흐름을 타므로 경보가 DB에 쌓인다.

  const DEMO_KINDS = [
    { kind: "radar", label: "수상한 행동", note: "확인 필요(L1) 경보" },
    { kind: "rf", label: "카메라 전파", note: "참고(L3) 경보, 약 20초" },
    { kind: "pose", label: "레이더 자세 시연", note: "시연용 L1 경보 + 12관절 자세, 약 28초" },
  ];
  const DEMO_POLL_MS = 1000;

  function mountDemo(root) {
    let state = null; // 서버 값 { enabled, running }
    let busy = false;
    let timer = null;

    const panel = element("section", "panel settings demo");
    panel.setAttribute("aria-labelledby", "demo-title");
    const title = element("h2", "", "시연 모드");
    title.id = "demo-title";
    const intro = element("p", "muted small-text", "켜면 가짜 신호를 보내 경보가 뜨는 모습을 볼 수 있습니다. 가짜 경보도 기록에 남습니다. 서버를 다시 켜면 꺼집니다.");
    const toggle = button("", "demo-toggle");
    const kinds = element("div", "demo-kinds");
    const sendButtons = DEMO_KINDS.map(({ kind, label, note }) => {
      const node = button("", "demo-send");
      node.append(element("span", "demo-send-label", label), element("span", "demo-send-note", note));
      node.addEventListener("click", () => send(kind, label));
      return { kind, label, node };
    });
    kinds.append(...sendButtons.map((b) => b.node));
    const status = element("p", "settings-status");
    status.setAttribute("role", "status");
    const error = element("p", "error settings-error");
    error.setAttribute("role", "alert");
    panel.append(title, intro, toggle, kinds, status, error);
    root.append(panel);

    toggle.addEventListener("click", async () => {
      if (!state) return;
      await request(() => api.putDemo(!state.enabled), state.enabled ? "시연 모드를 껐습니다." : "시연 모드를 켰습니다.");
    });

    async function send(kind, label) {
      await request(() => api.runDemo(kind), `'${label}' 신호를 보내는 중입니다.`);
    }

    async function request(call, done) {
      busy = true;
      error.textContent = "";
      draw();
      try {
        state = await call();
        store.setDemo(state); // 머리글(장비 메뉴)을 바로 바꾼다. 다른 화면에는 서버가 알린다
        status.textContent = done;
      } catch (e) {
        status.textContent = "";
        error.textContent = e.reason ? `하지 못했습니다: ${e.reason}` : "하지 못했습니다. 서버 연결을 확인하세요.";
      } finally {
        busy = false;
        draw();
        watch();
      }
    }

    async function load() {
      try {
        state = await api.getDemo();
        if (state.enabled !== store.state.demo.enabled) store.setDemo(state); // 놓친 변경을 머리글에도 맞춘다
      } catch {
        state = null;
      }
      draw();
      watch();
    }

    // 보내는 동안에는 끝났는지 1초마다 확인한다 (서버가 따로 알리지 않는다)
    function watch() {
      clearTimeout(timer);
      if (!state || !state.running || !panel.isConnected) return;
      timer = setTimeout(async () => {
        const before = state.running;
        await load();
        if (state && !state.running) {
          const sent = sendButtons.find((b) => b.kind === before);
          status.textContent = sent ? `'${sent.label}' 신호를 다 보냈습니다.` : "";
        }
      }, DEMO_POLL_MS);
    }

    function draw() {
      const online = store.state.connected;
      const enabled = Boolean(state && state.enabled);
      toggle.textContent = enabled ? "시연 모드 끄기" : "시연 모드 켜기";
      toggle.setAttribute("aria-pressed", String(enabled));
      toggle.disabled = busy || !online || !state;
      kinds.hidden = !enabled;
      for (const { kind, node } of sendButtons) {
        const running = state && state.running === kind;
        node.disabled = busy || !online || Boolean(state && state.running);
        node.classList.toggle("running", Boolean(running));
        node.querySelector(".demo-send-note").textContent = running
          ? "보내는 중…"
          : DEMO_KINDS.find((k) => k.kind === kind).note;
      }
      if (!state && !error.textContent) error.textContent = online ? "서버에서 시연 모드 상태를 읽지 못했습니다." : "";
    }

    function update(change) {
      if (change.kind === "connection") {
        if (store.state.connected) load();
        else draw();
      } else if (change.kind === "all") {
        load();
      } else if (change.kind === "demo" && !busy) {
        // 다른 화면에서 켜거나 끔
        state = { ...(state || {}), ...store.state.demo };
        draw();
        watch();
      }
    }

    load();
    return { update };
  }

  // ---------- 검사 (서버도 같은 검사를 한다. 여기서는 저장 전에 미리 알린다) ----------

  // 행마다 문제 문구 (없으면 undefined)
  function rowProblems(rows) {
    const problems = [];
    rows.forEach((row, i) => {
      if (!row.start || !row.end) problems[i] = "시작과 끝 시각을 모두 넣으세요";
      else if (row.end <= row.start) problems[i] = "끝 시각이 시작 시각보다 늦어야 합니다";
    });
    const order = rows.map((row, i) => i).filter((i) => !problems[i]).sort((a, b) => (rows[a].start < rows[b].start ? -1 : 1));
    for (let k = 1; k < order.length; k += 1) {
      const before = rows[order[k - 1]];
      const after = rows[order[k]];
      if (after.start < before.end) problems[order[k]] = `${before.start}~${before.end}와 겹칩니다`;
    }
    return problems;
  }

  function check(rows) {
    const problems = rowProblems(rows);
    const first = problems.findIndex(Boolean);
    return first >= 0 ? `${first + 1}번 시간대: ${problems[first]}` : null;
  }

  function addMinutes(hhmm, minutes) {
    const [h, m] = hhmm.split(":").map(Number);
    const total = Math.min(h * 60 + m + minutes, 23 * 60 + 59);
    return `${String(Math.floor(total / 60)).padStart(2, "0")}:${String(total % 60).padStart(2, "0")}`;
  }

  function button(label, className = "") {
    const node = element("button", className, label);
    node.type = "button";
    return node;
  }

  RaFi.views = RaFi.views || {};
  RaFi.views.settings = { mount };
})((window.RaFi = window.RaFi || {}));
