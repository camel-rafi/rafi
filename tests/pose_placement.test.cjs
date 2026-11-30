const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const root = path.resolve(__dirname, '..');
const context = { window: { RaFi: { dom: {} } } };
vm.runInNewContext(fs.readFileSync(path.join(root, 'src/rafi/dashboard/static/js/views/room3d.js'), 'utf8'), context);
const place = context.window.RaFi.room3d.posePoints;
const clip = JSON.parse(fs.readFileSync(path.join(root, 'src/rafi/dashboard/static/demo/pose/radar-20261116-152502.json')));
const room = { size_cm: { x: 97, y: 137.5, z: 228 }, fixtures: { toilet: { x_cm: [32.5, 64.5], y_cm: [0, 77], z_cm: [0, 32] } } };
const near = (a, b) => assert.ok(Math.abs(a - b) < 1e-8, `${a} != ${b}`);
test('every available frame has feet anchored to the toilet, without scaling joint distances', () => {
  for (const frame of clip.frames) {
    const points = place(clip, frame, room);
    if (!frame[1]) { assert.equal(points.length, 0); continue; }
    near((points[10][0] + points[11][0]) / 2, 48.5 + clip.placement.offset_cm.x);
    near((points[10][1] + points[11][1]) / 2, 77 + clip.placement.offset_cm.y);
    near(Math.min(points[10][2], points[11][2]), clip.placement.ankle_height_cm);
    for (const [a, b] of clip.bones) {
      near(Math.hypot(...points[a].map((v, i) => v - points[b][i])),
        Math.hypot(...[0, 1, 2].map(i => frame[1][a * 3 + i] - frame[1][b * 3 + i])));
    }
  }
});
test('fixture relocation moves the body equally, absolute stall coordinates bypass demo alignment', () => {
  const frame = clip.frames.find(f => f[1]);
  const moved = { ...room, fixtures: { toilet: { x_cm: [42.5, 74.5], y_cm: [20, 97], z_cm: [0, 32] } } };
  const a = place(clip, frame, room), b = place(clip, frame, moved);
  a.forEach((p, i) => { near(b[i][0] - p[0], 10); near(b[i][1] - p[1], 20); });
  const absolute = place({ ...clip, frame: 'stall_cm' }, frame, room);
  absolute.forEach((p, j) => p.forEach((v, i) => near(v, frame[1][j * 3 + i])));
});
test('forward bend is towards the door rather than the rear wall', () => {
  const frame = clip.frames.find(f => f[0] >= 4000 && f[1]);
  const points = place(clip, frame, room);
  assert.ok((points[0][1] + points[1][1]) / 2 > (points[6][1] + points[7][1]) / 2);
});
