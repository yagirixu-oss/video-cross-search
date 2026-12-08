import test from "node:test";
import assert from "node:assert/strict";
import { searchPolicy, UsageController } from "../desktop/usage.js";

const blocked = { status: "blocked", reason: "local_daily_limit", blocked_until: "2026-12-09T08:00:00Z" };
const usage = { youtube_search: blocked, niconico_search: { status: "available" } };

test("YouTubeだけ停止し、両サイトの選択条件を保ったままニコニコを案内する", () => {
  assert.equal(searchPolicy(usage, "youtube").disabled, true);
  assert.equal(searchPolicy(usage, "niconico").disabled, false);
  assert.equal(searchPolicy(usage, "all").label, "ニコニコで検索");
  assert.equal(searchPolicy({ ...usage, niconico_search: blocked }, "all").disabled, true);
});

test("停止中もバッファは表示でき、外部要求だけが必要になったら続きも無効にする", () => {
  const result = { sources: { youtube: { selected: true, has_more: true, buffered_count: 38 } } };
  assert.equal(searchPolicy(usage, "youtube", result).moreDisabled, false);
  result.sources.youtube.buffered_count = 0;
  assert.equal(searchPolicy(usage, "youtube", result).moreDisabled, true);
  result.sources.niconico = { selected: true, has_more: true };
  assert.equal(searchPolicy(usage, "all", result).moreDisabled, false);
});

test("未確認を残量ゼロと扱わず、復旧後も元の続きから再試行できる", () => {
  const result = { sources: { youtube: { selected: true, status: "error", has_more: true } } };
  assert.equal(searchPolicy(usage, "youtube", result).retryDisabled, true);
  assert.equal(searchPolicy(null, "youtube", result).retryDisabled, false);
  assert.equal(searchPolicy({ youtube_search: { status: "available" } }, "youtube", result).retryDisabled, false);
});

test("残量の同期はカード・続き・検索条件を再描画しない", () => {
  const nodes = new Map();
  for (const id of ["usage-summary", "usage-counts", "usage-sites", "search-submit", "search-limit", "search-more", "search-retry", "search-continuation"]) {
    nodes.set("#" + id, { textContent: "", dataset: {}, disabled: false });
  }
  const target = { value: "all" };
  nodes.set('#search-form select[name="target"]', target);
  const previous = global.document;
  global.document = { querySelector: selector => {
    assert.ok(nodes.has(selector), "一覧やフォームを操作しようとした: " + selector);
    return nodes.get(selector);
  } };
  try {
    const result = { next_cursor: "page-3", videos: Array.from({ length: 24 }, (_, i) => i),
      sources: { youtube: { selected: true, has_more: true, buffered_count: 12 } } };
    const controller = new UsageController(() => result);
    controller.data = { ...usage, youtube_search: { ...blocked, used: 100, limit: 100, home_used: 10, home_limit: 20 } };
    controller.render();
    assert.equal(result.videos.length, 24);
    assert.equal(result.next_cursor, "page-3");
    assert.equal(target.value, "all");
    assert.equal(nodes.get("#search-submit").textContent, "ニコニコで検索");
    assert.equal(nodes.get("#search-more").disabled, false);
  } finally { global.document = previous; }
});
