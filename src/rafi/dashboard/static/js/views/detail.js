// 2 · 경보 상세: 경보 하나의 근거·시간 흐름·위치를 보고 확인 처리한다
// 레이더 사건에 자세 클립이 있으면 시간 흐름 아래에 '자세 다시 보기'를 붙인다 (js/views/pose.js)

(function (RaFi) {
  "use strict";

  const { element, link, clock, dateTime, where, gradeBadge, evidenceList, groupEvidence, eventSpan, latestRadarGroup, ongoingTag, ackControls } = RaFi.dom;
  const { store, pose } = RaFi;

  function mount(root, [idText]) {
    const alertId = Number(idText);
    let lastSig = null;
    // 2초마다 다시 그려도 "이전 갱신"을 펼친 상태가 사건별로 유지되도록 화면이 기억한다
    const view = { openHistory: new Set() };
    // 자세 재생기는 클립마다 한 번 만들고, 다시 그릴 때 같은 것을 옮겨 붙인다 (재생 위치 유지)
    const players = new Map();
    const live = { current: null }; // 진행 중인 경보의 실시간 자세 (사건이 끝나면 치운다)
    const redraw = () => {
      lastSig = null;
      update({ kind: "all" });
    };

    function update(change) {
      if (change.kind === "devices" || change.kind === "connection" || change.kind === "tick") return;
      if ((change.kind === "alert" || change.kind === "ack") && change.id !== alertId) return;

      const { state } = store;
      const alert = state.alerts.get(alertId);
      const sig = alert
        ? `${alert.updated_at}|${alert.status}|${state.acking.get(alertId) || ""}|${state.room ? 1 : 0}|${store.isOngoing(alertId)}|${state.demo.enabled}`
        : `missing|${state.loaded}`;
      if (sig === lastSig) return; // 다른 경보의 갱신이나 같은 내용이면 다시 그리지 않는다
      lastSig = sig;

      // 펼침 상태는 다시 그리기 직전에 화면에서 직접 읽는다 (toggle 이벤트는 조금 늦게 오므로)
      for (const details of root.querySelectorAll(".evidence-history")) {
        if (details.open) view.openHistory.add(details.dataset.key);
        else view.openHistory.delete(details.dataset.key);
      }

      if (!alert) {
        root.replaceChildren(...missing(alertId, state.loaded));
        return;
      }
      const nodes = render(alert, view);
      const poses = posePanels(alert, players, live, redraw);
      // 재생기 단추에 초점이 있었으면 옮겨 붙인 뒤 되돌린다
      const focused = poses.some((p) => p.node.contains(document.activeElement)) ? document.activeElement : null;
      nodes.splice(3, 0, ...poses.map((p) => p.node)); // 시간 흐름 바로 아래
      root.replaceChildren(...nodes);
      if (focused) focused.focus();
      bindTimeline(root, poses);
    }

    update({ kind: "all" });
    return {
      update,
      unmount() {
        for (const player of players.values()) player.stop();
        if (live.current) live.current.stop();
      },
    };
  }

  // 경보의 자세 칸: 클립이 있으면 재생기, 없으면 이유 문구 (js/views/pose.js가 정한다).
  // 클립을 아직 읽는 중이면 다 읽은 뒤 다시 그린다. 클립 내용이 바뀌면(뒤쪽 구간이 더 쌓임) 재생기를 새로 만든다
  function posePanels(alert, players, live, redraw) {
    const panels = [];
    // 자세 칸은 하나다. 사건이 진행 중이고 자세 연동이 켜져 있으면 실시간 자세,
    // 사건이 끝나면 같은 자리가 다시 보기(클립)로 바뀐다. 진행 중에는 클립을 읽지 않는다
    if (pose.wantsLive(alert, redraw)) {
      if (!live.current) {
        live.current = pose.createLive("지금 자세 (실시간)",
          "사건이 끝나면 이 자리가 자세 다시 보기로 바뀝니다.");
      }
      live.current.setRoom(store.roomOf(alert), alert.roi, alert.grade);
      panels.push({ group: null, node: live.current.node, player: null });
      return panels;
    }

    const result = pose.request(alert, redraw);
    if (result === undefined && live.current) {
      // 사건이 막 끝나 클립을 읽는 중에는 실시간 칸을 그대로 두고, 다 읽으면 바꾼다
      panels.push({ group: null, node: live.current.node, player: null });
      return panels;
    }
    if (live.current) {
      live.current.stop();
      live.current = null;
    }
    if (!result) return panels;
    const group = groupEvidence(alert.evidence).find((g) => g.source === "radar");
    if (result.kind === "notice") {
      for (const player of players.values()) player.stop();
      players.clear();
      panels.push({ group, node: pose.createNotice(result), player: null });
      return panels;
    }
    const key = `${result.key}|${result.version}`;
    for (const [other, player] of players) {
      if (other === key) continue;
      player.stop();
      players.delete(other);
    }
    if (!players.has(key)) players.set(key, pose.createPlayer(result.clip, { demo: result.demo }));
    const player = players.get(key);
    player.setEvent(group, store.roomOf(alert), alert.roi, alert.grade);
    panels.push({ group, node: player.node, player });
    return panels;
  }

  function bindTimeline(root, poses) {
    const panel = root.querySelector(".timeline");
    if (!panel) return;
    for (const { group, player } of poses) {
      if (!player) continue;
      const track = panel.querySelector(`.timeline-track[data-key="${CSS.escape(group.key)}"]`);
      if (track) player.bindTimeline(track, Number(panel.dataset.t0), Number(panel.dataset.t1));
    }
  }

  function render(alert, view) {
    const { state } = store;

    const crumbs = element("p", "crumbs");
    crumbs.append(link("#/", "", "개요"), " › ", link("#/alerts", "", "경보 목록"), ` › 경보 #${alert.alert_id}`);

    const head = element("section", `panel detail-head ${alert.grade}`);
    const tags = element("div", "head");
    tags.append(
      gradeBadge(alert.grade, { source: true }), // 상세는 자리가 넉넉하니 근거 장비까지 보인다
      element("span", `status ${alert.status}`, alert.status === "unacked" ? "미확인" : "확인됨"),
    );
    if (store.isOngoing(alert.alert_id)) tags.append(ongoingTag(alert));
    if (alert.in_cleaning_window) tags.append(element("span", "tag", "청소 시간대"));

    const meta = [`경보 #${alert.alert_id}`, `${dateTime(alert.started_at)} 시작`, `마지막 갱신 ${dateTime(alert.updated_at)}`];
    head.append(
      tags,
      element("h1", "", where(alert, store.roomOf(alert))),
      element("p", "muted", meta.join(" · ")),
      ackControls(alert, state.acking.get(alert.alert_id), store.ack),
    );

    const evidencePanel = element("section", "panel");
    evidencePanel.append(
      element("h2", "", "판단 근거"),
      evidenceList(alert, { history: true, openHistory: view.openHistory }),
    );

    return [crumbs, head, timeline(alert, store.isOngoing(alert.alert_id)), evidencePanel];
  }

  // 시간 흐름: 판단 근거의 사건 묶음마다 한 줄 (레이더 사건, RF 판단).
  // 축은 첫 사건 시작부터 마지막 끝까지. 레이더 막대 위 눈금은 2초 갱신이 온 시각(그 갱신의 event_end)이다.
  // 등급이 바뀐 시점(L1 → L2)은 서버가 이력을 저장하지 않아 그리지 않는다.
  const MIN_AXIS_MS = 10000; // 아주 짧은 사건도 막대가 보이도록

  // live: 진행 중이면 가장 최근 레이더 사건 막대 끝을 깜빡인다
  function timeline(alert, live) {
    const groups = groupEvidence(alert.evidence);
    const current = live ? latestRadarGroup(alert) : null;
    const panel = element("section", "panel timeline");
    panel.append(element("h2", "", "시간 흐름"));

    const t0 = Math.min(...groups.map((g) => ms(g.start)));
    const t1 = Math.max(t0 + MIN_AXIS_MS, ...groups.map((g) => ms(g.end)));
    const position = (t) => `${(((t - t0) / (t1 - t0)) * 100).toFixed(3)}%`;
    panel.dataset.t0 = String(t0); // 자세 재생기가 지금 위치 선을 그릴 때 쓴다
    panel.dataset.t1 = String(t1);

    const rows = element("div", "timeline-rows");
    for (const group of groups) {
      const span = eventSpan(group.start, group.end);
      const track = element("div", "timeline-track");
      track.dataset.key = group.key;
      track.setAttribute("role", "img");
      track.setAttribute("aria-label", `${group.label} ${span}`);
      const isCurrent = current && current.key === group.key;
      const bar = element("div", `timeline-bar ${group.source}${isCurrent ? " live" : ""}`);
      bar.style.left = position(ms(group.start));
      bar.style.width = `calc(${position(ms(group.end))} - ${position(ms(group.start))})`;
      bar.title = `${group.label} · ${span}${isCurrent ? " · 진행 중" : ""}`;
      track.append(bar);
      if (group.source === "radar") {
        for (const update of [group.latest, ...group.history]) {
          const tick = element("span", "timeline-tick");
          tick.style.left = position(ms(update.event_end));
          tick.title = `갱신 ${clock(update.event_end)}`;
          track.append(tick);
        }
      }
      rows.append(element("span", "timeline-label", group.label), track);
    }

    const axis = element("div", "timeline-axis");
    for (let i = 0; i <= 4; i += 1) {
      axis.append(element("span", "", clock(new Date(t0 + ((t1 - t0) * i) / 4).toISOString())));
    }
    const axisRow = element("div", "timeline-rows");
    axisRow.append(element("span"), axis);

    panel.append(
      rows,
      axisRow,
    );
    return panel;
  }

  function ms(iso) {
    return new Date(iso).getTime();
  }

  function missing(alertId, loaded) {
    if (!loaded) return [element("p", "muted empty", "불러오는 중…")];
    return [
      element("p", "muted empty", `경보 #${alertId}을(를) 찾을 수 없습니다. 최근 500건 밖이거나 없는 번호입니다.`),
      link("#/alerts", "", "경보 목록으로 가기"),
    ];
  }

  RaFi.views = RaFi.views || {};
  RaFi.views.detail = { mount };
})((window.RaFi = window.RaFi || {}));
