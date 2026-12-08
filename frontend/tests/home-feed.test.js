import test from "node:test";
import assert from "node:assert/strict";
import { HomeFeedController } from "../desktop/home-feed.js";

function setup() {
  const nodes = Object.fromEntries(["grid", "more", "refresh", "status"].map(name => ["home-" + name,
    { dataset: {}, childElementCount: 0, items: [], replaceChildren() { this.items = []; this.childElementCount = 0; } }]));
  const original = { document: global.document, fetch: global.fetch };
  global.document = { getElementById: name => nodes[name] };
  const cards = { render(node, items, { append }) {
    node.items = append ? node.items.concat(items) : [...items]; node.childElementCount = node.items.length;
  } };
  const feed = new HomeFeedController("popular", "home", cards, () => true,
    () => ({ target: "all", genre: "all" }), () => {}, () => {});
  const data = (offset = 0, extra = {}) => ({ state: "ready", batch_id: "original", refresh_due: false,
    items: Array.from({ length: 12 }, (_, i) => i + offset), next_page: "page-" + (offset + 12), ...extra });
  const responses = [];
  const calls = [];
  global.fetch = async (url, options) => {
    calls.push([url, options.method || "GET"]);
    const value = await responses.shift()();
    return { ok: true, status: 200, json: async () => value };
  };
  return { nodes, feed, data, calls, responses, restore: () => Object.assign(global, original) };
}

for (const failure of ["network", "provider"]) {
  test("手動更新の" + failure + "失敗でも24本と続きは残る", async () => {
    const env = setup();
    try {
      env.responses.push(() => env.data(), () => env.data(12));
      await env.feed.load(); await env.feed.load({ more: true });
      const original = [...env.nodes["home-grid"].items];
      let finish;
      env.responses.push(() => new Promise((resolve, reject) => {
        finish = () => failure === "network" ? reject(new TypeError("offline")) : resolve(env.data(0, { preserve_listing: true }));
      }));
      const pending = env.feed.load({ manual: true });
      assert.equal(env.calls.at(-1)[1], "POST");
      assert.deepEqual(env.nodes["home-grid"].items, original);
      finish();
      if (failure === "network") await assert.rejects(pending); else await pending;
      assert.deepEqual(env.nodes["home-grid"].items, original);
      assert.equal(env.feed.data.next_page, "page-24");
    } finally { env.restore(); }
  });
}

test("自動的な候補更新とGETの再取得では24本のまま、手動成功だけ新しい12本へ切り替わる", async () => {
  const env = setup();
  try {
    env.responses.push(() => env.data(), () => env.data(12));
    await env.feed.load(); await env.feed.load({ more: true });
    const original = [...env.nodes["home-grid"].items];
    env.responses.push(() => env.data(0, { refresh_due: true }), () => env.data(0, { preserve_listing: true }));
    await env.feed.load();
    assert.deepEqual(env.nodes["home-grid"].items, original);
    assert.equal(env.feed.data.next_page, "page-24");
    env.responses.push(() => env.data(30, { batch_id: "new" }));
    await env.feed.load({ manual: true });
    assert.deepEqual(env.nodes["home-grid"].items, env.data(30).items);
    assert.equal(env.nodes["home-grid"].childElementCount, 12);
  } finally { env.restore(); }
});

test("入れ替え待ちに別の表示を要求した場合、古い応答は採用しない", async () => {
  const env = setup();
  try {
    env.responses.push(() => env.data()); await env.feed.load();
    let finish;
    env.responses.push(() => new Promise(resolve => { finish = resolve; }));
    const pending = env.feed.load({ manual: true });
    env.feed.cancel();
    finish(env.data(30, { batch_id: "stale" }));
    await pending;
    assert.equal(env.feed.data.batch_id, "original");
  } finally { env.restore(); }
});

test("履歴削除等で無効化されたページは、同じ人気バッチでも新しい続きへ更新する", async () => {
  const env = setup();
  try {
    env.responses.push(() => env.data(0, { home_reset_generation: 0 }), () => env.data(12, { home_reset_generation: 0 }));
    await env.feed.load(); await env.feed.load({ more: true });
    env.responses.push(() => env.data(0, { home_reset_generation: 1, next_page: "valid-new-page" }));
    await env.feed.load({ auto: false });
    assert.equal(env.feed.data.home_reset_generation, 1);
    assert.equal(env.feed.data.next_page, "valid-new-page");
  } finally { env.restore(); }
});
