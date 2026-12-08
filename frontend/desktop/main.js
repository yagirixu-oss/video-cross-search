import { initialize, request, send, query } from "./api.js";
import { Cards } from "./cards.js";
import { PlayerController } from "./player.js";

const $ = selector => document.querySelector(selector);
const state = {
  settings: {}, view: "", initialized: false, home: null, search: null,
  searchConditions: null, library: null, migration: null
};
const controllers = new Map();
let refreshTimer;

function notify(message, error = false) {
  $("#message").textContent = message;
  $("#message").classList.toggle("error", error);
}

async function safely(action, button) {
  if (button) button.disabled = true;
  try { return await action(); }
  catch (error) { if (error.name !== "AbortError") notify(error.message, true); }
  finally {
    if (button) button.disabled = Number(button.dataset.disabledUntil || 0) > Date.now();
  }
}

function begin(name) {
  controllers.get(name)?.abort();
  const controller = new AbortController();
  controllers.set(name, controller);
  return controller;
}

function warnings(selector, sources) {
  const container = $(selector);
  container.replaceChildren();
  for (const [provider, source] of Object.entries(sources || {})) {
    const message = source.message || source.metadata_warning;
    if (!message) continue;
    const line = document.createElement("p");
    line.textContent = (provider === "youtube" ? "YouTube：" : "ニコニコ：") + message;
    container.append(line);
  }
  container.hidden = !container.childElementCount;
}

async function historyCount() {
  const data = await request("/api/history");
  $("#history-count").textContent = data.total + "件";
  return data;
}

const cards = new Cards(() => state.settings, notify, historyCount, () => {});
cards.player = new PlayerController(() => state.settings, historyCount, (link, video) => cards.attachLink(link, video));

function homeConditions() {
  return { target: $("#home-target").value, genre: $("#home-genre").value };
}

function showHome(data, append = false) {
  state.home = data;
  $("#home-title").textContent = data.mode === "personalized" ? "あなたへのおすすめ" : "最近30日の人気動画";
  $("#home-description").textContent = data.mode === "personalized"
    ? "履歴・いいね・保存の好みを使い、このアプリで選んだ候補です。"
    : "最近30日に公開された動画を、各サイトの再生数順で取得しています。サイトの公式総合ランキングとは異なります。";
  cards.render($("#home-grid"), data.items, { append, reasons: data.reasons });
  const fetched = data.fetched_at ? "候補の取得：" + new Date(data.fetched_at).toLocaleString("ja-JP") : "候補をまだ取得していません。";
  const count = $("#home-grid").childElementCount;
  $("#home-status").textContent = `${count}本表示 · ${fetched} ${data.notice || ""}`;
  if (count && !data.next_page) $("#home-status").textContent += " 取得済みの候補はここまでです。";
  $("#home-more").hidden = !data.next_page;
  warnings("#home-warnings", data.sources);
  if (data.retry_after_seconds) {
    clearTimeout(refreshTimer);
    const button = $("#home-refresh");
    button.dataset.disabledUntil = String(Date.now() + data.retry_after_seconds * 1000);
    button.disabled = true;
    refreshTimer = setTimeout(() => {
      delete button.dataset.disabledUntil;
      button.disabled = false;
    }, data.retry_after_seconds * 1000);
  }
}

async function loadHome({ page = null, manual = false, auto = true } = {}) {
  const controller = begin("home");
  const conditions = homeConditions();
  $("#home-more").hidden = true;
  $("#home-status").textContent = "候補を確認しています…";
  try {
    let data = await request(query("/api/home", { ...conditions, page }), { signal: controller.signal });
    if (controller.signal.aborted || state.view !== "home") return;
    showHome(data, Boolean(page));
    if (!page && (manual || auto && data.refresh_due)) {
      $("#home-more").hidden = true;
      $("#home-status").textContent += " 候補を更新しています…";
      data = await send("/api/home/refresh", { ...conditions, mode: manual ? "manual" : "auto" }, "POST",
        { timeout: 35000, signal: controller.signal });
      if (!controller.signal.aborted && state.view === "home") showHome(data);
    }
  } catch (error) {
    if (!controller.signal.aborted) $("#home-status").textContent = "候補の確認を完了できませんでした。ホームを開き直してください。";
    throw error;
  }
}

async function executeSearch(cursor = null) {
  const controller = begin("search");
  if (!cursor) {
    const form = $("#search-form");
    const values = Object.fromEntries(new FormData(form));
    const q = $("#query").value.trim();
    if (!q) throw new Error("検索する言葉を入力してください。");
    state.searchConditions = { q, ...values, personalized: $("#search-personalized").checked };
    state.search = null;
    $("#search-grid").replaceChildren();
    warnings("#search-warnings", {});
  }
  $("#search-more").hidden = true;
  $("#search-retry").hidden = true;
  $("#search-status").textContent = "検索しています…";
  let data;
  try {
    data = await request(query("/api/search", { ...state.searchConditions, cursor }),
      { signal: controller.signal, timeout: 20000, acceptStatuses: [502] });
  } catch (error) {
    if (!controller.signal.aborted) {
      $("#search-status").textContent = "検索を完了できませんでした。検索し直してください。";
    }
    throw error;
  }
  if (controller.signal.aborted || state.view !== "search") return;
  state.search = data;
  cards.render($("#search-grid"), data.videos, { append: Boolean(cursor), reasons: data.preference_reasons });
  const condition = state.searchConditions;
  const labels = { all: "すべて", music: "音楽", game: "ゲーム", youtube: "YouTube", niconico: "ニコニコ",
    default: "標準", newest: "新しい順", views: "再生数順", week: "7日", month: "30日", year: "365日",
    regular: "通常動画候補", shorts: "ショート候補", unknown: "未判定" };
  $("#search-status").textContent = `「${condition.q}」 · ${[condition.target, condition.genre, condition.sort, condition.period, condition.youtube_format].map(value => labels[value]).join(" / ")} · ${$("#search-grid").childElementCount}本表示。${data.personalization_note || ""}`;
  if (!data.videos.length && data.next_cursor) $("#search-status").textContent += " このページには該当する動画がありません。続きは「もっと見る」で取得できます。";
  $("#search-more").hidden = !data.next_cursor;
  $("#search-retry").hidden = !data.retry_cursor;
  warnings("#search-warnings", data.sources);
}

async function loadLibrary(page = null) {
  const controller = begin("library");
  const kind = state.view;
  $("#library-more").hidden = true;
  if (!page) {
    $("#library-grid").replaceChildren();
    $("#library-status").textContent = "登録した動画を読み込んでいます…";
  }
  const data = await request(query("/api/library", { kind, page }), { signal: controller.signal });
  if (controller.signal.aborted || state.view !== kind) return;
  state.library = data;
  $("#library-title").textContent = kind === "liked" ? "いいねした動画" : "保存した動画";
  cards.render($("#library-grid"), data.items, { append: Boolean(page), listKind: kind });
  $("#library-status").textContent = $("#library-grid").childElementCount + "本表示。" +
    (data.unavailable_metadata.length ? "一部の動画情報を確認できません。元サイトを開く・登録を解除する操作はできます。" : "");
  $("#library-more").hidden = !data.next_page;
}

async function loadHistory() {
  const data = await historyCount();
  const list = $("#history-list");
  list.replaceChildren();
  const labels = { click: "元サイトを開いた（再生は未確認）", player: "アプリ内で10秒以上再生",
    manual: "見たと本人が記録", takeout: "YouTubeから取り込んだ履歴" };
  for (const event of data.events) {
    const item = document.createElement("li");
    const title = document.createElement("span");
    title.textContent = event.title || event.video_id + "（動画情報の期限切れ）";
    const details = document.createElement("small");
    details.textContent = new Date(event.watched_at).toLocaleString("ja-JP") + " · " + labels[event.source];
    item.append(title, details);
    list.append(item);
  }
  $("#history-status").textContent = `保存${data.total}件のうち、最新${data.events.length}件を表示しています。`;
}

async function loadSettings() {
  const data = await request("/api/settings");
  state.settings = data.settings;
  for (const input of $("#settings-form").querySelectorAll('input[type="checkbox"]')) {
    input.checked = Boolean(state.settings[input.name]);
  }
  $("#search-personalized").checked = state.settings.personalized_search;
  $("#key-status").textContent = data.credential_error || (data.youtube_configured ? "APIキーは設定済みです。" : "APIキーは未設定です。");
  $("#key-delete").disabled = !data.youtube_configured;
  $("#data-directory").textContent = "このPCの保存先：" + data.data_directory;
  $("#app-version").textContent = "v" + data.app_version;
  $("#settings-title").textContent = state.settings.onboarding_complete ? "設定" : "はじめに：このPCの設定";
  $("#navigation").hidden = !state.settings.onboarding_complete;
  return data;
}

async function route() {
  if (!state.initialized) return;
  const requested = location.hash.slice(1) || "home";
  const view = state.settings.onboarding_complete && ["home", "search", "liked", "saved", "history", "settings"].includes(requested)
    ? requested : "settings";
  for (const controller of controllers.values()) controller.abort();
  if (cards.player.dialog.open) cards.player.dialog.close();
  state.view = view;
  for (const section of document.querySelectorAll(".view")) section.hidden = true;
  $("#view-" + (["liked", "saved"].includes(view) ? "library" : view)).hidden = false;
  for (const link of document.querySelectorAll("#navigation a")) {
    if (link.hash === "#" + view) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
  if (view === "home") await loadHome();
  if (["liked", "saved"].includes(view)) await loadLibrary();
  if (view === "history") await loadHistory();
  if (view === "settings") await loadSettings();
}

function bind() {
  window.addEventListener("hashchange", () => void safely(route));
  $("#home-refresh").addEventListener("click", event => void safely(() => loadHome({ manual: true }), event.currentTarget));
  $("#home-more").addEventListener("click", event => void safely(() => loadHome({ page: state.home.next_page }), event.currentTarget));
  for (const id of ["#home-target", "#home-genre"]) $(id).addEventListener("change", () => void safely(() => loadHome()));
  $("#search-form").addEventListener("submit", event => {
    event.preventDefault();
    void safely(() => executeSearch(), event.submitter);
  });
  $("#search-more").addEventListener("click", event => void safely(() => executeSearch(state.search.next_cursor), event.currentTarget));
  $("#search-retry").addEventListener("click", event => void safely(() => executeSearch(state.search.retry_cursor), event.currentTarget));
  $("#library-more").addEventListener("click", event => void safely(() => loadLibrary(state.library.next_page), event.currentTarget));
  $("#history-refresh").addEventListener("click", event => void safely(loadHistory, event.currentTarget));
  $("#takeout-import").addEventListener("click", event => void safely(async () => {
    const file = $("#takeout-file").files[0];
    if (!file || file.size > 10 * 1024 * 1024) throw new Error("10MiB以内の視聴履歴JSONを選んでください。");
    const data = await request("/api/history/import", { method: "POST", body: await file.text() });
    notify(`${data.added}件を取り込みました。重複${data.duplicates}件、対象外${data.skipped}件。`);
    $("#takeout-file").value = "";
    await loadHistory();
  }, event.currentTarget));
  $("#history-delete").addEventListener("click", event => void safely(async () => {
    if (!confirm("このアプリの履歴を削除します。いいね・保存と、元サイトの履歴は残ります。削除しますか？")) return;
    await request("/api/history", { method: "DELETE" });
    state.home = null;
    state.search = null;
    $("#home-grid").replaceChildren();
    $("#search-grid").replaceChildren();
    $("#search-more").hidden = true;
    $("#search-retry").hidden = true;
    await loadHistory();
    notify("履歴を削除しました。いいね・保存は残っています。");
  }, event.currentTarget));
  $("#key-save").addEventListener("click", event => void safely(async () => {
    const input = $("#api-key");
    if (!input.value.trim()) throw new Error("APIキーを入力してください。");
    await send("/api/settings/youtube-key", { key: input.value.trim() }, "PUT");
    input.value = "";
    await loadSettings();
    notify("接続を確認し、APIキーを保存しました。");
  }, event.currentTarget));
  $("#key-delete").addEventListener("click", event => void safely(async () => {
    if (!confirm("このPCに保存したAPIキーを削除しますか？ 履歴・いいね・保存は残ります。")) return;
    await request("/api/settings/youtube-key", { method: "DELETE" });
    await loadSettings();
    notify("APIキーを削除しました。");
  }, event.currentTarget));
  $("#settings-form").addEventListener("submit", event => {
    event.preventDefault();
    void safely(async () => {
      const values = { onboarding_complete: true };
      for (const input of event.target.querySelectorAll('input[type="checkbox"]')) values[input.name] = input.checked;
      const data = await send("/api/settings", values, "PATCH");
      state.settings = data.settings;
      $("#navigation").hidden = false;
      notify("設定を保存しました。");
      if (location.hash === "#home") await route();
      else location.hash = "home";
    }, event.submitter);
  });
  $("#legacy-preview").addEventListener("click", event => void safely(async () => {
    const file = $("#legacy-file").files[0];
    if (!file || file.size > 50 * 1024 * 1024) throw new Error("50MiB以内の旧版の履歴DBを選んでください。");
    const token = localStorage.getItem("vcs-history-token") || "";
    if (!/^[a-f0-9]{64}$/.test(token)) throw new Error("旧版を使った同じブラウザ・127.0.0.1:8000で開いてください。本人の識別情報が見つかりません。");
    state.migration = await request("/api/migration/legacy", { method: "POST", body: file,
      headers: { "Content-Type": "application/octet-stream", "X-Legacy-Token": token } });
    $("#legacy-status").textContent = `本人の履歴${state.migration.total}件。取り込み対象${state.migration.eligible}件、期限切れ等の対象外${state.migration.excluded}件です。原本は変更しません。`;
    $("#legacy-commit").hidden = false;
  }, event.currentTarget));
  $("#legacy-commit").addEventListener("click", event => void safely(async () => {
    const data = await send("/api/migration/legacy", { ticket: state.migration.ticket });
    $("#legacy-commit").hidden = true;
    $("#legacy-status").textContent = `${data.added}件を取り込みました。重複${data.duplicates}件。原本は残しています。`;
    await historyCount();
  }, event.currentTarget));
  $("#app-quit").addEventListener("click", event => void safely(async () => {
    await send("/api/app/quit", {});
    state.initialized = false;
    cards.player.stop();
    for (const controller of controllers.values()) controller.abort();
    $("#navigation").hidden = true;
    for (const section of document.querySelectorAll(".view")) section.hidden = true;
    notify("アプリを終了しました。このタブを閉じられます。次回は起動用ファイルから開いてください。");
  }, event.currentTarget));
  window.addEventListener("focus", () => void safely(async () => {
    if (!state.initialized || state.view !== "home") return;
    const data = await request("/api/settings");
    state.settings = data.settings;
    if (state.home && data.generation !== state.home.generation) await loadHome({ auto: false });
  }));
}

void safely(async () => {
  await initialize();
  await loadSettings();
  await historyCount();
  bind();
  state.initialized = true;
  notify("");
  await route();
});
