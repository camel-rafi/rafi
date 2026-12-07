// 자세 다시 보기: 레이더 사건 앞뒤의 사람 자세를 재생한다 (경보 상세에서 쓴다)
//
// 자세는 "자세 클립"으로 받는다 (형식: docs/pose-clip.md). 영상과 레이더 점은 보여 주지 않는다.
// 어디서 받는가 (위에서부터 먼저 되는 것):
//   1. 서버 클립  GET /api/v1/alerts/{id}/pose  레이더로 추정한 자세 (운영)
//   2. 시연 클립  demo/pose/  시연 모드가 켜져 있을 때만 쓴다. "시연용 녹화"라고 표시한다
// 진행 중인 경보와 장비 화면에는 실시간 자세(createLive)도 붙는다. 서버의 pose.frame을 바로 그린다.
//   3. 둘 다 없으면 자세 프로그램 상태에 맞춰 "자세 신호 없음 / 자세 준비 중 / 자세 기록 없음"을 보여 준다
//      (서버에 자세 연동이 꺼져 있으면 자세 칸을 아예 띄우지 않는다)
// 시연 모드가 꺼져 있으면 시연 자료는 경보와 맞아도 보여 주지 않는다 (실제 자세로 오해하지 않도록).
//
// 시각 맞추기: 클립 안의 시각 t(ms) ↔ 실제 시각 = base + t
//   클립에 start가 있으면 base = start (운영)
//   없으면 base = 사건 시작 - event_offset_ms (시연: 사건 시작이 클립의 event_offset_ms에 오도록 맞춘다)

(function (RaFi) {
  "use strict";

  const { element } = RaFi.dom;
  const INDEX_URL = "demo/pose/index.json?v=hand-zone";
  const FORMAT = "rafi-pose-clip/1";

  // ---------- 클립 찾기 ----------

  const RETRY_MS = 10000; // 아직 끝나지 않은 클립을 다시 받는 간격
  const MAX_RETRIES = 12; // 약 2분
  const RECENT_MS = 180000; // 이 안에 갱신된 경보는 자세가 아직 쌓이는 중일 수 있다
  const STATUS_TTL_MS = 3000;

  // 시연 클립 (시연 모드일 때만 쓴다)
  let indexPromise = null;
  const demoClips = new Map(); // event_id → 클립 | null(없음)
  const demoLoading = new Map(); // event_id → Promise

  function loadIndex() {
    if (!indexPromise) {
      indexPromise = fetch(INDEX_URL)
        .then((response) => (response.ok ? response.json() : { clips: [] }))
        .then((index) => index.clips || [])
        .catch(() => []); // 시연 자료가 없으면 시연 클립도 없다
    }
    return indexPromise;
  }

  // 이미 읽었으면 클립(없으면 null), 아직이면 undefined를 돌려주고 읽기를 시작한다. 다 읽으면 onReady를 부른다
  function demoClip(eventId, onReady) {
    if (demoClips.has(eventId)) return demoClips.get(eventId);
    if (!demoLoading.has(eventId)) {
      const job = loadIndex()
        .then((entries) => {
          const entry = entries.find((e) => e.event_id === eventId || (e.event_id_prefix && eventId.startsWith(e.event_id_prefix)));
          if (!entry) return null;
          return fetch(`demo/pose/${entry.file}?v=hand-zone`).then((response) => (response.ok ? response.json() : null));
        })
        .then((clip) => (clip && clip.format === FORMAT ? clip : null))
        .catch(() => null)
        .then((clip) => {
          demoClips.set(eventId, clip);
          demoLoading.delete(eventId);
        });
      demoLoading.set(eventId, job);
    }
    demoLoading.get(eventId).then(onReady);
    return undefined;
  }

  // 서버 클립: 경보마다 { clip | null, reason, version }. 사건이 끝나고 뒤쪽 30초가 쌓일 때까지는 clip.complete가 false라서
  // 몇 번 다시 받는다. version은 클립 내용이 바뀔 때만 올라간다 (재생기를 새로 만들지 판단하는 데 쓴다)
  const serverClips = new Map();
  const serverLoading = new Map();

  function loadServerClip(alert, onReady, tries) {
    const id = alert.alert_id;
    const recent = Date.now() - new Date(alert.updated_at).getTime() < RECENT_MS;
    return fetch(`/api/v1/alerts/${id}/pose`)
      .then(async (response) => {
        if (response.ok) {
          const clip = await response.json();
          return { clip: clip.format === FORMAT ? clip : null, reason: "" };
        }
        let reason = "";
        try {
          reason = (await response.json()).detail || "";
        } catch {
          // 본문이 JSON이 아니면 이유 없이 넘어간다
        }
        return { clip: null, reason };
      })
      .catch(() => ({ clip: null, reason: "" }))
      .then((result) => {
        const before = serverClips.get(id);
        const same = before && Boolean(before.clip) === Boolean(result.clip)
          && before.clip?.frames.length === result.clip?.frames.length && before.clip?.complete === result.clip?.complete;
        const entry = { ...result, version: same ? before.version : (before ? before.version + 1 : 1) };
        serverClips.set(id, entry);
        const unfinished = entry.clip ? entry.clip.complete === false : recent && !entry.reason.includes("꺼져");
        if (unfinished && tries < MAX_RETRIES) setTimeout(() => loadServerClip(alert, onReady, tries + 1), RETRY_MS);
        if (!same && tries > 0) onReady();
        return entry;
      });
  }

  function serverEntry(alert, onReady) {
    const id = alert.alert_id;
    if (serverClips.has(id)) return serverClips.get(id);
    if (!serverLoading.has(id)) {
      serverLoading.set(id, loadServerClip(alert, onReady, 0).then(() => serverLoading.delete(id)));
    }
    serverLoading.get(id).then(onReady);
    return undefined;
  }

  // 자세 프로그램 상태 (3초 동안은 같은 값을 쓴다)
  let status = null; // { value, at }
  let statusLoading = null;

  function statusEntry(onReady) {
    if (status && Date.now() - status.at < STATUS_TTL_MS) return status.value;
    if (!statusLoading) {
      statusLoading = RaFi.api.getPoseStatus()
        .catch(() => ({ enabled: false }))
        .then((value) => {
          status = { value, at: Date.now() };
          statusLoading = null;
        });
    }
    if (status) return status.value; // 새로 읽는 동안은 이전 값을 쓴다
    statusLoading.then(onReady);
    return undefined;
  }

  // 클립이 없을 때 보여 줄 문구. "준비 중"은 처음 관측을 모으는 중일 때만이다
  // (사람이 없어서 자세가 안 나오는 것은 정상이라 준비 중이 아니다)
  function noticeText(value) {
    if (!value.connected || !value.fresh) {
      return { title: "자세 신호 없음", text: "자세 프로그램이 연결되어 있지 않거나 레이더 점이 들어오지 않습니다. 이 경보의 자세는 기록되지 않았을 수 있습니다." };
    }
    if (value.state === "warming_up" || value.state === "reacquiring") {
      return { title: "자세 준비 중", text: "자세 프로그램이 사람을 찾는 중입니다. 잠시 뒤 다시 열어 주세요." };
    }
    return { title: "자세 기록 없음", text: "이 경보 구간에는 저장된 자세가 없습니다." };
  }

  // 경보 하나에 보여 줄 것을 정한다.
  //   { kind: "clip", clip, key, version, demo? } | { kind: "notice", title, text } | null(아무것도 안 띄움) | undefined(읽는 중)
  function request(alert, onReady) {
    if (!alert.evidence.some((e) => e.source === "radar")) return null; // RF만 반응한 경보는 자세가 없다
    const server = serverEntry(alert, onReady);
    if (server === undefined) return undefined;
    if (server.clip) return { kind: "clip", clip: server.clip, key: `server-${alert.alert_id}`, version: server.version };

    if (RaFi.store.state.demo.enabled) {
      const group = RaFi.dom.groupEvidence(alert.evidence).find((g) => g.source === "radar" && g.eventId);
      const clip = group ? demoClip(group.eventId, onReady) : null;
      if (clip === undefined) return undefined;
      if (clip) return { kind: "clip", clip, key: `demo-${group.eventId}`, version: 0, demo: true };
    }

    const value = statusEntry(onReady);
    if (value === undefined) return undefined;
    if (!value.enabled) return null; // 자세 연동을 안 쓰는 설치에서는 자세 칸을 띄우지 않는다
    return { kind: "notice", ...noticeText(value) };
  }

  function createNotice({ title, text }) {
    const node = element("section", "panel pose pose-notice");
    const head = element("div", "panel-head");
    head.append(element("h2", "", "자세 다시 보기"));
    node.append(head, element("p", "", title), element("p", "muted small", text));
    node.querySelector("p").className = "pose-notice-title";
    return node;
  }

  // ---------- 재생기 ----------

  function createPlayer(clip, options = {}) {
    // 원본은 보존한다. 80ms 이내 이웃만 사용해 양자화 떨림을 완화한다.
    // 누락 장면이나 긴 공백을 가로질러 자세를 만들어내지 않는다.
    const frames = clip.frames.map((frame, i, source) => {
      if (!frame[1] || clip.presmoothed) return frame;
      const neighbours = [source[i - 1], frame, source[i + 1]];
      const xyz = frame[1].map((value, j) => {
        let sum = value * 2, weight = 2;
        for (const other of [neighbours[0], neighbours[2]]) {
          if (!other?.[1] || Math.abs(other[0] - frame[0]) > 80) continue;
          sum += other[1][j];
          weight += 1;
        }
        return sum / weight;
      });
      return [frame[0], xyz, frame[2]];
    });
    let event = null, index = 0, clipTime = frames[0][0];
    let playing = false, animation = null, lastWall = null;
    let timelineHead = null, timelineAxis = null;
    const node = element("section", "panel pose");
    const head = element("div", "panel-head");
    head.append(element("h2", "", "자세 다시 보기"));
    if (options.demo) head.append(element("span", "tag", "시연용 녹화"));
    const play = element("button", "pose-play", "▶ 재생");
    play.type = "button";
    play.setAttribute("aria-label", "재생");
    head.append(play);
    const cols = poseColumns();
    node.append(head, cols.node);
    // 어떤 자세인지 밝힌다: 시연 녹화, 또는 레이더 추정(한계 포함). 뒤쪽을 아직 모으는 중이면 그것도 알린다
    const notes = [];
    if (options.demo) notes.push("시연용 녹화입니다. 실제 경보의 자세가 아닙니다.");
    else if (clip.source === "radar_estimate") notes.push("레이더로 추정한 자세입니다. 팔 위치는 오차가 크고(손목 약 21cm), 칸 안의 실제 위치는 아닙니다.");
    if (clip.complete === false) notes.push("사건 앞뒤 구간을 아직 모으는 중입니다. 잠시 뒤 자동으로 갱신됩니다.");
    for (const text of notes) node.append(element("p", "muted small pose-note", text));
    play.addEventListener("click", () => {
      if (!playing && index >= frames.length - 1) show(0);
      setPlaying(!playing);
    });
    function setPlaying(on) {
      if (animation !== null) cancelAnimationFrame(animation);
      animation = null;
      playing = on;
      lastWall = null;
      play.textContent = on ? "❚❚ 일시정지" : "▶ 재생";
      play.setAttribute("aria-label", on ? "일시정지" : "재생");
      if (on) animation = requestAnimationFrame(loop);
    }
    function loop(wall) {
      if (!playing) return;
      if (lastWall !== null) {
        const t = clipTime + wall - lastWall;
        if (t >= frames.at(-1)[0]) {
          show(frames.length - 1);
          setPlaying(false);
          return;
        }
        show(frameAt(t), t);
      }
      lastWall = wall;
      animation = requestAnimationFrame(loop);
    }
    function frameAt(t) {
      let lo = 0, hi = frames.length - 1;
      while (lo < hi) {
        const mid = (lo + hi + 1) >> 1;
        if (frames[mid][0] <= t) lo = mid;
        else hi = mid - 1;
      }
      return lo;
    }
    function show(i, t = frames[i][0]) {
      index = i;
      clipTime = t;
      const current = frames[i], next = frames[i + 1];
      let frame = current;
      if (current[1] && next?.[1] && next[0] > current[0] && next[0] - current[0] <= 150) {
        const alpha = Math.max(0, Math.min(1, (t - current[0]) / (next[0] - current[0])));
        const confidence = current[2] && next[2]
          ? [...current[2]].map((v, j) => v === "1" && next[2][j] === "1" ? "1" : "0").join("") : current[2];
        frame = [t, current[1].map((v, j) => v + (next[1][j] - v) * alpha), confidence];
      }
      cols.setPose(clip, frame);
      describe();
    }
    function describe() {
      if (!event || !timelineHead || !timelineAxis) return;
      const absolute = event.base + clipTime;
      const { t0, t1 } = timelineAxis;
      timelineHead.hidden = absolute < t0 || absolute > t1;
      timelineHead.style.left = `${((absolute - t0) / (t1 - t0)) * 100}%`;
    }
    function setEvent(group, room, roi, grade) {
      const start = new Date(group.start).getTime();
      const base = clip.start ? new Date(clip.start).getTime() : start - clip.event_offset_ms;
      const first = !event;
      event = { base, start: start - base };
      cols.setRoom(room, roi, grade);
      show(first ? frameAt(event.start) : index, first ? undefined : clipTime);
    }
    return {
      node, setEvent,
      bindTimeline(track, t0, t1) {
        timelineHead = element("span", "timeline-head");
        timelineAxis = { t0, t1 };
        track.append(timelineHead);
        describe();
      },
      stop: () => setPlaying(false),
    };
  }
  // ---------- 칸 보기 · 자세 보기 ----------
  // 한 그림에 겹쳐 그리면 사람이 경보 구역을 가린다. 왼쪽은 칸과 경보 구역만, 오른쪽은 사람만 그린다
  // combined=true: 칸 공간과 사람을 한 화면에 그린다 (장비 화면의 실시간 자세). 사람은 칸 안 참조 위치에 둔다
  function poseColumns(combined = false) {
    const node = element("div", combined ? "pose-cols single" : "pose-cols");
    const column = (title, note) => {
      const col = element("div", "pose-col");
      const stage = element("div", "stage pose-stage");
      const viewer = RaFi.room3d.create(stage);
      col.append(element("h3", "pose-col-title", title), stage, element("p", "muted small pose-col-note", note));
      node.append(col);
      return viewer;
    };
    if (combined) {
      const view = column("칸 안의 자세", "사람은 칸 가운데 참조 위치에 그립니다. 칸 안의 실제 위치는 아닙니다.");
      return {
        node,
        setPose: (clip, frame) => view.setPose(clip, frame),
        setRoom(room, roi, grade) {
          if (!room) return;
          view.setScene({ room, grades: new Map(roi ? [[roi, grade]] : []), poseStyle: "joints", selected: null,
            layers: { fixtures: true, zones: false, sensor: true } });
        },
      };
    }
    const roomView = column("칸 보기", "경보가 난 구역을 표시합니다. 사람 자세는 오른쪽에 있습니다.");
    const bodyView = column("자세 보기", "관절 위치만 그립니다. 칸 안의 실제 위치는 아닙니다.");
    return {
      node,
      setPose: (clip, frame) => bodyView.setPose(clip, frame),
      setRoom(room, roi, grade) {
        if (!room) return;
        roomView.setScene({ room, grades: new Map(roi ? [[roi, grade]] : []), selected: null,
          layers: { fixtures: true, zones: false, sensor: true } });
        // 오른쪽은 칸 공간을 빼고 관절·뼈만 그린다 (몸통 면 그리기는 room3d.js에 그대로 두고 쓰지 않는다)
        bodyView.setScene({ room, grades: new Map(), poseStyle: "joints", selected: null,
          layers: { room: false, fixtures: false, zones: false, sensor: false } });
      },
    };
  }

  // ---------- 실시간 자세 ----------
  // 서버가 초당 최대 10번 보내는 pose.frame을 그린다 (store.subscribePose). 칸 안의 실제 위치는 없어서
  // 클립 재생과 같은 참조 위치에 둔다. 프레임이 2초 넘게 안 오면 몸을 지우고 "신호 없음"을 보인다.
  const LIVE_STALE_MS = 2000;
  const LIVE_CLIP = {
    format: FORMAT, source: "radar_estimate", frame: "pelvis", units: "cm", presmoothed: true, display_head: "torso-derived",
    joints: ["left_shoulder", "right_shoulder", "left_elbow", "right_elbow", "left_wrist", "right_wrist",
      "left_hip", "right_hip", "left_knee", "right_knee", "left_ankle", "right_ankle"],
    bones: [[0, 1], [0, 2], [2, 4], [1, 3], [3, 5], [0, 6], [1, 7], [6, 7], [6, 8], [8, 10], [7, 9], [9, 11]],
    hands: [4, 5], feet: [10, 11],
  };
  const LIVE_STATE = { tracking_gap: "추적할 사람 없음", warming_up: "준비 중", reacquiring: "다시 찾는 중" };

  // 12관절 골반 기준 cm. 몸을 돌리거나 숙여도 바뀌지 않는 길이와 좌우 축만 검사한다.
  const LIVE_LIMB_LIMITS = [
    [0, 2, 6, 55], [1, 3, 6, 55], [2, 4, 5, 65], [3, 5, 5, 65],
    [6, 8, 12, 75], [7, 9, 12, 75], [8, 10, 12, 75], [9, 11, 12, 75],
  ];
  function plausibleLiveBody(xyz) {
    if (!Array.isArray(xyz) || xyz.length !== 36 || !xyz.every(Number.isFinite)) return false;
    const axis = (left, right) => [0, 1, 2].map(k => xyz[3 * right + k] - xyz[3 * left + k]);
    const shoulders = axis(0, 1), hips = axis(6, 7);
    const shoulderWidth = Math.hypot(...shoulders), hipWidth = Math.hypot(...hips);
    if (shoulderWidth < 9 || shoulderWidth > 75 || hipWidth < 4 || hipWidth > 45) return false;
    const lateralDot = shoulders.reduce((dot, n, k) => dot + n * hips[k], 0);
    if (lateralDot < -0.5 * shoulderWidth * hipWidth) return false;
    const torso = Math.hypot(...[0, 1, 2].map(k =>
      (xyz[k] + xyz[3 + k] - xyz[18 + k] - xyz[21 + k]) / 2));
    if (torso < 16 || torso > 85) return false;
    return LIVE_LIMB_LIMITS.every(([a, b, min, max]) => {
      const length = Math.hypot(...axis(a, b));
      return length >= min && length <= max;
    });
  }

  function maxJointStep(a, b) {
    let step = 0;
    for (let k = 0; k < 36; k += 3) {
      step = Math.max(step, Math.hypot(a[k] - b[k], a[k + 1] - b[k + 1], a[k + 2] - b[k + 2]));
    }
    return step;
  }

  function createLive(title = "실시간 자세", extraNote = "", options = {}) {
    const node = element("section", "panel pose pose-live");
    const head = element("div", "panel-head");
    const chip = element("span", "chip bad");
    head.append(element("h2", "", title), chip);
    const cols = poseColumns(Boolean(options.combined));
    node.append(head, cols.node, element("p", "muted small pose-note",
      "레이더로 추정한 실시간 자세입니다. 팔 위치는 오차가 크고(손목 약 21cm), 칸 안의 실제 위치는 아닙니다. 경보 판단은 이 자세와 별개로 규칙이 합니다."));
    if (extraNote) node.append(element("p", "muted small pose-note", extraNote));
    let lastAt = 0, cleared = true, label = "";
    let accepted = null, candidate = null, painted = null, animation = null;
    let sceneRoom, sceneRoi, sceneGrade, expiry = null;
    const holdMs = 140; // 한두 장의 이상치만 마지막 정상 자세로 넘긴다.

    function setChip(ok, text) {
      if (label === `${ok}|${text}`) return;
      label = `${ok}|${text}`;
      chip.className = `chip ${ok ? "ok" : "bad"}`;
      chip.replaceChildren(element("span", "dot"), text);
    }
    function paint() {
      animation = null;
      const visible = accepted && Date.now() - accepted.at <= holdMs ? accepted : null;
      if (visible !== painted || (!visible && !cleared)) {
        cols.setPose(LIVE_CLIP, [0, visible?.xyz || null, visible?.valid || null]);
        painted = visible;
        cleared = !visible;
      }
    }
    function schedulePaint() {
      if (animation === null) animation = requestAnimationFrame(paint);
    }
    function show({ frame, at }) {
      lastAt = at;
      clearTimeout(expiry);
      const xyz = frame.joints_cm;
      if (!xyz || frame.held || frame.ready === false) {
        candidate = accepted = null;
        setChip(true, LIVE_STATE[frame.state] || "자세 없음");
      } else {
        const parsed = Date.parse(frame.at);
        const stamp = Number.isFinite(parsed) ? parsed : at;
        const entry = { xyz, valid: frame.valid, stamp, at };
        const dt = accepted ? stamp - accepted.stamp : Infinity;
        // 신호가 이어지는데 한 관절이 한 번에 크게 건너뛰면 다음 관측으로 확인한다.
        const plausible = plausibleLiveBody(xyz);
        const jump = plausible && dt >= 0 && dt <= 220 &&
          maxJointStep(accepted.xyz, xyz) > Math.max(18, 0.32 * dt);
        const confirmed = jump && candidate && stamp > candidate.stamp && stamp - candidate.stamp <= 160 &&
          maxJointStep(candidate.xyz, xyz) <= Math.max(16, 0.32 * (stamp - candidate.stamp));
        if (plausible && (!jump || confirmed)) {
          accepted = entry;
          candidate = null;
          setChip(true, "자세 수신 중");
        } else {
          candidate = plausible ? entry : null;
          if (accepted) {
            const remaining = holdMs - (Date.now() - accepted.at);
            if (remaining <= 0) accepted = null;
            else expiry = setTimeout(() => { accepted = null; schedulePaint(); }, remaining);
          }
          setChip(false, "자세 재확인 중");
        }
      }
      schedulePaint();
    }
    function check() {
      if (!node.isConnected || Date.now() - lastAt <= LIVE_STALE_MS) return;
      accepted = candidate = null;
      schedulePaint();
      setChip(false, lastAt ? "신호 없음" : "신호 기다리는 중");
    }

    setChip(false, "신호 기다리는 중");
    const unsubscribe = RaFi.store.subscribePose((entry) => {
      if (node.isConnected) show(entry); // 화면에서 떨어져 있으면 그리지 않는다
    });
    const timer = setInterval(check, 1000);
    const last = RaFi.store.state.pose;
    if (last && Date.now() - last.at <= LIVE_STALE_MS) show(last);
    return {
      node,
      setRoom(room, roi, grade) {
        if (room === sceneRoom && roi === sceneRoi && grade === sceneGrade) return;
        sceneRoom = room;
        sceneRoi = roi;
        sceneGrade = grade;
        cols.setRoom(room, roi, grade);
      },
      stop() {
        unsubscribe();
        clearInterval(timer);
        clearTimeout(expiry);
        if (animation !== null) cancelAnimationFrame(animation);
      },
    };
  }

  // 진행 중인 레이더 경보에서 실시간 자세를 보여 줄지. 자세 연동이 꺼져 있으면 false (읽는 중이면 다 읽은 뒤 onReady)
  function wantsLive(alert, onReady) {
    if (!RaFi.store.isOngoing(alert.alert_id) || !alert.evidence.some((e) => e.source === "radar")) return false;
    const value = statusEntry(onReady);
    return Boolean(value && value.enabled);
  }

  RaFi.pose = { request, createPlayer, createNotice, createLive, wantsLive };
})((window.RaFi = window.RaFi || {}));
