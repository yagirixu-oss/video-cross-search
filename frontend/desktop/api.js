/* API通信を一か所へまとめ、起動券・Cookie・エラーを画面から分離する。 */
let csrf = "";
const requestListeners = new Set();

export function subscribeRequests(listener) {
  requestListeners.add(listener);
  return () => requestListeners.delete(listener);
}

export async function request(path, options = {}) {
  const { acceptStatuses = [], timeout = 15000, signal, ...fetchOptions } = options;
  const controller = new AbortController();
  const abort = () => controller.abort();
  if (signal?.aborted) abort();
  signal?.addEventListener("abort", abort, { once: true });
  const timer = setTimeout(abort, timeout);
  try {
    const response = await fetch(path, {
      ...fetchOptions,
      credentials: "same-origin",
      signal: controller.signal,
      headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf, ...fetchOptions.headers }
    });
    const data = await response.json();
    if (!response.ok && !acceptStatuses.includes(response.status)) {
      const message = data.error?.message || data.detail?.message || (typeof data.detail === "string" ? data.detail : "操作に失敗しました。入力と接続を確認してください。");
      const error = new Error(message);
      error.status = response.status;
      error.latest = data.detail?.latest;
      throw error;
    }
    return data;
  } catch (error) {
    if (error.name === "AbortError") {
      if (signal?.aborted) throw error;
      throw new Error("応答が時間内に返りませんでした。少し待って再試行してください。");
    }
    if (error instanceof TypeError) throw new Error("アプリに接続できません。起動用ファイルから開き直してください。");
    throw error;
  } finally {
    clearTimeout(timer);
    signal?.removeEventListener("abort", abort);
    for (const listener of requestListeners) listener(path);
  }
}

export async function initialize() {
  const fragment = new URLSearchParams(location.hash.slice(1));
  const token = fragment.get("launch");
  if (token) history.replaceState(null, "", location.pathname);
  const data = token
    ? await request("/api/session", { method: "POST", body: JSON.stringify({ token }) })
    : await request("/api/session");
  csrf = data.csrf_token;
  const expected = document.querySelector('meta[name="app-version"]').content;
  if (data.app_version !== expected) throw new Error("画面とアプリの版が異なります。画面を再読み込みしてください。");
  if (data.asset_version !== document.querySelector('meta[name="asset-version"]').content) {
    throw new Error("画面のファイルが更新されました。再読み込みしてください。");
  }
  return data;
}

export function send(path, body, method = "POST", options = {}) {
  return request(path, { ...options, method, body: JSON.stringify(body) });
}

export function query(path, values) {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(values)) {
    if (value !== null && value !== undefined) params.set(key, String(value));
  }
  return path + "?" + params.toString();
}
