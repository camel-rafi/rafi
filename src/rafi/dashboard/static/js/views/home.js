// 0 · 개요: 맨 위는 등급별 미확인 건수 카드, 그 아래 지금 해야 할 조치, 경보 위치 평면도
//
// 등급 카드는 이 시스템을 모르는 관리자도 한눈에 읽도록 행동 문구와 쉬운 문장을 쓴다.
// 급한 순서(지금 확인 → 확인 필요 → 참고)로 놓고, 미확인이 있는 카드는 모두 등급 색으로 불이 들어온다.
// 누르면 그 등급의 미확인 경보만 걸러 경보 목록으로 간다.
//
// 개요는 당직자가 "지금 무엇을 해야 하나"만 읽는 화면이다. 집계(오늘 건수, 평균 확인 소요)와
// 하루 시간 막대는 판단에 쓰이지 않아 두지 않는다. 점수 같은 판단 근거는 경보 목록·상세에서 본다.
// 레이더 사건이 끝나도 미확인이면 레인에 남는다 (진행 중일 때만 띄우면 4분 전 L2가 사라진다).

(function (RaFi) {
  "use strict";

  const { element, link, where, gradeBadge, gradeCode, ackControls, syncList, timeLabel, ongoingTag, byPriority, GRADE } = RaFi.dom;
  const { store, plan } = RaFi;

  function mount(root) {
    // 청소 시간대 경보는 오탐이 많아 기본으로 접어 둔다. 펼친 상태는 이 화면이 기억한다
    let showCleaning = false;

    // ---------- 등급 카드 ----------
    const cardsSection = element("section", "grade-cards");
    cardsSection.setAttribute("aria-label", "등급별 미확인 경보");
    const ORDER = Object.keys(GRADE).sort((a, b) => GRADE[a].order - GRADE[b].order);
    const cards = new Map(ORDER.map((grade) => [grade, gradeCard(grade)]));
    const lastCounts = new Map();
    cardsSection.append(...[...cards.values()].map((c) => c.node));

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

    lane.append(laneHead, acts, clear, fold);

    // ---------- 경보 위치 평면도 ----------
    // 위치가 있는 미확인 경보가 있을 때만 보인다. 조용할 때의 빈 평면도는 판단에 쓰이지 않는다
    const planPanel = element("section", "panel home-plan");
    const planHead = element("div", "panel-head");
    planHead.append(element("h2", "", "경보 위치"), link("#/space", "more", "3D로 보기 →"));
    const svg = plan.createSvg("경보 위치 평면도");
    planPanel.append(planHead, svg, plan.legend());

    root.append(cardsSection, lane, planPanel);

    function drawCards() {
      const { state } = store;
      const unacked = store.unackedAlerts();
      for (const grade of ORDER) {
        const list = unacked.filter((a) => a.grade === grade);
        const cleaning = list.filter((a) => a.in_cleaning_window).length;
        const card = cards.get(grade);
        card.set(state.loaded ? list.length : null, cleaning);
        // 새로 늘어나면 잠깐 눈에 띄게 한다 (처음 불러올 때는 하지 않는다)
        const before = lastCounts.get(grade);
        if (state.loaded && before !== undefined && list.length > before) card.flash();
        if (state.loaded) lastCounts.set(grade, list.length);
      }
    }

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

    function drawPlan() {
      const { state } = store;
      const grades = plan.gradesByRoi(store.unackedAlerts());
      planPanel.hidden = !state.room || grades.size === 0;
      // 보이게 한 뒤에 그린다. 숨긴 요소는 getBBox()가 0이라 구역 이름 위치 보정이 건너뛰어진다
      if (!planPanel.hidden) plan.drawPlan(svg, state.room, grades);
    }

    function update(change) {
      if (change.kind === "ongoing") drawLane(); // 진행 중 표시만 바뀐다
      if (change.kind === "devices" || change.kind === "connection" || change.kind === "tick") return;

      drawCards();
      drawLane();
      // 확인 처리 중 표시만 바뀐 경우에는 평면도를 다시 그리지 않는다
      if (change.kind !== "ack") drawPlan();
    }

    update({ kind: "all" });
    return { update };
  }

  // 등급 카드 하나. 미확인이 있으면 불이 들어오고(lit) 목록으로 가는 링크가 된다.
  // 없으면 꺼진 상자로 남는다. 문장은 켜져도 꺼져도 같아서 불이 들어올 때 자리가 움직이지 않는다
  function gradeCard(grade) {
    const info = GRADE[grade];
    const node = link("#/alerts", `grade-card ${grade}`);
    const head = element("span", "grade-card-head");
    head.append(gradeCode(grade), element("span", "grade-card-action", info.action));
    const count = element("span", "grade-card-count", "-");
    const plain = element("span", "grade-card-plain", info.plain);
    const note = element("span", "grade-card-note");
    node.append(head, count, plain, note);
    node.addEventListener("click", (event) => {
      if (!node.classList.contains("lit")) {
        event.preventDefault();
        return;
      }
      RaFi.views.alerts.showUnacked(grade);
    });

    function set(total, cleaning) {
      const empty = !total;
      node.classList.toggle("lit", !empty);
      count.textContent = total === null ? "-" : empty ? "없음" : `${total}건`;
      note.textContent = cleaning ? `청소 시간대 ${cleaning}건 포함` : "";
      note.hidden = !cleaning;
      if (empty) {
        node.removeAttribute("href");
        node.setAttribute("aria-label", `${info.action}: 미확인 경보 없음`);
      } else {
        node.href = "#/alerts";
        node.setAttribute("aria-label", `${info.action} ${total}건: ${info.plain} 미확인 경보 목록 보기`);
      }
    }

    function flash() {
      node.classList.remove("arrived");
      void node.offsetWidth; // 애니메이션을 처음부터 다시 시작한다
      node.classList.add("arrived");
    }
    node.addEventListener("animationend", () => node.classList.remove("arrived"));

    return { node, set, flash };
  }

  // 조치 한 건: 등급 → 어디 → 얼마나 됐나 → 확인 처리.
  // 읽는 순서가 곧 판단 순서가 되도록 놓는다. 점수 같은 근거는 경보 상세에서 본다
  function actItem(alert) {
    const { state } = store;
    const item = element("li", `act ${alert.grade}`);

    const main = element("div", "act-main");
    const tags = element("div", "act-tags");
    tags.append(gradeBadge(alert.grade, { source: true }));
    if (store.isOngoing(alert.alert_id)) tags.append(ongoingTag(alert));
    if (alert.in_cleaning_window) tags.append(element("span", "tag", "청소 시간대"));
    main.append(tags, link(`#/alerts/${alert.alert_id}`, "act-where", where(alert, state.room)));

    const side = element("div", "act-side");
    side.append(timeLabel(alert.started_at, "elapsed"), ackControls(alert, state.acking.get(alert.alert_id), store.ack));

    item.append(main, side);
    return item;
  }

  RaFi.views = RaFi.views || {};
  RaFi.views.home = { mount };
})((window.RaFi = window.RaFi || {}));
