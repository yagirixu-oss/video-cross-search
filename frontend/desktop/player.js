import { request, send } from "./api.js";

let youtubePromise;

function loadYouTube() {
  if (window.YT?.Player) return Promise.resolve();
  if (youtubePromise) return youtubePromise;
  youtubePromise = new Promise((resolve, reject) => {
    const script = document.createElement("script");
    const fail = () => {
      clearTimeout(timer);
      youtubePromise = null;
      script.remove();
      reject(new Error("YouTubeプレーヤーを読み込めません。元サイトで視聴できます。"));
    };
    const timer = setTimeout(fail, 12000);
    window.onYouTubeIframeAPIReady = () => { clearTimeout(timer); resolve(); };
    script.src = "https://www.youtube.com/iframe_api";
    script.onerror = fail;
    document.head.append(script);
  });
  return youtubePromise;
}

export function watchedInterval(previous, current) {
  const elapsed = (current.tick - previous.tick) / 1000;
  const advanced = current.position - previous.position;
  if (!previous.playing || !current.playing || !previous.visible || !current.visible) return 0;
  if (elapsed <= 0 || elapsed >= 2.5 || advanced <= 0 || advanced >= elapsed * 2.5 + 0.5) return 0;
  return Math.min(elapsed, advanced);
}

export class PlayerController {
  constructor(settings, onRecorded, attachLink) {
    this.settings = settings;
    this.onRecorded = onRecorded;
    this.attachLink = attachLink;
    this.dialog = document.querySelector("#desktop-player");
    this.host = document.querySelector("#desktop-player-host");
    this.message = document.querySelector("#desktop-player-message");
    this.sequence = 0;
    this.active = null;
    this.player = null;
    document.querySelector("#player-close").addEventListener("click", () => this.dialog.close());
    this.dialog.addEventListener("close", () => this.stop());
  }

  stop() {
    this.sequence += 1;
    if (this.active?.timer) clearInterval(this.active.timer);
    this.active = null;
    if (this.player) this.player.destroy();
    this.player = null;
    this.host.replaceChildren();
  }

  async open(video) {
    this.stop();
    const sequence = this.sequence;
    document.querySelector("#desktop-player-title").textContent = video.title;
    const oldLink = document.querySelector("#player-original");
    const link = oldLink.cloneNode(true);
    link.href = video.video_url;
    oldLink.replaceWith(link);
    this.attachLink(link, video);
    this.message.textContent = "再生情報を確認しています…";
    if (!this.dialog.open) this.dialog.showModal();
    const identifier = video.id.split(":")[1];
    if (video.platform === "niconico") {
      if (!/^(sm|so|nm)?[0-9]+$/.test(identifier)) return;
      const frame = document.createElement("iframe");
      frame.src = "https://embed.nicovideo.jp/watch/" + identifier;
      // 127.0.0.1の参照元を送ると公式プレーヤーの再生開始が失敗するため、
      // ニコニコのiframeに限って送信しない。YouTubeの参照元要件は保持する。
      frame.referrerPolicy = "no-referrer";
      frame.title = video.title;
      frame.allow = "fullscreen; autoplay; encrypted-media";
      frame.allowFullscreen = true;
      this.host.append(frame);
      this.message.textContent = "ニコニコの公式プレーヤーです。再生できない場合は元サイトを開けます。視聴後はカードの「見たと記録」を使ってください。";
      return;
    }
    try {
      const metadata = await request("/api/playback/youtube/" + encodeURIComponent(identifier));
      if (sequence !== this.sequence) return;
      if (!metadata.embeddable) throw new Error("この動画は埋め込み再生できません。元サイトで視聴してください。");
      await loadYouTube();
      if (sequence !== this.sequence) return;
      const target = document.createElement("div");
      this.host.append(target);
      const state = {
        allowed: metadata.tracking_allowed, permit: metadata.permit, seconds: 0, saved: false, saving: false,
        previous: { tick: performance.now(), position: 0, playing: false, visible: !document.hidden }, timer: null
      };
      this.active = state;
      this.message.textContent = state.allowed
        ? "再生が進んだ累計10秒で履歴に記録します。停止・シーク・非表示の時間は数えません。"
        : "この再生は自動記録しません。記録の設定や動画の条件によって異なります。";
      this.player = new window.YT.Player(target, {
        videoId: identifier, width: "100%", height: "100%",
        playerVars: { autoplay: 0, playsinline: 1, origin: location.origin },
        events: {
          onReady: () => {
            if (this.active === state) state.timer = setInterval(() => void this.tick(state), 1000);
          },
          onStateChange: event => { if (event.data !== 1) state.previous.playing = false; },
          onError: () => {
            state.allowed = false;
            clearInterval(state.timer);
            if (this.active === state) this.message.textContent = "この動画を再生できません。元サイトで視聴できます。履歴には記録しません。";
          }
        }
      });
    } catch (error) {
      if (sequence === this.sequence) this.message.textContent = error.message;
    }
  }

  async tick(state) {
    if (this.active !== state || !this.player) return;
    const current = {
      tick: performance.now(), position: this.player.getCurrentTime(),
      playing: this.player.getPlayerState() === 1, visible: !document.hidden
    };
    if (this.settings().record_playback && state.allowed) state.seconds += watchedInterval(state.previous, current);
    state.previous = current;
    if (state.seconds < 10 || !state.permit || state.saved || state.saving || !this.settings().record_playback) return;
    state.saving = true;
    try {
      await send("/api/history/playback", { permit: state.permit, seconds: state.seconds });
      if (this.active === state) this.message.textContent = "履歴に記録しました。次のホーム表示・検索から利用できます。";
      await this.onRecorded();
    } catch (error) {
      if (this.active === state) this.message.textContent = "履歴を保存できませんでした。" + error.message;
    } finally {
      state.saved = true;
      state.saving = false;
    }
  }
}
