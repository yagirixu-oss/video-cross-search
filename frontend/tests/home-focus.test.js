import test from "node:test";
import assert from "node:assert/strict";
import { synchronizeHomeFocus } from "../desktop/home-focus.js";

function displayedHome() {
  return {
    initialized: true, view: "home", settings: {},
    home: { generation: 2, home_reset_generation: 0, next_page: "page-3" }
  };
}

for (const action of ["10秒の視聴記録", "元サイトを開いた記録", "いいね・保存の追加"]) {
  test(action + "の後に戻っても追加済み24本・続き・スクロールを保つ", async () => {
    const state = displayedHome();
    const original = state.home;
    let cards = Array.from({ length: 24 }, (_, index) => index + 1);
    let scroll = 1600;
    await synchronizeHomeFocus(state,
      async () => ({ settings: { record_open: true }, generation: 3, home_reset_generation: 0 }),
      async () => { cards = cards.slice(0, 12); scroll = 0; });
    assert.equal(cards.length, 24);
    assert.equal(scroll, 1600);
    assert.equal(state.home, original);
    assert.equal(state.home.next_page, "page-3");
    assert.equal(state.settings.record_open, true);
  });
}

test("履歴削除・反映設定変更後は古い推薦を更新する", async () => {
  const state = displayedHome();
  let refreshed = 0;
  await synchronizeHomeFocus(state,
    async () => ({ settings: { recommendations: false }, generation: 3, home_reset_generation: 1 }),
    async () => { refreshed += 1; });
  assert.equal(refreshed, 1);
  assert.equal(state.settings.recommendations, false);
});

for (const [label, change] of [
  ["検索へ移動", state => { state.view = "search"; }],
  ["さらに表示", state => { state.home = { ...state.home, next_page: "page-4" }; }],
  ["アプリ終了", state => { state.initialized = false; }]
]) {
  test("確認の応答待ちに" + label + "した場合は古い結果で画面を戻さない", async () => {
    const state = displayedHome();
    let finish;
    const pending = new Promise(resolve => { finish = resolve; });
    let refreshed = false;
    const checking = synchronizeHomeFocus(state, () => pending, async () => { refreshed = true; });
    change(state);
    finish({ settings: { recommendations: false }, home_reset_generation: 1 });
    await checking;
    assert.equal(refreshed, false);
    assert.deepEqual(state.settings, {});
  });
}

test("検索結果へ戻った場合はホームの取得を始めない", async () => {
  const state = displayedHome();
  state.view = "search";
  await synchronizeHomeFocus(state,
    async () => assert.fail("検索画面でホームを確認した"),
    async () => assert.fail("ホームを再取得した"));
});
