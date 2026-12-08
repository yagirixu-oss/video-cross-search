/* 外部サイトやプレーヤーから戻っても、閲覧中のホームを先頭へ戻さない。 */
export async function synchronizeHomeFocus(state, readSettings, reloadHome) {
  if (!state.initialized || state.view !== "home" || !state.home) return;
  const displayedHome = state.home;
  const data = await readSettings();

  // 応答待ちに画面移動・追加表示・終了があった場合、古い確認結果を適用しない。
  if (!state.initialized || state.view !== "home" || state.home !== displayedHome) return;
  state.settings = data.settings;

  // 通常の履歴追加は次の明示的な表示・更新で反映する。
  // 削除、推薦設定変更、キー変更などは古い候補を残さない。
  if (data.home_reset_generation !== displayedHome.home_reset_generation) {
    await reloadHome();
  }
}
