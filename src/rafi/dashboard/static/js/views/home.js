// 0 · 개요: 지금 해야 할 조치가 맨 위, 숫자와 추이는 그 아래
//
// 집계(미확인 3건, 오늘 7건)는 보고용 틀이고, 당직자에게 필요한 건 조치용 틀이다.
// 그래서 맨 위는 "어디를, 왜, 얼마나 됐나 + 확인 처리" 한 묶음이고 숫자는 레인 아래로 내렸다.
// 레이더 사건이 끝나도 미확인이면 레인에 남는다 (진행 중일 때만 띄우면 4분 전 L2가 사라진다).

(function (RaFi) {
  "use strict";

  const { element, link, clock, isToday, where, gradeBadge, gradeText, evidenceSummary,
          ackControls, syncList, timeLabel, ongoingTag, duration, byPriority } = RaFi.dom;
  const { store, plan } = RaFi;

  const DAY_MINUTES = 24 * 60;

  function mount(root) {
    // 청소 시간대 경보는 오탐이 많아 기본으로 접어 둔다. 펼친 상태는 이 화면이 기억한다
    let showCleaning = false;

    // ---------- 조치 레인 ----------
    const lane = element("section", "lane");
    lane.setAttribute("aria-label", "지금 조치");
    const laneHead = element("div", "lane-head");
    const laneCount = element("span", "lane-count");
    laneHead.append(element("h2", "", "지금 조치"), laneCount, link("#/alerts", "more", "경보 기록 전체 →"));

    const acts = element("ol", "acts");
    const clear = element("p", "lane-clear", "확인할 경보가 없습니다.");

    const fold = element("div", "folded");
    const foldText = element("span", "");
    const foldButton = element("button", "", "");
    foldButton.type = "button";
    foldButton.addEventListener("click", () => {
      showCleaning = !showCleaning;
      drawLane();
    });
    fold.append(foldText, foldButton);

    const stats = element("div", "stats");
    const unackedValue = statCell(stats, "미확인");
    const todayValue = statCell(stats, "오늘 경보");
    const lastSeenValue = statCell(stats, "마지막 수신");
    const ackTimeValue = statCell(stats, "평균 확인 소요");

    lane.append(laneHead, acts, clear, fold, stats);

    // ---------- 오늘 시간 막대 ----------
    const dayPanel = element("section", "panel");
    const dayHead = element("div", "panel-head");
    const dayTotals = element("p", "muted small-text");
    dayHead.append(element("h2", "", "오늘"), dayTotals);
    const dayBar = element("div", "day-bar");
    const dayAxis = element("div", "day-axis");
    for (const hour of ["00", "06", "12", "18", "24"]) dayAxis.append(element("span", "", hour));
    dayPanel.append(
      dayHead,
      dayBar,
      dayAxis,
      element("p", "muted small", "꽉 찬 점은 미확인, 빈 점은 확인된 경보입니다. 동그라미는 레이더+RF, 사각형은 레이더만, 마름모는 RF만입니다. 회색 띠는 청소 시간대입니다."),
    );

    // ---------- 평면도 ----------
    const planPanel = element("section", "panel");
    const planHead = element("div", "panel-head");
    planHead.append(element("h2", "", "평면도"), link("#/space", "more", "3D로 보기 →"));
    const svg = plan.createSvg("칸 평면도");
    planPanel.append(
      planHead,
      svg,
      plan.legend(),
      element("p", "muted small", "위에서 본 모습 · 위쪽이 뒷벽, 아래쪽이 출입문"),
    );

    const layout = element("div", "layout");
    layout.append(dayPanel, planPanel);
    root.append(lane, layout);

    function drawLane() {
      const { state } = store;
      const unacked = store.unackedAlerts();
      const cleaning = unacked.filter((a) => a.in_cleaning_window);
      const shown = (showCleaning ? unacked : unacked.filter((a) => !a.in_cleaning_window)).sort(byPriority);

      laneCount.textContent = state.loaded
        ? `${shown.length}건` + (!showCleaning && cleaning.length ? ` · 청소 시간대 ${cleaning.length}건 접어둠` : "")
        : "";

      syncList(acts, shown, {
        key: (a) => a.alert_id,
        sig: (a) => `${a.updated_at}|${state.acking.get(a.alert_id) || ""}|${store.isOngoing(a.alert_id)}`,
        build: actItem,
      });

      clear.hidden = !state.loaded || shown.length > 0 || cleaning.length > 0;
      fold.hidden = cleaning.length === 0;
      if (cleaning.length) {
        const windows = (state.room ? state.room.cleaning_windows : [])
          .map((w) => `${w.start.slice(0, 5)}~${w.end.slice(0, 5)}`)
          .join(", ");
        foldText.textContent = showCleaning
          ? `청소 시간대(${windows}) 경보 ${cleaning.length}건을 함께 보고 있습니다`
          : `청소 시간대(${windows}) 경보 ${cleaning.length}건을 접어 두었습니다`;
        foldButton.textContent = showCleaning ? "다시 접기" : `${cleaning.length}건 보기`;
      }
    }

    function drawStats() {
      const { state } = store;
      if (!state.loaded) return;
      const today = [...state.alerts.values()].filter((a) => isToday(a.started_at));
      const cleaning = today.filter((a) => a.in_cleaning_window).length;
      const acked = today.filter((a) => a.status !== "unacked" && a.acked_at);

      unackedValue.textContent = String(store.unackedAlerts().length);
      todayValue.replaceChildren(
        document.createTextNode(String(today.length)),
        element("small", "", cleaning ? ` · 청소 ${cleaning}` : ` · 확인 ${acked.length}`),
      );
      // 경보가 뜨고 사람이 확인 처리를 누르기까지 걸린 평균 시간
      ackTimeValue.textContent = acked.length
        ? duration(acked.reduce((sum, a) => sum + (new Date(a.acked_at) - new Date(a.started_at)), 0) / acked.length)
        : "-";
    }

    function drawDay() {
      const { state } = store;
      const today = [...state.alerts.values()].filter((a) => isToday(a.started_at));
      const unacked = today.filter((a) => a.status === "unacked").length;
      const cleaning = today.filter((a) => a.in_cleaning_window).length;
      dayTotals.textContent = state.loaded
        ? `경보 ${today.length} · 확인 ${today.length - unacked} · 미확인 ${unacked}` + (cleaning ? ` · 청소 시간대 ${cleaning}` : "")
        : "";

      dayBar.replaceChildren(element("div", "day-track"));
      for (const cleaningWindow of state.room ? state.room.cleaning_windows : []) {
        const band = element("div", "day-cleaning");
        const start = minutesOf(cleaningWindow.start);
        band.style.left = percent(start);
        band.style.width = percent(minutesOf(cleaningWindow.end) - start);
        band.title = `청소 ${cleaningWindow.start.slice(0, 5)}~${cleaningWindow.end.slice(0, 5)}`;
        dayBar.append(band);
      }
      // 미확인을 나중에 그려 겹칠 때 위에 오게 한다
      const ordered = [...today].sort((a, b) => (a.status === b.status ? 0 : a.status === "unacked" ? 1 : -1));
      for (const alert of ordered) {
        const label = `${gradeText(alert.grade)} · ${where(alert, state.room)} · ${clock(alert.started_at)}`;
        const dot = link(`#/alerts/${alert.alert_id}`, `day-dot ${alert.grade} ${alert.status}`);
        dot.style.left = percent(minutesOfDate(new Date(alert.started_at)));
        dot.title = label;
        dot.setAttribute("aria-label", label);
        dayBar.append(dot);
      }
      const now = element("div", "day-now");
      now.style.left = percent(minutesOfDate(new Date()));
      now.title = "지금";
      dayBar.append(now);
    }

    function update(change) {
      const { state } = store;

      if (change.kind === "all" || change.kind === "devices") {
        const seen = [...state.devices.values()].map((d) => d.last_seen).filter(Boolean).sort();
        lastSeenValue.textContent = seen.length ? clock(seen.at(-1)) : "-";
      }
      if (change.kind === "tick") drawDay(); // "지금" 표시를 옮긴다
      if (change.kind === "ongoing") drawLane(); // 진행 중 표시만 바뀐다
      if (change.kind === "devices" || change.kind === "connection" || change.kind === "tick") return;

      drawLane();
      drawStats();

      // 확인 처리 중 표시만 바뀐 경우에는 평면도와 시간 막대를 다시 그리지 않는다
      if (change.kind !== "ack") {
        if (state.room) plan.drawPlan(svg, state.room, plan.gradesByRoi(store.unackedAlerts()));
        drawDay();
      }
    }

    update({ kind: "all" });
    return { update };
  }

  function statCell(parent, label) {
    const cell = element("div", "stat");
    const value = element("p", "stat-value", "-");
    cell.append(element("p", "stat-label", label), value);
    parent.append(cell);
    return value;
  }

  // 조치 한 건: 등급 → 어디 → 왜 → 얼마나 됐나 → 확인 처리.
  // 읽는 순서가 곧 판단 순서가 되도록 세로로 쌓는다
  function actItem(alert) {
    const { state } = store;
    const item = element("li", `act ${alert.grade}`);

    const main = element("div", "act-main");
    const tags = element("div", "act-tags");
    tags.append(gradeBadge(alert.grade, { source: true }));
    if (store.isOngoing(alert.alert_id)) tags.append(ongoingTag(alert));
    if (alert.in_cleaning_window) tags.append(element("span", "tag", "청소 시간대"));
    main.append(tags, link(`#/alerts/${alert.alert_id}`, "act-where", where(alert, state.room)), evidenceSummary(alert));

    const side = element("div", "act-side");
    side.append(timeLabel(alert.started_at, "elapsed"), ackControls(alert, state.acking.get(alert.alert_id), store.ack));

    item.append(main, side);
    return item;
  }

  // "10:00:00" → 600
  function minutesOf(time) {
    const [hours, minutes] = time.split(":").map(Number);
    return hours * 60 + minutes;
  }

  function minutesOfDate(date) {
    return date.getHours() * 60 + date.getMinutes() + date.getSeconds() / 60;
  }

  function percent(minutes) {
    return `${((minutes / DAY_MINUTES) * 100).toFixed(3)}%`;
  }

  RaFi.views = RaFi.views || {};
  RaFi.views.home = { mount };
})((window.RaFi = window.RaFi || {}));
