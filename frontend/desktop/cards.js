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

const iconPaths = {
  liked: "M20.8 4.6a5.5 5.5 0 0 0-7.8 0L12 5.7l-1.1-1.1a5.5 5.5 0 0 0-7.8 7.8L12 21l8.8-8.6a5.5 5.5 0 0 0 0-7.8Z",
  saved: "M6 3h12v18l-6-4-6 4Z",
  more: "M5 11v2m7-2v2m7-2v2"
};

function iconButton(icon, label) {
  const button = element("button", undefined, "icon-button");
  button.type = "button";
  button.setAttribute("aria-label", label);
  button.title = label;
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("aria-hidden", "true");
  const path = document.createElementNS(svg.namespaceURI, "path");
  path.setAttribute("d", iconPaths[icon]);
  svg.append(path);
  button.append(svg, element("span", label, "icon-tooltip"));
  return button;
}

export class Cards {
  constructor(settings, notify, onRecorded, onLibraryChange) {
    this.settings = settings;
    this.notify = notify;
    this.onRecorded = onRecorded;
    this.onLibraryChange = onLibraryChange;
    this.opening = new Set();
    this.player = null;
    this.videos = new Map();
    this.menu = null;
    document.addEventListener("pointerdown", event => {
      if (this.menu && !this.menu.container.contains(event.target)) this.closeMenu(false);
    });
    document.addEventListener("keydown", event => {
      if (event.key === "Escape" && this.menu) {
        event.preventDefault();
        this.closeMenu(true);
      }
    });
  }

  closeMenu(restoreFocus) {
    if (!this.menu) return;
    const { panel, trigger } = this.menu;
    panel.hidden = true;
    trigger.setAttribute("aria-expanded", "false");
    this.menu = null;
    if (restoreFocus) trigger.focus();
  }

  synchronize(video) {
    for (const card of document.querySelectorAll(".video-card")) {
      if (card.dataset.videoId !== video.id) continue;
      for (const button of card.querySelectorAll("button[data-field]")) {
        button.setAttribute("aria-pressed", String(Boolean(video[button.dataset.field])));
      }
      if (card.dataset.listKind && !video[card.dataset.listKind]) card.remove();
    }
  }

  attachLink(link, video, primary = false) {
    const record = event => {
      if (event.defaultPrevented || ![0, 1].includes(event.button)) return;
      void this.recordOpen(video);
    };
    link.addEventListener("click", event => {
      if (event.button !== 0 || event.defaultPrevented) return;
      if (primary && this.settings().default_video_action !== "external" &&
          !event.ctrlKey && !event.metaKey && !event.shiftKey && !event.altKey) {
        event.preventDefault();
        void this.player.open(video);
      } else record(event);
    });
    link.addEventListener("auxclick", event => { if (event.button === 1) record(event); });
  }

  async recordOpen(video) {
    if (!this.settings().record_open || this.opening.has(video.id)) return;
    this.opening.add(video.id);
    try {
      await send("/api/history/open", this.historyPayload(video), "POST", { keepalive: true });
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
    const shared = this.videos.get(video.id);
    if (shared) video = Object.assign(shared, video);
    else this.videos.set(video.id, video);
    const card = element("article", undefined, "video-card");
    card.dataset.listKind = listKind;
    card.dataset.videoId = video.id;
    const link = element("a", undefined, "card-link");
    link.href = video.video_url;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    this.attachLink(link, video, true);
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
    for (const [field, label] of [["liked", "いいね"], ["saved", "保存"]]) {
      const button = iconButton(field, label);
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
          this.synchronize(video);
          if (listKind === field && !video[field]) card.remove();
          this.onLibraryChange(video);
        } catch (error) {
          if (error.latest) {
            Object.assign(video, error.latest);
            this.synchronize(video);
            if (listKind && !video[listKind]) card.remove();
          }
          this.notify(error.message, true);
        }
        finally { buttons.forEach(item => { item.disabled = false; }); }
      });
      actions.append(button);
    }
    const menu = element("div", undefined, "card-menu-container");
    const trigger = iconButton("more", "その他の操作");
    trigger.setAttribute("aria-haspopup", "menu");
    trigger.setAttribute("aria-expanded", "false");
    const panel = element("div", undefined, "card-menu");
    panel.hidden = true;
    panel.setAttribute("role", "menu");
    trigger.addEventListener("click", () => {
      if (this.menu?.trigger === trigger) { this.closeMenu(true); return; }
      this.closeMenu(false);
      panel.replaceChildren();
      let alternate;
      if (this.settings().default_video_action === "external") {
        alternate = element("button", "アプリ内で再生");
        alternate.type = "button";
        alternate.addEventListener("click", () => {
          this.closeMenu(false);
          void this.player.open(video);
        });
      } else {
        alternate = element("a", "元サイトで開く ↗");
        alternate.href = video.video_url;
        alternate.target = "_blank";
        alternate.rel = "noopener noreferrer";
        this.attachLink(alternate, video);
        alternate.addEventListener("click", () => this.closeMenu(false));
      }
      alternate.setAttribute("role", "menuitem");
      panel.append(alternate);
      if (video.platform === "niconico") {
        const manual = element("button", "見たと記録");
        manual.type = "button";
        manual.setAttribute("role", "menuitem");
        manual.addEventListener("click", async () => {
          manual.disabled = true;
          try {
            await send("/api/history/manual", this.historyPayload(video));
            this.closeMenu(true);
            await this.onRecorded();
          } catch (error) { this.notify(error.message, true); }
          finally { manual.disabled = false; }
        });
        panel.append(manual);
      }
      panel.hidden = false;
      trigger.setAttribute("aria-expanded", "true");
      this.menu = { container: menu, panel, trigger };
      alternate.focus();
    });
    panel.addEventListener("keydown", event => {
      const items = [...panel.querySelectorAll('[role="menuitem"]')];
      if (["ArrowDown", "ArrowUp", "Home", "End"].includes(event.key)) {
        event.preventDefault();
        const current = items.indexOf(document.activeElement);
        const index = event.key === "Home" ? 0 : event.key === "End" ? items.length - 1 :
          (current + (event.key === "ArrowDown" ? 1 : -1) + items.length) % items.length;
        items[index].focus();
      }
      if (event.key === "Tab") this.closeMenu(false);
    });
    menu.append(trigger, panel);
    actions.append(menu);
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
