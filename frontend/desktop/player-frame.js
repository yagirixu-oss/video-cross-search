/* 公式プレーヤーだけを持つ表示先。認証・履歴・APIキーにはアクセスしない。 */
(() => {
  const parentOrigin = `${location.protocol}//127.0.0.1${location.port ? ":" + location.port : ""}`;
  function initialize(input) {
    if (input?.type !== "vcs-player-init" || !/^[a-f0-9-]{36}$/.test(input.channel || "")) return;
    if (input.platform === "youtube" ? !/^[a-zA-Z0-9_-]{11}$/.test(input.id || "") :
        input.platform !== "niconico" || !/^(sm|so|nm)?[0-9]+$/.test(input.id || "")) return;
    const restore = {
      position: Number.isFinite(input.restore?.position) ? Math.max(0, Math.min(1e7, input.restore.position)) : 0,
      playing: input.restore?.playing === true,
      volume: Number.isFinite(input.restore?.volume) ? Math.max(0, Math.min(100, input.restore.volume)) : 100,
      muted: input.restore?.muted === true
    };
    let state = { ...restore, playing: false };
    const publish = (type, data = {}) => parent.postMessage({ type, channel: input.channel, ...data }, parentOrigin);
    const snapshot = () => publish("vcs-player-state", {
      state: { ...state, tick: performance.timeOrigin + performance.now(), visible: !document.hidden }
    });
    const fail = message => publish("vcs-player-error", { message });

    if (input.platform === "youtube") {
      const script = document.createElement("script");
      const deadline = setTimeout(() => fail("YouTubeプレーヤーを読み込めません。元サイトで視聴できます。"), 12000);
      script.src = "https://www.youtube.com/iframe_api";
      script.onerror = () => { clearTimeout(deadline); fail("YouTubeプレーヤーを読み込めません。"); };
      window.onYouTubeIframeAPIReady = () => {
        clearTimeout(deadline);
        const player = new window.YT.Player("player", {
          videoId: input.id, width: "100%", height: "100%",
          playerVars: { origin: location.origin, playsinline: 1, start: Math.floor(restore.position), autoplay: restore.playing ? 1 : 0 },
          events: {
            onReady: () => {
              if (restore.position > 0) player.seekTo(restore.position, true);
              player.setVolume(restore.volume);
              if (restore.muted) player.mute();
              if (restore.playing) player.playVideo();
              else player.pauseVideo();
              publish("vcs-player-ready");
              setInterval(() => {
                state = { position: player.getCurrentTime(), playing: player.getPlayerState() === 1,
                  volume: player.getVolume(), muted: player.isMuted() };
                snapshot();
              }, 500);
            },
            onStateChange: event => { state.playing = event.data === 1; snapshot(); },
            onError: () => { state.playing = false; snapshot(); fail("この動画を再生できません。元サイトで視聴できます。"); }
          }
        });
      };
      document.head.append(script);
      return;
    }

    const frame = document.createElement("iframe");
    frame.title = "ニコニコ動画の公式プレーヤー";
    frame.src = `https://embed.nicovideo.jp/watch/${input.id}?jsapi=1&playerId=${input.channel}&from=${Math.floor(restore.position)}`;
    frame.referrerPolicy = "strict-origin-when-cross-origin";
    frame.allow = "autoplay; fullscreen; encrypted-media";
    frame.allowFullscreen = true;
    const command = (eventName, data) => frame.contentWindow?.postMessage({
      eventName, data, sourceConnectorType: 1, playerId: input.channel
    }, "https://embed.nicovideo.jp");
    let restored = false;
    window.addEventListener("message", message => {
      if (message.origin !== "https://embed.nicovideo.jp" || message.source !== frame.contentWindow ||
          message.data?.playerId !== input.channel) return;
      const { eventName, data } = message.data;
      if (eventName === "loadComplete") publish("vcs-player-ready");
      if (eventName === "error") fail("この動画を再生できません。元サイトで視聴できます。");
      if (eventName === "playerMetadataChange" && data) {
        if (data.isVideoMetaDataLoaded && !restored) {
          restored = true;
          command("volumeChange", { volume: restore.volume / 100 });
          command("mute", { mute: restore.muted });
        }
        if (Number.isFinite(data.currentTime)) state.position = data.currentTime / 1000;
        if (Number.isFinite(data.volume)) state.volume = data.volume * 100;
        if (typeof data.muted === "boolean") state.muted = data.muted;
      }
      if (["playerStatusChange", "statusChange"].includes(eventName) && data) state.playing = data.playerStatus === 2;
      snapshot();
    });
    document.getElementById("player").append(frame);
    // 自動再生の先行命令は待機状態になるため、公式の再生ボタンで開始する。
    setInterval(snapshot, 500);
  }

  // 初期値は公開動画IDと再生状態のみ。公式スクリプトを読み込む前に
  // フラグメントを消し、外部プレーヤーの参照元URLに混入させない。
  // PiP内へ親窓の関数からpostMessageすると送信元が元タブになるため、
  // 表示先ウィンドウに依存しない初期化を使う。
  try {
    const input = JSON.parse(decodeURIComponent(location.hash.slice(1)));
    history.replaceState(null, "", location.pathname + location.search);
    initialize(input);
  }
  catch { /* 不正な入力では公式プレーヤーを作らない。 */ }
})();
