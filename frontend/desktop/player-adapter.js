/** 表示先のWindowと公式プレーヤーを結び付ける。 */
export class PlayerAdapter {
  constructor(owner, host, video, restore, onState, onError, onReady) {
    this.owner = owner;
    this.channel = crypto.randomUUID();
    this.latest = { position: 0, playing: false, volume: 100, muted: false, ...restore };
    const url = new URL("/ui/desktop/player-frame.html", location.origin);
    if (video.platform === "niconico") url.hostname = "localhost";
    this.origin = url.origin;
    this.frame = owner.document.createElement("iframe");
    this.frame.title = video.title;
    url.hash = encodeURIComponent(JSON.stringify({
      type: "vcs-player-init", channel: this.channel, platform: video.platform,
      id: video.id.split(":")[1], restore: {
        position: this.latest.position, playing: this.latest.playing,
        volume: this.latest.volume, muted: this.latest.muted
      }
    }));
    this.frame.src = url.href;
    this.frame.allow = "autoplay; fullscreen; encrypted-media";
    this.frame.allowFullscreen = true;
    this.receive = event => {
      if (event.source !== this.frame.contentWindow || event.origin !== this.origin || event.data?.channel !== this.channel) return;
      if (event.data.type === "vcs-player-state") {
        const state = event.data.state;
        if (!Number.isFinite(state?.position) || !Number.isFinite(state.tick)) return;
        this.latest = state;
        onState(state);
      }
      if (event.data.type === "vcs-player-error") onError(event.data.message);
      if (event.data.type === "vcs-player-ready") onReady();
    };
    owner.addEventListener("message", this.receive);
    host.replaceChildren(this.frame);
  }

  snapshot() { return { ...this.latest }; }

  destroy() {
    this.owner.removeEventListener("message", this.receive);
    this.frame.remove();
  }
}
