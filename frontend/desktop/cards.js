import { send } from "./api.js";

const names = { youtube: "YouTube", niconico: "ニコニコ動画" };
const genres = { music: "音楽", game: "ゲーム" };
const formats = { regular: "通常動画候補", shorts: "ショート候補", unknown: "未判定" };

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}

export class Cards {
  constructor(settings, notify, onRecorded, onLibraryChange) {
    this.settings = settings;
    this.notify = notify;
    this.onRecorded = onRecorded;
    this.onLibraryChange = onLibraryChange;
    this.opening = new Set();
    this.player = null;
  }

  attachLink(link, video) {
    const record = event => {
      if (event.defaultPrevented || ![0, 1].includes(event.button)) return;
      void this.recordOpen(video);
    };
    link.addEventListener("click", event => { if (event.button === 0) record(event); });
    link.addEventListener("auxclick", event => { if (event.button === 1) record(event); });
  }

  async recordOpen(video) {
    if (!this.settings().record_open || this.opening.has(video.id)) return;
    this.opening.add(video.id);
    try {
      const result = await send("/api/history/open", this.historyPayload(video), "POST", { keepalive: true });
      this.notify(result.added ? "元サイトを開いた履歴を記録しました。再生は未確認です。"
        : "同じ動画を60秒以内に開いた履歴は1件にまとめています。再生は未確認です。");
      await this.onRecorded();
    } catch (error) {
      this.notify("履歴を保存できませんでした。" + error.message, true);
    } finally {
      this.opening.delete(video.id);
    }
  }

  historyPayload(video) {
    return { video_id: video.id, title: video.title.slice(0, 500),
      author_id: (video.author_id || "").slice(0, 200), author_name: (video.author_name || "").slice(0, 200) };
  }

  create(video, reason = "", listKind = "") {
    const card = element("article", undefined, "video-card");
    card.dataset.videoId = video.id;
    const link = element("a", undefined, "card-link");
    link.href = video.video_url;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    this.attachLink(link, video);
    const thumbnail = element("div", undefined, "thumbnail");
    const image = document.createElement("img");
    image.alt = "";
    image.loading = "lazy";
    image.src = video.thumbnail_url.startsWith("https://") ? video.thumbnail_url : `/static/${video.platform}-placeholder.svg`;
    image.addEventListener("error", () => { image.src = `/static/${video.platform}-placeholder.svg`; }, { once: true });
    thumbnail.append(image);
    link.append(thumbnail, element("h3", video.title));
    const details = element("div", undefined, "video-details");
    details.append(element("span", names[video.platform], "source " + video.platform));
    details.append(element("p", video.author_name || video.author_id || "投稿者情報を取得できません"));
    const date = video.published_at ? new Date(video.published_at).toLocaleDateString("ja-JP") : "公開日未取得";
    const views = video.view_count === null ? "再生数未取得" : Number(video.view_count).toLocaleString("ja-JP") + "回再生";
    details.append(element("p", date + " · " + views));
    if (video.common_genre) details.append(element("p", genres[video.common_genre]));
    if (video.platform === "youtube") details.append(element("small", formats[video.youtube_format] + "（推定）"));
    if (reason) details.append(element("p", reason, "recommendation-reason"));
    const actions = element("div", undefined, "card-actions");
    const play = element("button", "アプリ内で再生");
    play.type = "button";
    play.addEventListener("click", () => void this.player.open(video));
    actions.append(play);
    for (const [field, label] of [["liked", "いいね"], ["saved", "保存"]]) {
      const button = element("button", label);
      button.type = "button";
      button.dataset.field = field;
      button.setAttribute("aria-pressed", String(video[field]));
      button.addEventListener("click", async () => {
        const buttons = [...actions.querySelectorAll("button[data-field]")];
        buttons.forEach(item => { item.disabled = true; });
        try {
          const [platform, identifier] = video.id.split(":");
          const state = await send(`/api/library/${platform}/${encodeURIComponent(identifier)}`,
            { [field]: !video[field], expected_revision: video.library_revision }, "PUT");
          Object.assign(video, state);
          for (const item of buttons) item.setAttribute("aria-pressed", String(video[item.dataset.field]));
          if (listKind === field && !video[field]) card.remove();
          const preferenceNotice = this.settings().recommendations ? "次のホーム表示から好みに反映します。" : "";
          this.notify(label + (video[field] ? "に登録しました。" + preferenceNotice : "を解除しました。"));
          this.onLibraryChange(video);
        } catch (error) {
          if (error.latest) {
            Object.assign(video, error.latest);
            for (const item of buttons) item.setAttribute("aria-pressed", String(video[item.dataset.field]));
            if (listKind && !video[listKind]) card.remove();
          }
          this.notify(error.message, true);
        }
        finally { buttons.forEach(item => { item.disabled = false; }); }
      });
      actions.append(button);
    }
    if (video.platform === "niconico") {
      const manual = element("button", "見たと記録");
      manual.type = "button";
      manual.addEventListener("click", async () => {
        manual.disabled = true;
        try {
          await send("/api/history/manual", this.historyPayload(video));
          manual.textContent = "視聴の申告を記録しました";
          await this.onRecorded();
        } catch (error) { this.notify(error.message, true); }
        finally { manual.disabled = false; }
      });
      actions.append(manual);
    }
    card.append(link, details, actions);
    return card;
  }

  render(container, videos, { append = false, reasons = {}, listKind = "" } = {}) {
    if (!append) container.replaceChildren();
    const existing = new Set([...container.children].map(card => card.dataset.videoId));
    for (const video of videos) {
      if (existing.has(video.id)) continue;
      container.append(this.create(video, reasons[video.id], listKind));
      existing.add(video.id);
    }
  }
}
