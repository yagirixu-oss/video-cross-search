import { request, subscribeRequests } from "./api.js";

const names = { youtube: "YouTube", niconico: "ニコニコ" };
const selected = target => target === "all" ? ["youtube", "niconico"] : [target];
const unavailable = state => ["blocked", "unconfigured"].includes(state?.status);
const timeLabel = value => value ? new Date(value).toLocaleString("ja-JP") : "未確認";

/** 新しい検索と、取得済みバッファの続きを別々に判定する。 */
export function searchPolicy(usage, target, result) {
  const available = provider => !unavailable(usage?.[provider + "_search"]);
  const active = selected(target).filter(available);
  const sources = Object.entries(result?.sources || {}).filter(([, source]) => source.selected);
  return {
    disabled: active.length === 0,
    label: target === "all" && active.length === 1 ? `${names[active[0]]}で検索` : "検索",
    moreDisabled: !sources.some(([provider, source]) => source.has_more && (source.buffered_count > 0 || available(provider))),
    retryDisabled: !sources.some(([provider, source]) => source.status === "error" && available(provider)),
    buffered: sources.some(([, source]) => source.buffered_count > 0),
    limited: selected(target).filter(provider => !available(provider))
  };
}

function description(provider, state) {
  if (!state || state.status === "available") return "";
  const reason = {
    local_daily_limit: "アプリに設定した本日の検索上限に達しました。",
    provider_daily_limit: "提供元の利用枠の回復待ちです。",
    rate_limited: "一時的な利用制限中です。",
    busy: "混雑のため待機中です。"
  };
  if (state.status === "unconfigured") return `${names[provider]}：設定でAPIキーを登録してください。`;
  return `${names[provider]}：${reason[state.reason] || "利用制限中です。"} 再開予定 ${timeLabel(state.blocked_until)}。`;
}

export class UsageController {
  constructor(searchState) {
    this.searchState = searchState;
    this.data = null;
    this.pending = null;
    this.lastCheck = 0;
    this.stopped = false;
  }

  start() {
    this.unsubscribe = subscribeRequests(path => {
      if (/^\/api\/(search(?:\?|$)|home\/refresh|settings)/.test(path)) void this.refresh();
    });
    this.onVisible = () => { if (!document.hidden) void this.refresh(false); };
    window.addEventListener("focus", this.onVisible);
    document.addEventListener("visibilitychange", this.onVisible);
    this.interval = setInterval(this.onVisible, 60000);
    document.querySelector('#search-form select[name="target"]').addEventListener("change", () => this.render());
    return this.refresh();
  }

  stop() {
    this.stopped = true;
    clearInterval(this.interval);
    clearTimeout(this.boundary);
    this.unsubscribe?.();
    window.removeEventListener("focus", this.onVisible);
    document.removeEventListener("visibilitychange", this.onVisible);
  }

  refresh(force = true) {
    if (this.stopped) return Promise.resolve();
    if (this.pending) { this.again ||= force; return this.pending; }
    if (!force && Date.now() - this.lastCheck < 1000) return Promise.resolve();
    this.lastCheck = Date.now();
    this.pending = request("/api/usage").then(data => {
      this.data = data;
      clearTimeout(this.boundary);
      const deadlines = [data.youtube_search.reset_at, data.youtube_search.blocked_until, data.niconico_search.blocked_until]
        .filter(Boolean).map(value => Date.parse(value) - Date.parse(data.server_time)).filter(delay => delay > 0);
      if (deadlines.length) this.boundary = setTimeout(this.onVisible, Math.min(...deadlines) + 1000);
    }).catch(() => { this.data = null; }).finally(() => {
      this.pending = null;
      if (this.stopped) return;
      this.render();
      if (this.again) { this.again = false; void this.refresh(); }
    });
    return this.pending;
  }

  render() {
    const $ = selector => document.querySelector(selector);
    const state = this.data?.youtube_search;
    let label = "YouTube検索：使用状況を確認できません";
    if (state?.status === "unconfigured") label = "YouTube検索：キー未設定";
    else if (state?.status === "available") label = `YouTube検索 残り約${state.remaining_estimate} / ${state.limit}回`;
    else if (state?.reason === "local_daily_limit") label = "YouTube検索：本日の上限";
    else if (state?.reason === "provider_daily_limit") label = "YouTube検索：利用枠の回復待ち";
    else if (state?.status === "blocked") label = `YouTube検索：${timeLabel(state.blocked_until)}以降に再試行`;
    $("#usage-summary").textContent = label;
    $("#usage-counts").textContent = state ? `今日の記録 ${state.used}回 / 設定上限 ${state.limit}回（おすすめ取得 ${state.home_used} / ${state.home_limit}回）。日次更新 ${timeLabel(state.reset_at)}` : "使用状況を確認できません。次の操作時にもアプリで制限を確認します。";
    $("#usage-sites").textContent = ["youtube", "niconico"].map(provider => description(provider, this.data?.[provider + "_search"])).filter(Boolean).join(" ");
    const target = $('#search-form select[name="target"]').value;
    const policy = searchPolicy(this.data, target, this.searchState());
    const button = $("#search-submit");
    button.textContent = policy.label;
    button.dataset.usageDisabled = String(policy.disabled);
    button.disabled = policy.disabled || button.dataset.busy === "true";
    $("#search-limit").textContent = policy.limited.map(provider => description(provider, this.data?.[provider + "_search"])).join(" ");
    for (const [id, disabled] of [["more", policy.moreDisabled], ["retry", policy.retryDisabled]]) {
      const control = $("#search-" + id);
      control.dataset.usageDisabled = String(disabled);
      control.disabled = disabled || control.dataset.busy === "true";
    }
    const hasBlockedSource = Object.keys(this.searchState()?.sources || {}).some(provider => unavailable(this.data?.[provider + "_search"]));
    $("#search-continuation").textContent = hasBlockedSource && !policy.moreDisabled
      ? policy.buffered ? "取得済みの候補と、利用できるサイトの続きを表示できます。" : "利用できるサイトの続きを表示できます。" : "";
  }
}
