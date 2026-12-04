// 칸 3D 보기 (공간 보기에서 쓰고, 나중에 사건 재생에서도 쓴다)
//
// 라이브러리 없이 직교 투영으로 그린다. 면마다 깊이를 구해 먼 것부터 칠한다(화가 알고리즘).
// 좌표는 설정 파일(config/rafi.yaml)의 cm 그대로: x 좌측 칸막이 → 우측, y 뒷벽 → 문, z 바닥 → 천장.
// "위에서" 시점은 2D 평면도와 같은 방향(위쪽이 뒷벽, x가 오른쪽)으로 보이게 맞췄다.

(function (RaFi) {
  "use strict";

  const { svgElement, GRADE } = RaFi.dom;

  const VIEW_W = 760;
  const VIEW_H = 560;
  const MAX_PITCH = Math.PI / 2 - 0.02; // 바로 위에서
  const MIN_PITCH = 0.05; // 거의 옆에서
  const STEP = Math.PI / 8;
  const MARGIN = 36; // 이름표가 잘리지 않을 여백 (px)
  const FLOOR_DEPTH = 1e9; // 바닥은 어느 각도에서도 맨 뒤

  // [yaw, pitch]: yaw는 수직축 회전, pitch는 내려다보는 각도
  const PRESETS = {
    oblique: [-0.65, 0.62],
    top: [0, MAX_PITCH],
    door: [0, 0.18],
    radar: [Math.PI, 0.75],
  };

  const KIND = { radar: "행동 감지 센서", rf: "전파 감지 센서" };

  function create(container) {
    const svg = svgElement("svg", {
      class: "room3d",
      viewBox: `0 0 ${VIEW_W} ${VIEW_H}`,
      role: "img",
      "aria-label": "칸 3D 보기. 끌거나 방향키로 돌릴 수 있습니다",
      tabindex: "0",
    });
    container.append(svg);

    const view = { yaw: PRESETS.oblique[0], pitch: PRESETS.oblique[1] };
    let scene = null; // { room, grades: Map(roi → 등급), selected: roi | null, layers: { fixtures, zones } }
    let drag = null;
    let pose = null;

    svg.addEventListener("pointerdown", (event) => {
      drag = { x: event.clientX, y: event.clientY, yaw: view.yaw, pitch: view.pitch };
      svg.setPointerCapture(event.pointerId);
    });
    svg.addEventListener("pointermove", (event) => {
      if (!drag) return;
      view.yaw = drag.yaw + (event.clientX - drag.x) * 0.008;
      view.pitch = clamp(drag.pitch - (event.clientY - drag.y) * 0.006);
      draw();
    });
    const endDrag = () => {
      drag = null;
    };
    svg.addEventListener("pointerup", endDrag);
    svg.addEventListener("pointercancel", endDrag);

    // 그림에 초점이 있을 때만 방향키로 돌린다
    svg.addEventListener("keydown", (event) => {
      const moves = {
        ArrowLeft: [-STEP, 0],
        ArrowRight: [STEP, 0],
        ArrowUp: [0, 0.15],
        ArrowDown: [0, -0.15],
      };
      const move = moves[event.key];
      if (!move) return;
      event.preventDefault();
      view.yaw += move[0];
      view.pitch = clamp(view.pitch + move[1]);
      draw();
    });

    function draw() {
      if (!scene || !scene.room) return;
      const { room, grades, selected, layers } = scene;
      const size = room.size_cm;
      const project = projector(view, size);
      const faces = [];
      // layers.room이 false면 칸·기물·구역을 그리지 않고 사람만 그린다 (경보 상세의 '자세 보기' 칸).
      // 그래도 칸 크기는 그대로 써서 보는 각도와 크기를 '칸 보기'와 맞춘다
      const showRoom = layers.room !== false;

      // 칸: 바닥, 뒷벽·양쪽 칸막이(반투명), 천장 테두리. 칸 전체(stall) 경보는 벽 색으로 알린다
      if (showRoom) {
        const stallGrade = grades.get("stall") || "";
        const roomFaces = boxFaces({ x_cm: [0, size.x], y_cm: [0, size.y], z_cm: [0, size.z] });
        // 바닥과 줄눈은 항상 가장 먼저 그린다. 큰 면 하나라 깊이 정렬에 맡기면 기물 뒤쪽 절반을 덮는다
        const floor = face(project, roomFaces[0], "floor");
        floor.depth = FLOOR_DEPTH;
        faces.push(floor);
        faces.push(face(project, roomFaces[2], `wall ${stallGrade}`));
        faces.push(face(project, roomFaces[4], `wall side ${stallGrade}`));
        faces.push(face(project, roomFaces[5], `wall side ${stallGrade}`));
        faces.push(face(project, roomFaces[1], "ceiling"));
      }

      if (showRoom && layers.fixtures) {
        const camera = [Math.sin(view.yaw) * Math.cos(view.pitch), Math.cos(view.yaw) * Math.cos(view.pitch), Math.sin(view.pitch)]; // 칸에서 보는 쪽
        const dot = (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
        for (const [id, fixture] of Object.entries(room.fixtures)) {
          for (const part of fixtureMesh(id, fixture)) {
            if (part.normal && dot(part.normal, camera) <= 0) continue; // 등을 돌린 곡면은 그리지 않는다
            const f = face(project, part.points, part.material);
            f.shade = part.shade; // 곡면(변기통)은 면마다 밝기를 달리해 둥글게 보이게 한다
            faces.push(f);
          }
        }
      }
      if (showRoom) {
        // 바닥 줄눈도 공간 좌표로 투영한다.
        const seam = (corners) => Object.assign(face(project, corners, "tile-seam"), { depth: FLOOR_DEPTH - 1 });
        for (let x = 25; x < size.x; x += 25) faces.push(seam([[x, 0, 0.1], [x + 0.3, 0, 0.1], [x + 0.3, size.y, 0.1], [x, size.y, 0.1]]));
        for (let y = 25; y < size.y; y += 25) faces.push(seam([[0, y, 0.1], [size.x, y, 0.1], [size.x, y + 0.3, 0.1], [0, y + 0.3, 0.1]]));

        for (const [zoneId, zone] of Object.entries(room.zones)) {
          if (zoneId === "stall") continue; // 칸 전체는 상자 대신 벽 색으로
          const grade = grades.get(zoneId) || "";
          const isSelected = zoneId === selected;
          if (!grade && !isSelected && !layers.zones) continue;
          const className = `zone ${grade} ${isSelected ? "selected" : ""}`;
          for (const corners of boxFaces(zone)) faces.push(face(project, corners, className));
        }
      }
      // 바닥 줄눈도 공간 좌표로 투영한다.
      const seam = (corners) => Object.assign(face(project, corners, "tile-seam"), { depth: FLOOR_DEPTH - 1 });
      for (let x = 25; x < size.x; x += 25) faces.push(seam([[x, 0, 0.1], [x + 0.3, 0, 0.1], [x + 0.3, size.y, 0.1], [x, size.y, 0.1]]));
      for (let y = 25; y < size.y; y += 25) faces.push(seam([[0, y, 0.1], [size.x, y, 0.1], [size.x, y + 0.3, 0.1], [0, y + 0.3, 0.1]]));

      // 자세 그리기: 기본은 몸통 면(bodyMesh), scene.poseStyle이 "joints"면 관절·뼈 선만 그린다
      const jointStyle = scene.poseStyle === "joints";
      if (pose && pose.frame[1] && !jointStyle) {
        for (const part of bodyMesh(pose.clip, pose.frame, room)) {
          const f = face(project, part.points, part.material);
          f.shade = part.shade;
          faces.push(f);
        }
      }
      faces.sort((a, b) => b.depth - a.depth);
      const nodes = faces.map((f) => {
        const node = svgElement("polygon", { points: f.points, class: `face ${f.className}` });
        if (f.shade !== undefined) {
          const fill = `color-mix(in srgb, var(--stage-text-dim) ${f.shade}%, var(--stage-fixture))`;
          node.style.fill = fill;
          if (f.className.includes("smooth")) node.style.stroke = fill; // 곡면은 면 사이 선을 감춘다
        }
        return node;
      });

      if (pose && pose.frame[1] && jointStyle) nodes.push(...bodyLines(pose.clip, pose.frame, room, project));
      if (showRoom && layers.sensor) nodes.push(...sensorLight(room, size, project)); // 감지 범위는 빛처럼 면 위에 겹쳐 그린다

      // 장비와 이름표는 면 위에 그린다
      for (const [deviceId, device] of (showRoom ? Object.entries(room.devices) : [])) {
        if (!device.position_cm) continue;
        const { x, y, z } = device.position_cm;
        const point = project(x, y, z);
        nodes.push(svgElement("circle", { cx: point.sx, cy: point.sy, r: 6, class: "radar" }));
        nodes.push(label(project(x, y, z + 8), KIND[device.kind] || deviceId, "device-name"));
      }
      const namedZones = (showRoom ? Object.entries(room.zones) : [])
        .filter(([zoneId]) => zoneId !== "stall" && (zoneId === selected || grades.has(zoneId)))
        .map(([zoneId, zone]) => ({ zoneId, zone }));
      for (const { zoneId, zone } of namedZones) {
        // 이름 앞에 등급 코드를 붙인다. 3D 면은 보는 각도에 따라 색이 달라 보이므로
        // 색 외의 단서가 평면도보다 더 필요하다 (배지·평면도와 같은 글자를 쓴다)
        const grade = grades.get(zoneId) || "";
        const name = grade ? `${GRADE[grade].code} ${zone.name}` : zone.name;
        nodes.push(label(project(mid(zone.x_cm), mid(zone.y_cm), zone.z_cm[1]), name, `zone-name ${grade}`));
      }
      if (showRoom && layers.fixtures) {
        for (const fixture of Object.values(room.fixtures)) {
          // 강조한 구역과 겹치는 기물은 이름을 숨겨 구역 이름이 읽히게 한다 (평면도와 같은 규칙)
          // 칸 폭 전체에 걸친 구역(높은 곳, 선반 아래)까지 따지면 기물 이름이 거의 다 사라지므로 작은 구역만 따진다
          const small = ({ zone }) => area(zone) < 0.4 * size.x * size.y;
          if (namedZones.filter(small).some(({ zone }) => overlapsXY(zone, fixture))) continue;
          nodes.push(label(project(mid(fixture.x_cm), mid(fixture.y_cm), fixture.z_cm[1]), fixture.name, "fixture-name"));
        }
      }
      svg.replaceChildren(...nodes);
    }

    return {
      setPose(clip, frame) {
        pose = { clip, frame };
        draw();
      },
      setScene(next) {
        scene = next;
        draw();
      },
      setView(name) {
        [view.yaw, view.pitch] = PRESETS[name];
        draw();
      },
      rotate(direction) {
        view.yaw += direction * STEP;
        draw();
      },
    };
  }

  // 측정된 칸 좌표는 그대로 사용한다. 영상 정렬은 해당 데모 클립에만 적용한다.
  // 서버가 기록한 실시간·경보 클립은 자리 지정이 없어(placement 없음) 아래 기본 배치를 쓴다.
  // 자세 프로그램의 골반 기준 좌표는 몸이 보는 방향까지는 알려주지 않아, 칸 안에서 어느 쪽을
  // 보고 있는지는 이 값으로 고정해 둔 것이다. 실제로 보는 방향과 다르면 이 각도만 바꾸면 된다.
  const LIVE_FACING_YAW_DEG = 180; // 0: 선반(뒷벽) 쪽을 보는 것으로 그림, 180: 문 쪽을 보는 것으로 그림

  function posePoints(clip, frame, room) {
    const [, flat] = frame;
    if (!flat) return [];
    const raw = Array.from({ length: flat.length / 3 }, (_, j) => flat.slice(j * 3, j * 3 + 3));
    if (clip.frame === "stall_cm") return raw;
    const floor = Math.max(...(clip.feet?.length ? clip.feet.map((j) => raw[j][1]) : raw.map((p) => p[1])));
    const placement = clip.placement;
    const fixture = room.fixtures?.[placement?.fixture];
    const feet = ["left_ankle", "right_ankle"].map((name) => clip.joints.indexOf(name));
    if (placement?.basis === "fixture_ankle_midpoint" && fixture && feet.every((j) => j >= 0)) {
      const center = [0, 1, 2].map((axis) => (raw[feet[0]][axis] + raw[feet[1]][axis]) / 2);
      const yaw = placement.yaw_deg * Math.PI / 180;
      const c = Math.cos(yaw), s = Math.sin(yaw);
      const anchorX = mid(fixture.x_cm) + placement.offset_cm.x;
      const anchorY = fixture.y_cm[1] + placement.offset_cm.y;
      return raw.map(([x, y, z]) => {
        const dx = x - center[0], depth = z - center[2];
        return [anchorX + dx * c - depth * s, anchorY + dx * s + depth * c,
          floor - y + placement.ankle_height_cm];
      });
    }
    const yaw = LIVE_FACING_YAW_DEG * Math.PI / 180;
    const c = Math.cos(yaw), s2 = Math.sin(yaw);
    return raw.map(([x, y, z]) => [room.size_cm.x / 2 + (x * c - z * s2), room.size_cm.y * 0.72 + (x * s2 + z * c), floor - y + 4]);
  }

  // 사람 역시 cm 단위 면으로 구성해 기물과 같은 깊이 정렬에 참여한다.
  function bodyMesh(clip, frame, room) {
    const parts = [];
    const confidence = frame[2];
    const pts = posePoints(clip, frame, room);
    const named = (name) => pts[clip.joints.indexOf(name)];
    const add = (a, b) => a.map((v, i) => v + b[i]);
    const sub = (a, b) => a.map((v, i) => v - b[i]);
    const mul = (a, n) => a.map((v) => v * n);
    const unit = (a) => mul(a, 1 / (Math.hypot(...a) || 1));
    const cross = (a, b) => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];
    function surface(points, weak = false) {
      const normal = unit(cross(sub(points[1], points[0]), sub(points[2], points[0])));
      const light = unit([-0.4, -0.6, 1]);
      const shade = 40 + 50 * Math.max(0, normal.reduce((sum, v, i) => sum + v * light[i], 0));
      parts.push({ points, material: `body-surface${weak ? " weak" : ""}`, shade: Math.round(shade) });
    }
    function tube(a, b, ra, rb, weak = false) {
      const axis = unit(sub(b, a));
      const u = unit(cross(axis, Math.abs(axis[2]) < 0.9 ? [0, 0, 1] : [0, 1, 0]));
      const v = unit(cross(axis, u));
      const ring = (p, r) => Array.from({ length: 10 }, (_, i) => {
        const t = i * 2 * Math.PI / 10;
        return add(p, add(mul(u, r * Math.cos(t)), mul(v, r * Math.sin(t))));
      });
      const lower = ring(a, ra), upper = ring(b, rb);
      for (let i = 0; i < 10; i++) surface([lower[i], lower[(i + 1) % 10], upper[(i + 1) % 10], upper[i]], weak);
      surface([...lower].reverse(), weak);
      surface(upper, weak);
    }
    function ellipsoid(center, axes, radii, weak = false) {
      const at = (lat, lon) => add(center, add(mul(axes[0], radii[0] * Math.cos(lat) * Math.cos(lon)),
        add(mul(axes[1], radii[1] * Math.cos(lat) * Math.sin(lon)), mul(axes[2], radii[2] * Math.sin(lat)))));
      for (let j = 0; j < 6; j++) for (let i = 0; i < 10; i++) {
        const a = -Math.PI / 2 + j * Math.PI / 6, b = a + Math.PI / 6;
        const c = i * Math.PI / 5, d = c + Math.PI / 5;
        surface([at(a, c), at(a, d), at(b, d), at(b, c)], weak);
      }
    }
    const standard = [[1, 0, 0], [0, 1, 0], [0, 0, 1]];
    const ls = named("left_shoulder"), rs = named("right_shoulder");
    const lh = named("left_hip"), rh = named("right_hip");
    if (ls && rs && lh && rh) {
      const shoulders = mul(add(ls, rs), 0.5), hips = mul(add(lh, rh), 0.5);
      const up = unit(sub(shoulders, hips)), across = unit(sub(rs, ls));
      const forward = unit(cross(up, across));
      const basis = [unit(cross(forward, up)), forward, up];
      ellipsoid(mul(add(shoulders, hips), 0.5), basis,
        [Math.hypot(...sub(ls, rs)) * 0.48, 9, Math.hypot(...sub(shoulders, hips)) * 0.62]);
      // 12관절에 없는 머리는 몸통 축으로 만든 도식이다. 측정 관절을 추가하지 않는다.
      if (clip.display_head === "torso-derived" || clip.head) {
        const neck = add(shoulders, mul(up, 7));
        tube(shoulders, neck, 4.2, 3.5);
        ellipsoid(add(neck, mul(up, 9)), basis, [7.5, 8, 10]);
      }
    }
    const limbPairs = [
      ["shoulder", "elbow", 4.5, 3.2], ["elbow", "wrist", 3.2, 2.3],
      ["hip", "knee", 6.5, 4.2], ["knee", "ankle", 4.2, 2.7],
    ];
    for (const side of ["left", "right"]) {
      for (const [a, b, ra, rb] of limbPairs) {
        const ai = clip.joints.indexOf(`${side}_${a}`), bi = clip.joints.indexOf(`${side}_${b}`);
        if (ai < 0 || bi < 0) continue;
        const weak = confidence && (confidence[ai] !== "1" || confidence[bi] !== "1");
        tube(pts[ai], pts[bi], ra, rb, weak);
        ellipsoid(pts[bi], standard, [rb, rb, rb], weak);
      }
    }
    return parts;
  }

  // 관절 좌표 형식: 뼈는 선, 관절은 점으로만 그린다.
  // 위 bodyMesh(몸통 면)는 지우지 않고 그대로 둔다 - scene.poseStyle로 어느 쪽을 쓸지 고른다.
  // 머리는 측정 관절이 아니다. 어디가 위쪽인지 알아보라고 몸통 축 위에 임의로 달아 둔 것이다
  // (치수는 bodyMesh와 같게 맞췄다). 실제로 잰 위치가 아니므로 머리에는 관절 점을 찍지 않는다.
  const NECK_CM = 6;     // 어깨 가운데 → 목
  const HEAD_UP_CM = 10; // 목 → 머리 중심
  const HEAD_R_CM = 8;   // 머리 반지름 (사람 머리 폭의 절반쯤)
  const NAME_BONES = [
    ["left_shoulder", "right_shoulder"], ["left_hip", "right_hip"],
    ["left_shoulder", "left_hip"], ["right_shoulder", "right_hip"],
    ["left_shoulder", "left_elbow"], ["left_elbow", "left_wrist"],
    ["right_shoulder", "right_elbow"], ["right_elbow", "right_wrist"],
    ["left_hip", "left_knee"], ["left_knee", "left_ankle"],
    ["right_hip", "right_knee"], ["right_knee", "right_ankle"],
  ];

  function bodyLines(clip, frame, room, project) {
    const raw = posePoints(clip, frame, room); // cm 좌표 (머리 위치를 몸통 축으로 계산할 때 쓴다)
    if (!raw.length) return [];
    const pts = raw.map(([x, y, z]) => project(x, y, z));
    const confidence = frame[2];
    const sure = (i) => !confidence || confidence[i] === "1";
    // 클립이 뼈 목록을 주면 그대로 쓰고, 없으면 관절 이름으로 짝을 만든다
    const bones = clip.bones || NAME_BONES
      .map(([a, b]) => [clip.joints.indexOf(a), clip.joints.indexOf(b)])
      .filter(([a, b]) => a >= 0 && b >= 0);
    const nodes = [];
    for (const [a, b] of bones) {
      if (!pts[a] || !pts[b]) continue;
      nodes.push(svgElement("line", {
        x1: pts[a].sx.toFixed(1), y1: pts[a].sy.toFixed(1),
        x2: pts[b].sx.toFixed(1), y2: pts[b].sy.toFixed(1),
        class: `pose-bone${sure(a) && sure(b) ? "" : " weak"}`,
      }));
    }
    // 머리: 어깨 가운데에서 몸통 축(엉덩이 → 어깨)을 따라 목 NECK_CM, 그 위 HEAD_UP_CM에 중심
    const at = (name) => raw[clip.joints.indexOf(name)];
    const mid3 = (a, b) => a.map((v, i) => (v + b[i]) / 2);
    const ls = at("left_shoulder"), rs = at("right_shoulder");
    const lh = at("left_hip"), rh = at("right_hip");
    if (ls && rs && lh && rh) {
      const shoulders = mid3(ls, rs), hips = mid3(lh, rh);
      const unit3 = (v) => { const n = Math.hypot(...v) || 1; return v.map((x) => x / n); };
      const up = unit3(shoulders.map((v, i) => v - hips[i]));
      const across = unit3(rs.map((v, i) => v - ls[i]));
      const move = (from, dir, cm) => from.map((v, i) => v + dir[i] * cm);
      const neck = move(shoulders, up, NECK_CM);
      const center = move(neck, up, HEAD_UP_CM);
      const p = ([x, y, z]) => project(x, y, z);
      const pShoulders = p(shoulders), pNeck = p(neck), pCenter = p(center);
      nodes.push(svgElement("line", {
        x1: pShoulders.sx.toFixed(1), y1: pShoulders.sy.toFixed(1),
        x2: pNeck.sx.toFixed(1), y2: pNeck.sy.toFixed(1), class: "pose-bone",
      }));
      // 반지름도 같이 투영해 몸과 같은 비율로 커지고 작아지게 한다. 몸통 축과 어깨 축 둘을 재서
      // 큰 쪽을 쓴다 (한 축이 화면과 나란하면 짧게 투영돼 머리가 납작해 보인다)
      const span = (dir) => {
        const q = p(move(center, dir, HEAD_R_CM));
        return Math.hypot(q.sx - pCenter.sx, q.sy - pCenter.sy);
      };
      const r = Math.max(span(up), span(across)) || 8;
      nodes.push(svgElement("circle", {
        cx: pCenter.sx.toFixed(1), cy: pCenter.sy.toFixed(1), r: r.toFixed(1), class: "pose-head",
      }));
    }

    const hands = new Set(clip.hands || []);
    pts.forEach((p, i) => {
      nodes.push(svgElement("circle", {
        cx: p.sx.toFixed(1), cy: p.sy.toFixed(1), r: hands.has(i) ? 5 : 3.5,
        class: hands.has(i) ? "pose-hand" : "pose-joint",
      }));
    });
    return nodes;
  }

  // 세부 모양은 각 기물의 실측 경계 안에서 정규화해 만든다.
  function fixtureMesh(id, bounds) {
    const parts = [];
    const at = ([x, y, z]) => [bounds.x_cm[0] + x * (bounds.x_cm[1] - bounds.x_cm[0]),
      bounds.y_cm[0] + y * (bounds.y_cm[1] - bounds.y_cm[0]),
      bounds.z_cm[0] + z * (bounds.z_cm[1] - bounds.z_cm[0])];
    const polygon = (points, material = "ceramic") => parts.push({ points: points.map(at), material });
    const box = (x, y, z, material) => boxFaces({ x_cm: x, y_cm: y, z_cm: z }).forEach((p) => polygon(p, material));
    const ring = (cx, cy, rx, ry, z) => Array.from({ length: 32 }, (_, i) => {
      const t = i * Math.PI / 16;
      return [cx + rx * Math.cos(t), cy + ry * Math.sin(t), z];
    });
    const bridge = (a, b, material) => a.forEach((p, i) => polygon([p, a[(i + 1) % a.length], b[(i + 1) % b.length], b[i]], material));
    if (id === "toilet") {
      // 뒤쪽 물탱크 + 앞쪽 변기통(받침, 둥근 몸통, 좌석 둘레, 물)
      const light = [-0.4, -0.6, 1];
      const norm = (v) => v.map((n) => n / (Math.hypot(...v) || 1));
      const sub3 = (p, q) => p.map((n, i) => n - q[i]);
      const cross3 = (p, q) => [p[1] * q[2] - p[2] * q[1], p[2] * q[0] - p[0] * q[2], p[0] * q[1] - p[1] * q[0]];
      // 큰 면 하나로 두면 깊이 정렬이 어긋나 변기통을 가리므로 잘게 나눠, 면별 밝기로 칠한다
      const tank = (x, y, z) => {
        const l = [-0.4, -0.6, 1].map((v) => v / Math.hypot(-0.4, -0.6, 1));
        const lerp = (a, b, t) => a.map((v, k) => v + (b[k] - v) * t);
        const faces = boxFaces({ x_cm: x, y_cm: y, z_cm: z });
        const center = [(x[0] + x[1]) / 2, (y[0] + y[1]) / 2, (z[0] + z[1]) / 2];
        for (const corners of faces) {
          const [p0, p1, p2, p3] = corners.map(at);
          let n = norm(cross3(sub3(p1, p0), sub3(p3, p0)));
          const mid = lerp(p0, p2, 0.5), c = at(center);
          if (n[0] * (mid[0] - c[0]) + n[1] * (mid[1] - c[1]) + n[2] * (mid[2] - c[2]) < 0) n = n.map((v) => -v);
          const shade = Math.round(40 + 50 * Math.max(0, n[0] * l[0] + n[1] * l[1] + n[2] * l[2]));
          const q = (u, v) => lerp(lerp(p0, p1, u), lerp(p3, p2, u), v);
          for (let i = 0; i < 4; i++) for (let j = 0; j < 4; j++) {
            parts.push({ points: [q(i / 4, j / 4), q((i + 1) / 4, j / 4), q((i + 1) / 4, (j + 1) / 4), q(i / 4, (j + 1) / 4)], material: "ceramic smooth", shade });
          }
        }
      };
      tank([0.06, 0.94], [0.02, 0.22], [0.3, 1.6]); // 물통은 변기 경계(높이 32cm) 위로 약 50cm까지 올라온다
      tank([0.03, 0.97], [0, 0.24], [1.6, 1.75]);
      const at3 = ([x, y, z]) => at([x, y, z]);
      const axis = at([0.5, 0.63, 0.5]);
      // 곡면: 축에서 바깥(또는 inward면 안쪽)을 보는 방향으로 밝기를 정한다
      const wall = (a, b, material, inward = false) => a.forEach((p, i) => {
        const points = [p, a[(i + 1) % a.length], b[(i + 1) % b.length], b[i]].map(at3);
        let n = norm(cross3(sub3(points[1], points[0]), sub3(points[3], points[0])));
        const mid = [0, 1, 2].map((k) => (points[0][k] + points[2][k]) / 2);
        const out = [mid[0] - axis[0], mid[1] - axis[1], 0];
        if (n[0] * out[0] + n[1] * out[1] < 0) n = n.map((v) => -v);
        if (Math.abs(n[2]) > 0.9) n = [0, 0, 1]; // 좌석 둘레처럼 평평한 면은 위를 본다
        else if (inward) n = n.map((v) => -v);
        const l = norm(light);
        const shade = Math.round(45 + 50 * Math.max(0, n[0] * l[0] + n[1] * l[1] + n[2] * l[2]));
        parts.push({ points, material, shade, normal: n });
      });
      const profile = [
        [0.2, 0.18, 0.02], [0.23, 0.21, 0.2], [0.3, 0.27, 0.45], [0.4, 0.32, 0.65], [0.46, 0.35, 0.8], [0.48, 0.37, 0.88],
      ];
      const rings = profile.map(([rx, ry, z]) => ring(0.5, 0.63, rx, ry, z));
      for (let i = 0; i < rings.length - 1; i++) wall(rings[i], rings[i + 1], "ceramic smooth");
      wall(ring(0.5, 0.63, 0.48, 0.37, 0.88), ring(0.5, 0.63, 0.33, 0.26, 0.88), "ceramic-top smooth"); // 좌석 둘레
      const inner = [[0.33, 0.26, 0.88], [0.3, 0.23, 0.78], [0.26, 0.19, 0.67]].map(([rx, ry, z]) => ring(0.5, 0.63, rx, ry, z));
      for (let i = 0; i < inner.length - 1; i++) wall(inner[i], inner[i + 1], "basin smooth", true);
      parts.push({ points: ring(0.5, 0.63, 0.26, 0.19, 0.67).map(at), material: "water", normal: [0, 0, 1] });
    } else if (id === "dispenser") {
      box([0, 0.92], [0, 1], [0, 1], "metal");
      box([0.92, 1], [0.04, 0.96], [0.06, 0.96], "ceramic");
      box([1, 1], [0.2, 0.8], [0.08, 0.17], "inset");
      box([1, 1], [0.34, 0.66], [0, 0.1], "ceramic-top");
    } else if (id === "sanitary_box") {
      box([0.08, 1], [0, 1], [0, 0.92], "metal");
      box([0, 1], [0, 1], [0.92, 1], "ceramic-top");
      box([0.08, 0.08], [0.15, 0.85], [0.73, 0.82], "inset");
    } else if (id === "vent") {
      box([0, 1], [0, 1], [0, 1], "metal");
      for (let y = 0.1; y < 0.95; y += 0.13) box([0.12, 0.88], [y, y + 0.045], [0, 0], "inset");
    } else if (id === "door") {
      box([0, 1], [0, 1], [0, 1], "door-panel");
      box([0.07, 0.1], [0, 0], [0.47, 0.56], "metal");
      box([0.07, 0.25], [0, 0], [0.5, 0.52], "ceramic-top");
      for (const z of [0.15, 0.8]) box([0.94, 1], [0, 0], [z, z + 0.06], "metal");
    } else {
      box([0, 1], [0, 1], [0, 1], "metal");
    }
    return parts;
  }

  // 행동 감지 센서가 비추는 범위. 위치는 설정(config/rafi.yaml), 기울기 41.72°는 실측(config/radar/stall_1111.json),
  // 시야각은 기록이 없어 가정값이다. 서버가 장비에 pitch_deg·hfov_deg·vfov_deg를 보내면 그 값을 쓴다.
  const SENSOR_VIEW = { pitch_deg: 41.72, hfov_deg: 120, vfov_deg: 60 };

  function sensorLight(room, size, project) {
    const device = Object.values(room.devices || {}).find((d) => d.kind === "radar" && d.position_cm);
    if (!device) return [];
    const { x, y, z } = device.position_cm;
    const origin = [x, y, z];
    const { pitch_deg, hfov_deg, vfov_deg } = { ...SENSOR_VIEW, ...Object.fromEntries(
      ["pitch_deg", "hfov_deg", "vfov_deg"].filter((k) => typeof device[k] === "number").map((k) => [k, device[k]])) };
    const pitch = pitch_deg * Math.PI / 180;
    // 센서는 뒷벽 쪽에 달려 문 쪽(+y)을 바라보고, pitch만큼 아래로 기울어 있다
    const forward = [0, Math.cos(pitch), -Math.sin(pitch)], right = [1, 0, 0], up = [0, Math.sin(pitch), Math.cos(pitch)];
    const dims = [size.x, size.y, size.z];
    const hit = (az, el) => {
      const t = Math.tan(az * Math.PI / 180), u = Math.tan(el * Math.PI / 180);
      const dir = [0, 1, 2].map((k) => forward[k] + right[k] * t + up[k] * u);
      let best = Infinity, face = "";
      for (let k = 0; k < 3; k++) {
        if (Math.abs(dir[k]) < 1e-9) continue;
        const side = dir[k] > 0 ? 1 : 0;
        const distance = ((side ? dims[k] : 0) - origin[k]) / dir[k];
        if (distance > 1e-6 && distance < best) { best = distance; face = `${k}${side}`; }
      }
      return { point: [0, 1, 2].map((k) => origin[k] + dir[k] * best), face, distance: best * Math.hypot(...dir) };
    };
    const nodes = [];
    const polygon = (points, className, opacity) => {
      const node = svgElement("polygon", {
        points: points.map((p) => { const q = project(...p); return `${q.sx.toFixed(1)},${q.sy.toFixed(1)}`; }).join(" "),
        class: className,
      });
      if (opacity !== undefined) node.style.fillOpacity = opacity.toFixed(3);
      nodes.push(node);
    };
    const NA = 60, NE = 40, MAX_DISTANCE = 320;
    const az = (i) => -hfov_deg / 2 + hfov_deg * i / NA, el = (j) => -vfov_deg / 2 + vfov_deg * j / NE;
    const grid = Array.from({ length: NA + 1 }, (_, i) => Array.from({ length: NE + 1 }, (_, j) => hit(az(i), el(j))));
    // 깔끔하게: 범위 테두리 안쪽을 옅게 한 겹만 칠하고, 센서에서 네 모서리로 가는 선만 긋는다
    const rim = [];
    for (let i = 0; i <= NA; i++) rim.push(grid[i][0]);
    for (let j = 1; j <= NE; j++) rim.push(grid[NA][j]);
    for (let i = NA - 1; i >= 0; i--) rim.push(grid[i][NE]);
    for (let j = NE - 1; j > 0; j--) rim.push(grid[0][j]);
    const toPoints = (list) => list.map((p) => { const q = project(...p); return `${q.sx.toFixed(1)},${q.sy.toFixed(1)}`; }).join(" ");
    // 범위 전체(센서에서 면까지의 부피)를 한 겹으로 칠한다: 화면에 비친 바깥 윤곽만 하나의 다각형으로 그린다
    const screen = [origin, ...grid.flat().map((q) => q.point)].map((p) => project(...p)).map((q) => [q.sx, q.sy]);
    screen.sort((p, q) => p[0] - q[0] || p[1] - q[1]);
    const turn = (o, p, q) => (p[0] - o[0]) * (q[1] - o[1]) - (p[1] - o[1]) * (q[0] - o[0]);
    const half = (list) => { const h = []; for (const p of list) { while (h.length > 1 && turn(h.at(-2), h.at(-1), p) <= 0) h.pop(); h.push(p); } h.pop(); return h; };
    const hull = [...half(screen), ...half([...screen].reverse())];
    const fill = svgElement("polygon", { points: hull.map((p) => `${p[0].toFixed(1)},${p[1].toFixed(1)}`).join(" "), class: "sensor-lit" });
    fill.style.fillOpacity = "0.12";
    nodes.push(fill);
    for (const corner of [grid[0][0], grid[NA][0], grid[NA][NE], grid[0][NE]]) {
      nodes.push(svgElement("polygon", { points: toPoints([origin, corner.point]), class: "sensor-ray" }));
    }

    return nodes;
  }

  // 어느 각도에서 보든 칸이 그림을 꽉 채우도록 칸 모서리 8개가 들어가게 맞춘다
  function projector(view, size) {
    const cy = Math.cos(view.yaw);
    const sy = Math.sin(view.yaw);
    const cp = Math.cos(view.pitch);
    const sp = Math.sin(view.pitch);
    const raw = (x, y, z) => {
      const dx = x - size.x / 2;
      const dy = y - size.y / 2;
      const dz = z - size.z / 2;
      const xr = dx * cy - dy * sy;
      const yr = dx * sy + dy * cy;
      return { u: xr, v: -dz * cp + yr * sp, depth: -(yr * cp + dz * sp) }; // depth: 클수록 멀다
    };

    const corners = [];
    for (const x of [0, size.x]) for (const y of [0, size.y]) for (const z of [0, size.z]) corners.push(raw(x, y, z));
    const us = corners.map((c) => c.u);
    const vs = corners.map((c) => c.v);
    const [u0, u1, v0, v1] = [Math.min(...us), Math.max(...us), Math.min(...vs), Math.max(...vs)];
    const scale = Math.min((VIEW_W - MARGIN * 2) / (u1 - u0), (VIEW_H - MARGIN * 2) / (v1 - v0));
    const offsetX = VIEW_W / 2 - ((u0 + u1) / 2) * scale;
    const offsetY = VIEW_H / 2 - ((v0 + v1) / 2) * scale;

    return (x, y, z) => {
      const p = raw(x, y, z);
      return { sx: offsetX + p.u * scale, sy: offsetY + p.v * scale, depth: p.depth };
    };
  }

  // 두께가 0인 축이 있으면(선반, 문, 환풍구 등) 면 하나만 돌려준다
  function boxFaces(area) {
    const [x0, x1] = area.x_cm;
    const [y0, y1] = area.y_cm;
    const [z0, z1] = area.z_cm;
    if (z0 === z1) return [[[x0, y0, z0], [x1, y0, z0], [x1, y1, z0], [x0, y1, z0]]];
    if (y0 === y1) return [[[x0, y0, z0], [x1, y0, z0], [x1, y0, z1], [x0, y0, z1]]];
    if (x0 === x1) return [[[x0, y0, z0], [x0, y1, z0], [x0, y1, z1], [x0, y0, z1]]];
    return [
      [[x0, y0, z0], [x1, y0, z0], [x1, y1, z0], [x0, y1, z0]], // 바닥 쪽
      [[x0, y0, z1], [x1, y0, z1], [x1, y1, z1], [x0, y1, z1]], // 위쪽
      [[x0, y0, z0], [x1, y0, z0], [x1, y0, z1], [x0, y0, z1]], // 뒷벽 쪽
      [[x0, y1, z0], [x1, y1, z0], [x1, y1, z1], [x0, y1, z1]], // 문 쪽
      [[x0, y0, z0], [x0, y1, z0], [x0, y1, z1], [x0, y0, z1]], // 좌측 칸막이 쪽
      [[x1, y0, z0], [x1, y1, z0], [x1, y1, z1], [x1, y0, z1]], // 우측 칸막이 쪽
    ];
  }

  function face(project, corners, className) {
    let depth = 0;
    const points = corners.map(([x, y, z]) => {
      const p = project(x, y, z);
      depth += p.depth;
      return `${p.sx.toFixed(1)},${p.sy.toFixed(1)}`;
    });
    return { points: points.join(" "), depth: depth / corners.length, className };
  }

  function label(point, content, className) {
    const node = svgElement("text", { x: point.sx.toFixed(1), y: (point.sy - 6).toFixed(1), class: className });
    node.textContent = content;
    return node;
  }

  function area(zone) {
    return (zone.x_cm[1] - zone.x_cm[0]) * (zone.y_cm[1] - zone.y_cm[0]);
  }

  function overlapsXY(a, b) {
    return (
      a.x_cm[0] < b.x_cm[1] && b.x_cm[0] < a.x_cm[1] &&
      a.y_cm[0] < b.y_cm[1] && b.y_cm[0] < a.y_cm[1]
    );
  }

  function mid([a, b]) {
    return (a + b) / 2;
  }

  function clamp(pitch) {
    return Math.max(MIN_PITCH, Math.min(MAX_PITCH, pitch));
  }

  RaFi.room3d = { create, posePoints };
})((window.RaFi = window.RaFi || {}));
