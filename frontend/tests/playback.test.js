import test from "node:test";
import assert from "node:assert/strict";
import { watchedInterval } from "../desktop/player.js";

const previous = { tick: 1000, position: 10, playing: true, visible: true };
const current = { tick: 2000, position: 11, playing: true, visible: true };

test("10秒の実再生を積み上げる", () => {
  let total = 0;
  for (let index = 0; index < 10; index += 1) total += watchedInterval(previous, current);
  assert.equal(total, 10);
});

for (const [label, changes] of [
  ["停止", { playing: false }], ["非表示", { visible: false }],
  ["先へシーク", { position: 30 }], ["戻るシーク", { position: 1 }],
  ["バッファ待ち", { position: 10 }], ["スリープ復帰", { tick: 20000 }]
]) {
  test(label + "を再生時間へ加えない", () => {
    assert.equal(watchedInterval(previous, { ...current, ...changes }), 0);
  });
}

test("タブへ戻った直後の非表示区間を加えない", () => {
  assert.equal(watchedInterval({ ...previous, visible: false }, current), 0);
  assert.equal(watchedInterval({ ...previous, playing: false }, current), 0);
});

test("倍速でも実際に経過した時間を超えない", () => {
  assert.equal(watchedInterval(previous, { ...current, position: 12 }), 1);
});
