import { request, send } from "./api.js";
import { PlayerAdapter } from "./player-adapter.js";

export function watchedInterval(previous, current) {
  const elapsed = (current.tick - previous.tick) / 1000;
  const advanced = current.position - previous.position;
  if (!previous.playing || !current.playing || !previous.visible || !current.visible) return 0;
  if (elapsed <= 0 || elapsed >= 2.5 || advanced <= 0 || advanced >= elapsed * 2.5 + 0.5) return 0;
  return Math.min(elapsed, advanced);
}

export class PlayerController {
  constructor(settings, onRecorded, attachLink) {
    Object.assign(this, { settings, onRecorded, attachLink });
    this.dialog = document.querySelector("#desktop-player");
    this.host = document.querySelector("#desktop-player-host");
    this.message = document.querySelector("#desktop-player-message");
    this.pipButton = document.querySelector("#player-pip");
    this.sequence = 0;
    this.displaySequence = 0;
    this.suppressedClose = 0;
    this.active = null;
    this.adapter = null;
    this.pipWindow = null;
    this.pipPending = false;
    this.pipButton.disabled = !window.documentPictureInPicture;
    this.pipButton.title = window.documentPictureInPicture ? "別のアプリを使いながら動画を見られます" : "PiPはChrome・Edgeで利用できます";
    this.pipButton.addEventListener("click", () => void this.moveToPip());
    document.querySelector("#player-close").addEventListener("click", () => this.dialog.close());
    this.dialog.addEventListener("close", () => {
      if (this.suppressedClose) this.suppressedClose -= 1;
      else if (!this.pipWindow) this.stop();
    });
    window.addEventListener("pagehide", () => this.stop());
  }

  setMessage(message) {
    this.message.textContent = message;
    if (this.pipMessage) this.pipMessage.textContent = message;
  }

  stop({ keepWindow = false } = {}) {
    this.sequence += 1;
    this.displaySequence += 1;
    this.active = null;
    this.adapter?.destroy();
    this.adapter = null;
    this.host.replaceChildren();
    if (!keepWindow && this.pipWindow) {
      const old = this.pipWindow;
      this.pipWindow = null;
      old.close();
      this.pipMessage = null;
    }
  }

  updatePanel(video) {
    document.querySelector("#desktop-player-title").textContent = video.title;
    const old = document.querySelector("#player-original");
    const link = old.cloneNode(true);
    link.href = video.video_url;
    old.replaceWith(link);
    this.attachLink(link, video);
    if (this.pipWindow) this.buildPipContents(this.pipWindow, video);
  }

  async open(video) {
    this.stop({ keepWindow: Boolean(this.pipWindow) });
    const sequence = this.sequence;
    this.updatePanel(video);
    this.setMessage("読み込み中…");
    this.pipButton.disabled = true;
    if (!this.pipWindow && !this.dialog.open) this.dialog.showModal();
    const state = { video, allowed: false, permit: null, seconds: 0, saved: false, saving: false, previous: null };
    this.active = state;
    try {
      if (video.platform === "youtube") {
        const metadata = await request("/api/playback/youtube/" + encodeURIComponent(video.id.split(":")[1]));
        if (sequence !== this.sequence) return;
        if (!metadata.embeddable) throw new Error("この動画は埋め込み再生できません。元サイトで視聴してください。");
        state.allowed = metadata.tracking_allowed;
        state.permit = metadata.permit;
      }
      this.mount(state);
    } catch (error) {
      if (sequence === this.sequence) this.setMessage(error.message);
    }
  }

  mount(state, restore = null) {
    const display = ++this.displaySequence;
    state.previous = null;
    this.adapter?.destroy();
    const owner = this.pipWindow || window;
    const host = this.pipWindow ? this.pipHost : this.host;
    this.adapter = new PlayerAdapter(owner, host, state.video, restore,
      current => { if (display === this.displaySequence) void this.tick(state, current); },
      message => { if (display === this.displaySequence) this.setMessage(message); },
      () => {
        if (display !== this.displaySequence) return;
        this.pipButton.disabled = !window.documentPictureInPicture;
        this.setMessage(restore ? "再生が始まらない場合は、動画の再生ボタンを押してください。" : "");
      });
  }

  buildPipContents(owner, video) {
    owner.document.title = video.title;
    const body = owner.document.body;
    body.className = "pip-body";
    body.replaceChildren();
    const toolbar = owner.document.createElement("div");
    toolbar.className = "pip-toolbar";
    const back = owner.document.createElement("button");
    back.textContent = "元の画面へ戻す";
    back.addEventListener("click", () => this.returnToPanel());
    const original = owner.document.createElement("a");
    original.textContent = "元サイトで開く ↗";
    original.href = video.video_url;
    original.target = "_blank";
    original.rel = "noopener noreferrer";
    this.attachLink(original, video);
    toolbar.append(back, original);
    this.pipHost = owner.document.createElement("div");
    this.pipHost.className = "pip-player-host";
    this.pipMessage = owner.document.createElement("p");
    this.pipMessage.setAttribute("role", "status");
    body.append(toolbar, this.pipHost, this.pipMessage);
  }

  async moveToPip() {
    if (this.pipPending || this.pipWindow || !this.adapter || !this.active || !window.documentPictureInPicture) return;
    const state = this.active;
    this.pipPending = true;
    try {
      // 利用者操作の直後に要求し、通信待ちで操作権を失わない。
      const owner = await window.documentPictureInPicture.requestWindow({ width: 720, height: 520, disallowReturnToOpener: true });
      if (this.active !== state) { owner.close(); return; }
      const restore = this.adapter.snapshot();
      this.pipWindow = owner;
      for (const path of ["/ui/styles.css", "/ui/desktop/desktop.css"]) {
        const link = owner.document.createElement("link");
        link.rel = "stylesheet";
        link.href = new URL(path, location.origin).href;
        owner.document.head.append(link);
      }
      this.buildPipContents(owner, state.video);
      owner.addEventListener("pagehide", () => {
        if (this.pipWindow === owner) { this.pipWindow = null; this.pipMessage = null; this.stop(); }
      });
      this.mount(state, restore);
      if (this.dialog.open) { this.suppressedClose += 1; this.dialog.close(); }
    } catch (error) {
      this.setMessage("小窓を開けませんでした。Chrome・Edgeでお試しください。");
    } finally { this.pipPending = false; }
  }

  returnToPanel() {
    if (!this.pipWindow || !this.active || !this.adapter) return;
    const state = this.active;
    const restore = this.adapter.snapshot();
    const old = this.pipWindow;
    this.pipWindow = null;
    this.pipMessage = null;
    this.adapter.destroy();
    this.adapter = null;
    old.close();
    if (!this.dialog.open) this.dialog.showModal();
    this.mount(state, restore);
  }

  async tick(state, current) {
    if (this.active !== state) return;
    if (state.previous && this.settings().record_playback && state.allowed) {
      state.seconds += watchedInterval(state.previous, current);
    }
    state.previous = current;
    if (state.seconds < 10 || !state.permit || state.saved || state.saving || !this.settings().record_playback) return;
    state.saving = true;
    try {
      await send("/api/history/playback", { permit: state.permit, seconds: state.seconds });
      await this.onRecorded();
    } catch (error) {
      if (this.active === state) this.setMessage("履歴を保存できませんでした。" + error.message);
    } finally {
      state.saved = true;
      state.saving = false;
    }
  }
}
