// 실험 기록: 머리글 아래 기록 줄과 설정 화면의 '실험 기록' 칸
//
// 기록을 켜면 서버가 그동안 들어온 신호(레이더·RF·자세·경보)를 data/experiments/<시작 시각>/에 모은다.
// 기록 상태는 서버 메모리에 있고 experiment.updated로 열린 대시보드 모두에 알린다.
// 기록 줄은 어느 화면에서든 바로 시각 메모를 남기려고 머리글 아래에 둔다.
//
// 재생 줄: 재생 서버(python -m rafi.replay)에서만 보인다. 몇 초째인지, 세션 메모, 그 시각까지 재생된 메모.
// 재생 화면을 실제 화면으로 착각하지 않게 하려는 줄이기도 하다.

(function (RaFi) {
  "use strict";

  const { element, clock, dateTime } = RaFi.dom;
  const { api, store } = RaFi;

  const BAR_NOTES = 3; // 기록 줄에 보이는 최근 메모 수
  const LIVE_POLL_MS = 2000; // 설정 화면이 열려 있는 동안 기록 중 개수를 다시 읽는 간격

  function button(label, className = "") {
    const node = element("button", className, label);
    node.type = "button";
    return node;
  }

  function duration(fromIso, toIso) {
    return seconds((new Date(toIso) - new Date(fromIso)) / 1000);
  }

  function seconds(value) {
    const total = Math.max(0, Math.floor(value));
    const h = Math.floor(total / 3600);
    const m = Math.floor((total % 3600) / 60);
    const s = total % 60;
    const mmss = `${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
    return h ? `${h}:${mmss}` : mmss;
  }

  // points: "off"면 포인트클라우드를 받지 않는 서버라 개수를 보이지 않는다
  function countsText(counts = {}, points = "off") {
    const parts = [`메시지 ${counts.messages || 0}`, `자세 ${counts.pose || 0}`];
    if (points !== "off" || counts.points) parts.push(`포인트클라우드 ${counts.points || 0}`);
    parts.push(`경보 ${counts.alerts || 0}`);
    return parts.join(" · ");
  }

  function noteItem(note) {
    const item = element("li", "experiment-note");
    item.append(element("span", "experiment-note-time", clock(note.at)), element("span", "", note.text));
    return item;
  }

  function errorText(e) {
    return e.reason ? `하지 못했습니다: ${e.reason}` : "하지 못했습니다. 서버 연결을 확인하세요.";
  }

  // ---------- 기록 줄 (모든 화면 공통) ----------

  function mountBar(box) {
    const status = element("span", "experiment-live");
    status.append(element("span", "dot"));
    const elapsed = element("span", "experiment-elapsed");
    status.append("기록 중 ", elapsed);
    const pointsDown = element("span", "tag experiment-points-down", "포인트클라우드 연결 안 됨");

    const form = element("form", "experiment-form");
    const input = element("input", "experiment-input");
    input.type = "text";
    input.maxLength = 1000;
    input.placeholder = "메모";
    input.setAttribute("aria-label", "시각 메모");
    const add = button("남기기");
    add.type = "submit";
    const stop = button("기록 종료", "experiment-stop");
    form.append(input, add);

    const notes = element("ol", "experiment-notes");
    const error = element("p", "error experiment-error");
    error.setAttribute("role", "alert");
    box.append(status, pointsDown, form, stop, notes, error);

    let busy = false;
    let timer = null;

    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const text = input.value.trim();
      if (!text || busy) return;
      busy = true;
      draw();
      try {
        await api.addExperimentNote(text);
        input.value = "";
        error.textContent = "";
        store.setExperiment(await api.getExperiment()); // 다른 화면에는 서버가 알린다
      } catch (e) {
        error.textContent = errorText(e);
      } finally {
        busy = false;
        draw();
        input.focus();
      }
    });

    stop.addEventListener("click", async () => {
      busy = true;
      draw();
      try {
        await api.stopExperiment();
        error.textContent = "";
        store.setExperiment(await api.getExperiment());
      } catch (e) {
        error.textContent = errorText(e);
      } finally {
        busy = false;
        draw();
      }
    });

    function tick() {
      const { session } = store.state.experiment;
      if (session) elapsed.textContent = duration(session.started_at, new Date().toISOString());
    }

    function draw() {
      const { recording, session } = store.state.experiment;
      box.hidden = !recording;
      clearInterval(timer);
      if (!recording || !session) return;
      tick();
      timer = setInterval(tick, 1000);
      const online = store.state.connected;
      pointsDown.hidden = session.points !== "disconnected";
      input.disabled = !online;
      add.disabled = busy || !online;
      stop.disabled = busy || !online;
      notes.replaceChildren(...session.notes.slice(-BAR_NOTES).reverse().map(noteItem));
    }

    draw();
    return { draw };
  }

  // ---------- 재생 줄 (재생 서버에서만) ----------

  const REPLAY_STATUS = { waiting: "재생 대기", playing: "재생 중", done: "재생 끝", stopped: "재생 멈춤" };
  const REPLAY_NOTES = 5; // 재생 줄에 보이는 최근 메모 수

  function mountReplayBar(box) {
    const status = element("span", "replay-status");
    const position = element("span", "replay-position");
    const source = element("span", "replay-source");
    const memo = element("span", "replay-memo");
    const notes = element("ol", "experiment-notes replay-notes");
    box.append(status, position, source, memo, notes);
    let timer = null;

    function elapsed(replay) {
      if (replay.status === "done") return replay.duration_s;
      if (!replay.started_at) return 0;
      return Math.min(replay.duration_s, (Date.now() - new Date(replay.started_at)) / 1000);
    }

    function tick() {
      const replay = store.state.replay;
      if (replay) position.textContent = `${seconds(elapsed(replay))} / ${seconds(replay.duration_s)}`;
    }

    function draw() {
      const replay = store.state.replay;
      box.hidden = !replay;
      document.body.classList.toggle("replaying", Boolean(replay));
      clearInterval(timer);
      if (!replay) return;
      box.dataset.status = replay.status;
      status.textContent = REPLAY_STATUS[replay.status] || replay.status;
      source.textContent = `기록 ${dateTime(replay.recorded_at)}`;
      source.title = replay.recording_id;
      memo.textContent = replay.memo;
      memo.hidden = !replay.memo;
      notes.replaceChildren(
        ...replay.notes.slice(-REPLAY_NOTES).reverse().map((note) => {
          const item = element("li", "experiment-note");
          const time = element("span", "experiment-note-time", seconds(note.offset_s));
          time.title = `그때 ${clock(note.at)}`;
          item.append(time, element("span", "", note.text));
          return item;
        }),
      );
      tick();
      if (replay.status === "playing") timer = setInterval(tick, 1000);
    }

    draw();
    return { draw };
  }

  // ---------- 설정 화면의 '실험 기록' 칸 ----------

  function mountPanel(root) {
    let past = null; // 지난 기록 목록 (서버 값)
    let busy = false;
    let poll = null;
    let liveCounts = null; // 기록 중 세션을 2초마다 다시 읽은 값 (개수가 최신)

    const panel = element("section", "panel settings experiment");
    panel.setAttribute("aria-labelledby", "experiment-title");
    const title = element("h2", "", "실험 기록");
    title.id = "experiment-title";

    const now = element("div", "experiment-now");
    const memoLabel = element("label", "experiment-memo");
    const memo = element("textarea");
    memo.rows = 2;
    memo.maxLength = 5000;
    memoLabel.append(element("span", "field-name", "세션 메모"), memo);
    const info = element("p", "muted small-text experiment-info");
    const actions = element("div", "settings-actions");
    const start = button("기록 시작", "settings-save");
    const saveMemo = button("메모 저장");
    const stop = button("기록 종료");
    actions.append(start, saveMemo, stop);
    now.append(info, memoLabel, actions);

    const status = element("p", "settings-status");
    status.setAttribute("role", "status");
    const error = element("p", "error settings-error");
    error.setAttribute("role", "alert");

    const pastTitle = element("h3", "experiment-past-title", "지난 기록");
    const pastList = element("ol", "experiment-past");
    const pastEmpty = element("p", "muted", "없음");

    panel.append(title, now, status, error, pastTitle, pastList, pastEmpty);
    root.append(panel);

    start.addEventListener("click", () =>
      run(async () => {
        await api.startExperiment(memo.value);
        memo.dataset.saved = memo.value;
      }, "기록을 시작했습니다."),
    );
    stop.addEventListener("click", () => run(() => api.stopExperiment(), "기록을 끝냈습니다."));
    saveMemo.addEventListener("click", () =>
      run(async () => {
        const { session } = store.state.experiment;
        if (!session) return;
        await api.putExperimentMemo(session.id, memo.value);
        memo.dataset.saved = memo.value;
      }, "메모를 저장했습니다."),
    );
    memo.addEventListener("input", draw);

    async function run(call, done) {
      busy = true;
      status.textContent = "";
      error.textContent = "";
      draw();
      try {
        await call();
        status.textContent = done;
        store.setExperiment(await api.getExperiment());
        await loadPast();
      } catch (e) {
        error.textContent = errorText(e);
      } finally {
        busy = false;
        draw();
      }
    }

    async function loadPast() {
      try {
        past = await api.listExperiments();
      } catch {
        past = past || [];
      }
      drawPast();
    }

    // 기록 중이면 개수가 늘어나는 것을 보이려고 2초마다 다시 읽는다 (서버는 개수 변화를 알리지 않는다)
    function watch() {
      clearTimeout(poll);
      if (!store.state.experiment.recording || !panel.isConnected) return;
      poll = setTimeout(async () => {
        try {
          const latest = await api.getExperiment();
          if (latest.recording) liveCounts = latest.session; // 개수만 바뀐 것. 이 칸만 다시 그린다
          else store.setExperiment(latest); // 다른 곳에서 끝냄 (알림을 놓쳤을 때)
        } catch {
          // 끊기면 연결 변경으로 다시 읽는다
        }
        draw();
        watch();
      }, LIVE_POLL_MS);
    }

    function draw() {
      panel.hidden = Boolean(store.state.replay); // 재생 서버에서 기록하면 실제 기록과 헷갈린다
      const online = store.state.connected;
      const { recording, session } = store.state.experiment;
      start.hidden = recording;
      saveMemo.hidden = !recording;
      stop.hidden = !recording;
      info.hidden = !recording;
      if (recording && session) {
        const live = liveCounts && liveCounts.id === session.id ? liveCounts : session;
        info.textContent = `${clock(session.started_at)} 시작 · ${countsText(live.counts, session.points)} · 메모 ${session.notes.length}`;
        // 다른 화면에서 시작한 기록이면 그 메모를 보인다. 고치는 중이면 덮어쓰지 않는다
        if (memo.dataset.session !== session.id) {
          memo.value = session.memo;
          memo.dataset.saved = session.memo;
          memo.dataset.session = session.id;
        }
      } else if (memo.dataset.session) {
        memo.value = "";
        memo.dataset.saved = "";
        delete memo.dataset.session;
      }
      start.disabled = busy || !online;
      stop.disabled = busy || !online;
      saveMemo.disabled = busy || !online || memo.value === (memo.dataset.saved || "");
      memo.disabled = busy;
    }

    function drawPast() {
      const live = store.state.experiment.session;
      const done = (past || []).filter((s) => !live || s.id !== live.id);
      pastList.replaceChildren(...done.map(pastItem));
      pastEmpty.hidden = done.length > 0 || past === null;
    }

    function pastItem(session) {
      const item = element("li", "experiment-past-item");
      const head = element("div", "experiment-past-head");
      head.append(element("strong", "", dateTime(session.started_at)));
      head.append(
        session.ended_at
          ? element("span", "muted", duration(session.started_at, session.ended_at))
          : element("span", "tag", "끝나지 않음"),
      );
      head.append(element("span", "muted small-text", countsText(session.counts, session.points)));
      head.append(element("span", "muted small-text experiment-id", session.id));

      const label = element("label", "experiment-memo");
      const text = element("textarea");
      text.rows = 2;
      text.maxLength = 5000;
      text.value = session.memo;
      label.append(element("span", "sr-only", `${session.id} 세션 메모`), text);
      const save = button("메모 저장");
      save.disabled = true;
      const result = element("span", "small-text");
      text.addEventListener("input", () => {
        save.disabled = text.value === session.memo;
        result.textContent = "";
      });
      save.addEventListener("click", async () => {
        save.disabled = true;
        try {
          const saved = await api.putExperimentMemo(session.id, text.value);
          session.memo = saved.memo;
          result.className = "small-text done";
          result.textContent = "저장함";
        } catch (e) {
          save.disabled = false;
          result.className = "small-text error";
          result.textContent = errorText(e);
        }
      });
      const row = element("div", "experiment-memo-row");
      row.append(label, save, result);
      item.append(head, row);

      if (session.notes.length) {
        const details = element("details", "experiment-past-notes");
        details.append(element("summary", "", `메모 ${session.notes.length}개`));
        const list = element("ol", "experiment-notes");
        list.append(...session.notes.map(noteItem));
        details.append(list);
        item.append(details);
      }
      return item;
    }

    function update(change) {
      if (change.kind === "experiment" || change.kind === "replay") {
        draw();
        // 기록이 끝나면 지난 기록에 들어간다. 지난 기록의 메모를 고치는 중이면 목록을 다시 그리지 않는다
        if (!pastList.contains(document.activeElement)) loadPast();
        watch();
      } else if (change.kind === "connection") {
        draw();
        if (store.state.connected) loadPast();
      } else if (change.kind === "all") {
        draw();
        loadPast();
        watch();
      }
    }

    draw();
    loadPast();
    watch();
    return { update };
  }

  RaFi.views = RaFi.views || {};
  RaFi.views.experiment = { mountBar, mountPanel, mountReplayBar };
})((window.RaFi = window.RaFi || {}));
