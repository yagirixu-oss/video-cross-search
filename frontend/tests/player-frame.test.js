import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { runInNewContext } from "node:vm";
import { PlayerAdapter } from "../desktop/player-adapter.js";
import { PlayerController } from "../desktop/player.js";

const script = readFileSync(new URL("../desktop/player-frame.js", import.meta.url), "utf8");
const channel = "12345678-1234-1234-1234-123456789abc";

function loadFrame(platform, id, restore = {}) {
  const location = {
    protocol: "http:", port: "8000", origin: "http://localhost:8000",
    pathname: "/ui/desktop/player-frame.html", search: "",
    hash: "#" + encodeURIComponent(JSON.stringify({ type: "vcs-player-init", channel, platform, id, restore }))
  };
  const nodes = [], messages = [], listeners = {};
  const sandbox = {
    location, performance: { timeOrigin: 1000, now: () => 500 },
    history: { replaceState(_state, _title, path) {
      assert.equal(path, location.pathname);
      location.hash = "";
    } },
    parent: { postMessage: (...args) => messages.push(args) },
    setTimeout: () => 1, clearTimeout() {}, setInterval() {},
    document: {
      hidden: false,
      createElement: tag => ({ tag, contentWindow: { postMessage() {} } }),
      head: { append(node) {
        assert.equal(location.hash, "", "外部スクリプトより先に初期値をURLから消す");
        nodes.push(node);
      } },
      getElementById: () => ({ append: node => nodes.push(node) })
    },
    window: { addEventListener: (name, listener) => { listeners[name] = listener; } }
  };
  runInNewContext(script, sandbox);
  return { nodes, messages, listeners, sandbox };
}

test("YouTube初期化時に外部スクリプトへ設定フラグメントを渡さない", () => {
  const { nodes, sandbox } = loadFrame("youtube", "M7lc1UVf-VE", { position: 90, playing: true });
  assert.equal(nodes[0].src, "https://www.youtube.com/iframe_api");
  assert.equal(sandbox.location.hash, "");
  let options;
  sandbox.window.YT = { Player: function (_id, value) { options = value; } };
  sandbox.window.onYouTubeIframeAPIReady();
  assert.equal(options.playerVars.start, 90);
  assert.equal(options.playerVars.autoplay, 1);
});

test("不正な動画IDでは外部プレーヤーを生成しない", () => {
  assert.equal(loadFrame("youtube", "invalid").nodes.length, 0);
  assert.equal(loadFrame("niconico", "https://example.test").nodes.length, 0);
});

test("ニコニコは秒単位で復元し、初期化だけでは再生命令を送らない", () => {
  const { nodes, listeners, messages } = loadFrame("niconico", "sm9", { position: 94.8 });
  const frame = nodes[0];
  assert.match(frame.src, /&from=94$/);
  assert.equal(frame.referrerPolicy, "strict-origin-when-cross-origin");
  const commands = [];
  frame.contentWindow.postMessage = (...args) => commands.push(args);
  listeners.message({ origin: "https://embed.nicovideo.jp", source: frame.contentWindow,
    data: { playerId: channel, eventName: "loadComplete" } });
  assert.equal(commands.length, 0);
  assert.equal(messages[0][0].type, "vcs-player-ready");
  assert.equal(messages[0][1], "http://127.0.0.1:8000");
});

test("他の窓やサイトからのニコニコ再生位置を受け入れない", () => {
  const { nodes, listeners, messages } = loadFrame("niconico", "sm9");
  const event = { origin: "https://embed.nicovideo.jp", source: nodes[0].contentWindow,
    data: { playerId: channel, eventName: "playerMetadataChange", data: { currentTime: 95000 } } };
  listeners.message({ ...event, origin: "https://example.test" });
  listeners.message({ ...event, source: {} });
  listeners.message({ ...event, data: { ...event.data, playerId: "different" } });
  assert.equal(messages.length, 0);
  listeners.message(event);
  assert.equal(messages[0][0].state.position, 95);
});

test("PiPの表示先に初期化を渡し、時計・可視状態をURLへ混ぜない", t => {
  globalThis.location = { origin: "http://127.0.0.1:8000" };
  t.after(() => { delete globalThis.location; });
  const listeners = new Map();
  let removed = false;
  const frame = { contentWindow: {}, remove() { removed = true; } };
  const owner = { document: { createElement: () => frame },
    addEventListener: (name, listener) => listeners.set(name, listener),
    removeEventListener: name => listeners.delete(name) };
  const adapter = new PlayerAdapter(owner, { replaceChildren() {} },
    { id: "niconico:sm9", platform: "niconico", title: "動画" },
    { position: 95, playing: true, volume: 50, muted: false, tick: 12345, visible: true },
    () => {}, () => {}, () => {});
  const url = new URL(frame.src);
  assert.equal(url.origin, "http://localhost:8000");
  assert.deepEqual(JSON.parse(decodeURIComponent(url.hash.slice(1))).restore,
    { position: 95, playing: true, volume: 50, muted: false });
  adapter.destroy();
  assert.equal(listeners.size, 0);
  assert.equal(removed, true);
});

test("表示場所を替えても累計10秒は一度だけ保存し、閉じた再生の通知を無視する", async t => {
  let saved = 0, notified = 0;
  t.mock.method(globalThis, "fetch", async () => { saved += 1; return { ok: true, json: async () => ({}) }; });
  const controller = Object.create(PlayerController.prototype);
  controller.settings = () => ({ record_playback: true });
  controller.onRecorded = async () => { notified += 1; };
  const state = { allowed: true, permit: "test-permit", seconds: 0, saved: false, saving: false, previous: null };
  controller.active = state;
  const sample = (tick, position) => ({ tick, position, playing: true, visible: true });
  for (let i = 0; i <= 6; i += 1) await controller.tick(state, sample(i * 1000, i));
  assert.equal(saved, 0);
  // 切替中のシーク・読み込み区間を計測せず、同じセッションで残り4秒を積む。
  state.previous = null;
  for (let i = 0; i <= 8; i += 1) await controller.tick(state, sample(20000 + i * 1000, 100 + i));
  assert.equal(saved, 1);
  assert.equal(notified, 1);
  controller.active = null;
  await controller.tick(state, sample(30000, 110));
  assert.equal(saved, 1);
});
