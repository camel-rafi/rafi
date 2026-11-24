// 자세 다시 보기: 레이더 사건 앞뒤의 사람 자세를 재생한다 (경보 상세에서 쓴다)
//
// 자세는 "자세 클립" 파일로 받는다 (형식: docs/pose-clip.md). 영상과 레이더 점은 보여 주지 않는다.
// 지금은 시연 자료(demo/pose/)만 있다. 카메라 영상에서 추정한 참조 자세이고,
// 운영에서는 레이더로 추정한 자세가 같은 형식으로 들어온다 (source 값으로 문구가 바뀐다).
//
// 시각 맞추기: 클립 안의 시각 t(ms) ↔ 실제 시각 = base + t
//   클립에 start가 있으면 base = start (운영)
//   없으면 base = 사건 시작 - event_offset_ms (시연: 사건 시작이 클립의 event_offset_ms에 오도록 맞춘다)

(function (RaFi) {
  "use strict";

  const { element, svgElement, clock } = RaFi.dom;

  const INDEX_URL = "demo/pose/index.json";
  const FORMAT = "rafi-pose-clip/1";
  const TRAIL_MS = 1000; // 손 궤적을 남기는 시간
  const FLOOR = 88; // 발을 이 높이(cm, 아래가 +)에 맞춰 그린다
  const SOURCE_TEXT = {
    camera_reference: {
      tag: "시연 자료",
      note: "카메라 영상에서 추정한 참조 자세입니다(사람 모양만). 운영에서는 행동 감지 센서로 추정한 자세가 이 자리에 들어가며, 영상과 센서 측정점은 보여 주지 않습니다.",
    },
    radar_estimate: {
      tag: "추정",
      note: "행동 감지 센서로 추정한 자세입니다. 영상이 아니며 실제 동작과 다를 수 있습니다.",
    },
  };

  // ---------- 클립 찾기 ----------

  let indexPromise = null;
  const clips = new Map(); // event_id → 클립 | null(없음)
  const loading = new Map(); // event_id → Promise

  function loadIndex() {
    if (!indexPromise) {
      indexPromise = fetch(INDEX_URL)
        .then((response) => (response.ok ? response.json() : { clips: [] }))
        .then((index) => index.clips || [])
        .catch(() => []); // 시연 자료가 없으면 자세 칸을 띄우지 않는다
    }
    return indexPromise;
  }

  // 이미 읽었으면 클립(없으면 null), 아직이면 undefined를 돌려주고 읽기를 시작한다. 다 읽으면 onReady를 부른다
  function request(eventId, onReady) {
    if (clips.has(eventId)) return clips.get(eventId);
    if (!loading.has(eventId)) {
      const job = loadIndex()
        .then((entries) => {
          const entry = entries.find((e) => e.event_id === eventId || (e.event_id_prefix && eventId.startsWith(e.event_id_prefix)));
          if (!entry) return null;
          return fetch(`demo/pose/${entry.file}`).then((response) => (response.ok ? response.json() : null));
        })
        .then((clip) => (clip && clip.format === FORMAT ? clip : null))
        .catch(() => null)
        .then((clip) => {
          clips.set(eventId, clip);
          loading.delete(eventId);
        });
      loading.set(eventId, job);
    }
    loading.get(eventId).then(onReady);
    return undefined;
  }

  // ---------- 재생기 ----------

  function createPlayer(clip) {
    const frames = clip.frames;
    const text = SOURCE_TEXT[clip.source] || SOURCE_TEXT.radar_estimate;
    let event = null; // { base, start, end, updates: [{t, reasons}], label }
    let index = 0;
    let clipTime = frames[0][0];
    let playing = false;
    let speed = 1;
    let lastWall = null;
    let timelineHead = null;
    let timelineAxis = null;

    // ----- 틀 -----
    const node = element("section", "panel pose");
    const titleId = `pose-title-${Math.random().toString(36).slice(2, 8)}`;
    node.setAttribute("aria-labelledby", titleId);
    const head = element("div", "panel-head");
    const title = element("div", "pose-title");
    const h2 = element("h2", "", "자세 다시 보기");
    h2.id = titleId;
    title.append(h2, element("span", `tag pose-source ${clip.source}`, text.tag));
    const scope = element("span", "muted small-text");
    head.append(title, scope);

    const body = element("div", "pose-body");
    const views = [
      { name: "앞에서", axis: 0 },
      { name: "옆에서", axis: 2 },
    ].map((view) => {
      const figure = element("figure", "pose-view");
      const svg = svgElement("svg", { viewBox: "-75 -110 150 210", preserveAspectRatio: "xMidYMid meet", role: "img" });
      svg.setAttribute("aria-label", `${view.name} 본 자세`);
      svg.append(
        svgElement("line", { class: "pose-floor", x1: -75, x2: 75, y1: FLOOR, y2: FLOOR }),
        Object.assign(svgElement("text", { class: "pose-floor-label", x: -73, y: FLOOR + 8 }), { textContent: "바닥 (발 기준)" }),
      );
      const layer = svgElement("g");
      const missing = Object.assign(svgElement("text", { class: "pose-missing", x: 0, y: 0, "text-anchor": "middle" }), {
        textContent: "이 장면은 자세를 찾지 못했습니다",
      });
      svg.append(layer, missing);
      figure.append(element("figcaption", "pose-view-name", view.name), svg);
      body.append(figure);
      return { ...view, layer, missing };
    });

    const info = element("dl", "pose-info");
    const clockValue = infoRow(info, "이 장면의 시각", "pose-clock");
    const stateValue = infoRow(info, "행동 감지 판단");
    const reasonsLabel = element("dt", "", "이 시점까지의 판단 근거");
    const reasonsWhen = element("span", "pose-when");
    reasonsLabel.append(" ", reasonsWhen);
    const reasonsList = element("ul", "pose-reasons");
    const reasonsDd = element("dd");
    reasonsDd.append(reasonsList);
    const reasonsRow = element("div");
    reasonsRow.append(reasonsLabel, reasonsDd);
    info.append(reasonsRow);
    const hasConfidence = frames.some((f) => f[2]);
    const weakValue = hasConfidence ? infoRow(info, "확신 낮은 관절") : null;
    body.append(info);

    const legend = element("div", "pose-legend");
    legend.setAttribute("aria-hidden", "true");
    legend.append(legendItem("pose-key-bone", "관절 연결"));
    if (hasConfidence) legend.append(legendItem("pose-key-weak", "확신 낮음"));
    legend.append(legendItem("pose-key-hand", "손"), legendItem("pose-key-trail", "최근 1초 손 궤적"));

    // ----- 재생 막대 -----
    const controls = element("div", "pose-controls");
    const buttons = element("div", "pose-buttons");
    const toStart = button("⏮", "처음으로");
    const prev = button("◀", "이전 장면");
    const play = button("▶ 재생", "재생", "pose-play");
    const next = button("▶", "다음 장면");
    const toEvent = button("사건 시작으로");
    buttons.append(toStart, prev, play, next, toEvent);
    const speedGroup = element("div", "segmented");
    speedGroup.setAttribute("role", "group");
    speedGroup.setAttribute("aria-label", "재생 속도");
    const speedButtons = [0.5, 1, 2].map((value) => {
      const b = button(`${value}×`);
      b.setAttribute("aria-pressed", String(value === speed));
      b.addEventListener("click", () => {
        speed = value;
        for (const other of speedButtons) other.setAttribute("aria-pressed", String(other === b));
      });
      speedGroup.append(b);
      return b;
    });
    const time = element("span", "pose-time");
    controls.append(buttons, speedGroup, time);

    const scrub = element("div", "pose-scrub");
    const marks = element("div", "pose-scrub-marks");
    const playhead = element("div", "pose-scrub-head");
    const range = element("input");
    range.type = "range";
    range.min = "0";
    range.max = String(frames.length - 1);
    range.step = "1";
    range.setAttribute("aria-label", "재생 위치");
    scrub.append(element("div", "pose-scrub-track"), marks, playhead, range);
    const axis = element("div", "pose-scrub-axis");
    const help = element(
      "p",
      "muted small",
      "띠는 수상한 행동이 감지된 구간, 눈금은 2초마다 새로 감지한 시각입니다. 위의 시간 흐름 막대에도 지금 위치가 세로선으로 보입니다. 스페이스로 재생·일시정지, 막대에 초점을 두고 ←·→로 한 장면씩 넘깁니다.",
    );

    node.append(head, element("p", "muted small-text pose-note", text.note), body, legend, controls, scrub, axis, help);

    // ----- 동작 -----
    toStart.addEventListener("click", () => { pause(); show(0); });
    prev.addEventListener("click", () => { pause(); show(Math.max(0, index - 1)); });
    next.addEventListener("click", () => { pause(); show(Math.min(frames.length - 1, index + 1)); });
    toEvent.addEventListener("click", () => { pause(); show(eventFrame()); });
    play.addEventListener("click", () => {
      if (!playing && index >= frames.length - 1) show(0);
      setPlaying(!playing);
    });
    range.addEventListener("input", () => { pause(); show(Number(range.value)); });
    node.addEventListener("keydown", (e) => {
      if (e.key === " " && e.target.tagName !== "BUTTON") {
        e.preventDefault();
        play.click();
      }
    });

    function pause() {
      if (playing) setPlaying(false);
    }

    function setPlaying(on) {
      playing = on;
      play.textContent = on ? "❚❚ 일시정지" : "▶ 재생";
      play.setAttribute("aria-label", on ? "일시정지" : "재생");
      lastWall = null;
      if (on) requestAnimationFrame(loop);
    }

    function loop(wall) {
      if (!playing) return;
      if (lastWall !== null) {
        const t = clipTime + (wall - lastWall) * speed;
        if (t >= frames.at(-1)[0]) {
          show(frames.length - 1);
          setPlaying(false);
          return;
        }
        show(frameAt(t), t);
      }
      lastWall = wall;
      requestAnimationFrame(loop);
    }

    function frameAt(t) {
      let lo = 0;
      let hi = frames.length - 1;
      while (lo < hi) {
        const mid = (lo + hi + 1) >> 1;
        if (frames[mid][0] <= t) lo = mid;
        else hi = mid - 1;
      }
      return lo;
    }

    function eventFrame() {
      if (!event) return 0;
      const i = frameAt(event.start);
      return frames[i][0] < event.start && i < frames.length - 1 ? i + 1 : i;
    }

    function show(i, t = frames[i][0]) {
      index = i;
      clipTime = t;
      range.value = String(i);
      range.setAttribute("aria-valuetext", event ? `${clockTenths(event.base + t)}` : `${(t / 1000).toFixed(1)}초`);
      draw(i, t);
      describe(i, t);
    }

    // ----- 그리기 -----
    function joints(i) {
      const [, flat, valid] = frames[i];
      if (!flat) return null;
      const pts = [];
      for (let j = 0; j < flat.length / 3; j += 1) pts.push([flat[j * 3], flat[j * 3 + 1], flat[j * 3 + 2]]);
      const dy = clip.feet ? FLOOR - Math.max(...clip.feet.map((j) => pts[j][1])) : 0;
      return { pts: pts.map(([x, y, z]) => [x, y + dy, z]), valid: (j) => !valid || valid[j] === "1" };
    }

    function draw(i, t) {
      const now = joints(i);
      for (const view of views) {
        view.layer.replaceChildren();
        view.missing.style.display = now ? "none" : "";
        if (!now) continue;
        const at = (p) => [p[view.axis], p[1]];
        for (const hand of clip.hands || []) {
          let prevPoint = null;
          for (let k = i; k >= 0 && t - frames[k][0] <= TRAIL_MS; k -= 1) {
            const past = joints(k);
            if (!past) break;
            const p = at(past.pts[hand]);
            if (prevPoint) {
              const age = (t - frames[k][0]) / TRAIL_MS;
              view.layer.append(svgElement("line", {
                class: "pose-trail", x1: prevPoint[0], y1: prevPoint[1], x2: p[0], y2: p[1],
                "stroke-opacity": (0.7 * (1 - age)).toFixed(2),
              }));
            }
            prevPoint = p;
          }
        }
        for (const [a, b] of clip.bones) {
          const pa = at(now.pts[a]);
          const pb = at(now.pts[b]);
          const strong = now.valid(a) && now.valid(b);
          view.layer.append(svgElement("line", { class: strong ? "pose-bone" : "pose-bone weak", x1: pa[0], y1: pa[1], x2: pb[0], y2: pb[1] }));
        }
        if (clip.head) {
          const [l, r] = clip.head.map((j) => at(now.pts[j]));
          const radius = Math.max(9, Math.hypot(l[0] - r[0], l[1] - r[1]) * 0.75);
          const strong = clip.head.some((j) => now.valid(j));
          view.layer.append(svgElement("circle", { class: strong ? "pose-head" : "pose-head weak", cx: (l[0] + r[0]) / 2, cy: (l[1] + r[1]) / 2, r: radius }));
        }
        for (const j of clip.hand_detail || []) {
          const p = at(now.pts[j]);
          view.layer.append(svgElement("circle", { class: "pose-hand", cx: p[0], cy: p[1], r: 1.4 }));
        }
        for (const j of clip.hands || []) {
          const p = at(now.pts[j]);
          view.layer.append(
            svgElement("circle", { class: "pose-hand", cx: p[0], cy: p[1], r: 3 }),
            svgElement("circle", { class: "pose-hand-ring", cx: p[0], cy: p[1], r: 6 }),
          );
        }
      }
      if (weakValue) {
        const count = now ? clip.joints.length - clip.joints.filter((_, j) => now.valid(j)).length : null;
        weakValue.textContent = count === null ? "-" : `${clip.joints.length}개 중 ${count}개`;
      }
    }

    // ----- 오른쪽 설명과 막대 위치 -----
    function describe(i, t) {
      time.textContent = `${seconds(t)} / ${seconds(clip.duration_ms)}`;
      playhead.style.left = percent(t);
      if (!event) return;
      clockValue.textContent = clockTenths(event.base + t);
      const inside = t >= event.start && t <= event.end;
      stateValue.className = `pose-state ${inside ? "in" : "out"}`;
      stateValue.textContent = inside ? `${event.label} 진행 중` : t < event.start ? "사건 전" : "사건 끝난 뒤";
      const last = event.updates.filter((u) => u.t <= t).at(-1);
      reasonsList.replaceChildren(...(last ? last.reasons : ["아직 판단 전"]).map((r) => element("li", "", r)));
      reasonsWhen.textContent = last ? `(${clock(new Date(event.base + last.t).toISOString())} 갱신 기준)` : "";
      if (timelineHead && timelineAxis) {
        const absolute = event.base + t;
        const { t0, t1 } = timelineAxis;
        timelineHead.hidden = absolute < t0 || absolute > t1;
        timelineHead.style.left = `${(((absolute - t0) / (t1 - t0)) * 100).toFixed(3)}%`;
      }
    }

    const percent = (t) => `${((t / clip.duration_ms) * 100).toFixed(3)}%`;

    // 경보가 갱신될 때마다 부른다 (사건 끝 시각·갱신 목록이 늘어난다)
    function setEvent(group) {
      const start = new Date(group.start).getTime();
      const base = clip.start ? new Date(clip.start).getTime() : start - clip.event_offset_ms;
      const updates = [group.latest, ...group.history]
        .map((e) => ({ t: new Date(e.event_end).getTime() - base, reasons: e.reasons }))
        .sort((a, b) => a.t - b.t);
      const first = !event;
      const label = group.label === "수상한 행동" ? "수상한 행동 감지" : group.label; // 사건이 하나면 번호가 없다
      event = { base, start: start - base, end: new Date(group.end).getTime() - base, updates, label };

      const before = Math.max(0, Math.round(event.start / 1000));
      scope.textContent = `${label} · 사건 ${before}초 전부터`;
      marks.replaceChildren();
      const band = element("div", "pose-scrub-event");
      band.style.left = percent(Math.max(0, event.start));
      band.style.width = `calc(${percent(Math.min(clip.duration_ms, event.end))} - ${percent(Math.max(0, event.start))})`;
      band.title = `${label} ${clock(group.start)}~${clock(group.end)}`;
      marks.append(band);
      for (const u of updates) {
        if (u.t < 0 || u.t > clip.duration_ms) continue;
        const tick = element("span", "pose-scrub-tick");
        tick.style.left = percent(u.t);
        tick.title = `갱신 ${clock(new Date(base + u.t).toISOString())}`;
        marks.append(tick);
      }
      if (updates.length && updates[0].t >= 0 && updates[0].t <= clip.duration_ms) {
        const mark = element("span", "pose-scrub-mark", "첫 판단");
        mark.style.left = percent(updates[0].t);
        marks.append(mark);
      }
      axis.replaceChildren();
      const step = clip.duration_ms > 40000 ? 10000 : 5000;
      for (let t = 0; t < clip.duration_ms - step / 2; t += step) axis.append(axisLabel(t));
      axis.append(axisLabel(clip.duration_ms));

      if (first) show(eventFrame());
      else describe(index, clipTime);
    }

    function axisLabel(t) {
      const label = element("span", "", clock(new Date(event.base + t).toISOString()));
      label.style.left = percent(t);
      return label;
    }

    // 시간 흐름 막대(경보 상세 위쪽)에 지금 위치를 같이 보인다. 상세를 다시 그릴 때마다 다시 붙인다
    function bindTimeline(track, t0, t1) {
      timelineHead = element("span", "timeline-head");
      timelineAxis = { t0, t1 };
      track.append(timelineHead);
      describe(index, clipTime);
    }

    return {
      node,
      setEvent,
      bindTimeline,
      stop: () => pause(),
    };
  }

  // ---------- 작은 도우미 ----------

  function infoRow(list, label, className = "") {
    const row = element("div");
    const value = element("dd", className, "-");
    row.append(element("dt", "", label), value);
    list.append(row);
    return value;
  }

  function legendItem(className, label) {
    const item = element("span");
    item.append(element("i", `pose-key ${className}`), label);
    return item;
  }

  function button(label, ariaLabel, className = "") {
    const node = element("button", className, label);
    node.type = "button";
    if (ariaLabel) node.setAttribute("aria-label", ariaLabel);
    return node;
  }

  function clockTenths(ms) {
    const date = new Date(ms);
    return `${clock(date.toISOString())}.${Math.floor(date.getMilliseconds() / 100)}`;
  }

  function seconds(ms) {
    const s = Math.max(0, ms) / 1000;
    return `${String(Math.floor(s / 60)).padStart(2, "0")}:${(s % 60).toFixed(1).padStart(4, "0")}`;
  }

  RaFi.pose = { request, createPlayer };
})((window.RaFi = window.RaFi || {}));
