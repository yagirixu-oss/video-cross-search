import { request, send, query } from "./api.js";

/** 人気・おすすめそれぞれの一覧、続き、通信、待機時間を独立させる。 */
export class HomeFeedController {
  constructor(feed, prefix, cards, active, conditions, onDisplay, warnings) {
    Object.assign(this, { feed, prefix, cards, active, conditions, onDisplay, warnings });
    this.data = null;
    this.controller = null;
    this.timer = null;
  }

  node(name) { return document.getElementById(`${this.prefix}-${name}`); }

  cancel() { this.controller?.abort(); }

  clear() {
    this.cancel();
    this.data = null;
    this.node("grid").replaceChildren();
    this.node("more").hidden = true;
    this.displayCondition = null;
  }

  preserve(data) {
    // 使用量・候補の自動更新では、追加済みカードと次ページを変更しない。
    this.data = { ...this.data, sources: data.sources, refresh_due: data.refresh_due };
    this.node("status").textContent = `${this.node("grid").childElementCount}本表示。 ${data.notice || ""}`;
    this.warnings(`#${this.prefix}-warnings`, data.sources);
  }

  show(data, append) {
    this.data = data;
    this.cards.render(this.node("grid"), data.items, { append, reasons: data.reasons });
    const count = this.node("grid").childElementCount;
    this.node("status").textContent = `${count}本表示。 ${data.notice || ""}`;
    this.node("more").hidden = !data.next_page;
    this.node("refresh").hidden = data.state !== "ready";
    this.warnings(`#${this.prefix}-warnings`, data.sources);
    this.onDisplay(data);
    if (data.retry_after_seconds) {
      clearTimeout(this.timer);
      const button = this.node("refresh");
      button.dataset.disabledUntil = String(Date.now() + data.retry_after_seconds * 1000);
      button.disabled = true;
      this.timer = setTimeout(() => {
        delete button.dataset.disabledUntil;
        button.disabled = false;
      }, data.retry_after_seconds * 1000);
    }
  }

  async load({ more = false, manual = false, auto = true } = {}) {
    this.cancel();
    const controller = new AbortController();
    this.controller = controller;
    const page = more ? this.data?.next_page : null;
    if (more && !page) return;
    const conditions = { ...this.conditions(), feed: this.feed };
    const condition = JSON.stringify(conditions);
    const sameDisplay = this.displayCondition === condition && this.data;
    this.node("more").disabled = true;
    this.node("status").textContent = "動画を読み込んでいます…";
    const current = () => !controller.signal.aborted && this.active();
    try {
      // 手動入れ替え前のGETで、24本の一覧を12本へ戻さない。
      let data = manual && sameDisplay ? this.data :
        await request(query("/api/home", { ...conditions, page }), { signal: controller.signal });
      if (!current()) return;
      if (!manual && (more || !sameDisplay || data.batch_id !== this.data.batch_id ||
          data.home_reset_generation !== this.data.home_reset_generation)) {
        this.show(data, more);
        this.displayCondition = condition;
      }
      if (!more && data.state === "ready" && (manual || auto && data.refresh_due)) {
        this.node("status").textContent += " 更新しています…";
        data = await send("/api/home/refresh", { ...conditions, mode: manual ? "manual" : "auto" }, "POST",
          { timeout: 35000, signal: controller.signal });
        if (current()) {
          if (sameDisplay && data.preserve_listing) this.preserve(data);
          else {
            this.show(data, false);
            this.displayCondition = condition;
          }
        }
      } else if (!more && sameDisplay) {
        this.preserve(data);
      }
    } catch (error) {
      if (current()) {
        this.node("status").textContent = error.message;
        if ([409, 410].includes(error.status)) {
          this.data = null;
          this.node("more").hidden = true;
        }
      }
      if (error.name !== "AbortError") throw error;
    } finally {
      if (this.controller === controller) this.node("more").disabled = false;
    }
  }
}
