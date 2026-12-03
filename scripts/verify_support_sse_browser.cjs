// Run through playwright-cli run-code --filename. No request routes or fake fetch.
async (page) => {
  const assert = (condition, message) => { if (!condition) throw new Error(message); };
  const output = "output/playwright/support-sse-tail";
  const origin = new URL(page.url()).origin;
  const state = async () => (await page.request.get(`${origin}/__sse_test__/state`)).json();
  const waitForState = async (predicate, label) => {
    const deadline = Date.now() + 15000;
    while (Date.now() < deadline) {
      const value = await state();
      if (predicate(value)) return value;
      await page.waitForTimeout(100);
    }
    throw new Error(`Timed out: ${label}`);
  };
  const initial = await state();
  await page.getByRole("textbox", { name: "用户名", exact: true }).fill(initial.username);
  await page.getByRole("textbox", { name: "密码", exact: true }).fill("sse-browser-fixture-password");
  await page.getByRole("button", { name: "登录", exact: true }).click();
  await page.getByRole("heading", { name: "SSE 网络恢复验收夹具", exact: true }).waitFor();
  await waitForState(value => value.subscriptions.length === 1, "first native SSE request");
  assert((await page.request.post(`${origin}/__sse_test__/publish`)).ok(), "publish failed");
  await page.getByText(initial.answer, { exact: true }).waitFor();
  await waitForState(value => value.cut_count === 1, "transport reset");
  assert((await page.request.post(`${origin}/__sse_test__/finish`)).ok(), "finish failed");
  await page.getByText("工具调用（1）", { exact: false }).waitFor();
  await page.waitForFunction(() => document.querySelector('[aria-label="取消运行"]')?.disabled);
  const final = await waitForState(value => value.subscriptions.length >= 2 && value.finished, "native SSE reconnect");
  const replay = final.subscriptions[1];
  assert(replay.after_seq === 4 && replay.last_event_id === "4", "reconnect must resume at finalized seq=4");
  assert(final.subscriptions.every(item => item.bearer_present), "SSE missing bearer");
  assert(replay.delivered.some(item => item.seq === 6 && item.type === "run.completed"), "terminal event not sent on reconnect");
  assert(await page.getByText(initial.answer, { exact: true }).count() === 1, "duplicated answer");
  assert(final.snapshot.messages.filter(item => item.role === "assistant").length === 1, "duplicated persisted answer");
  assert(final.snapshot.runs[0].status === "completed" && final.snapshot.runs[0].last_seq === 6, "snapshot tail mismatch");
  const downloadPending = page.waitForEvent("download");
  await page.getByRole("button", { name: "下载 HTML 报告" }).click();
  const download = await downloadPending;
  await download.saveAs(`${output}/report.html`);
  assert(await download.failure() === null, "browser download failed");
  const report = await page.evaluate(async (runId) => {
    const response = await fetch(`/api/v2/runs/${runId}/reports/1/download?format=html`, {
      headers: { Authorization: `Bearer ${sessionStorage.getItem("techresearch_token")}` },
    });
    if (!response.ok) throw new Error(`report HTTP ${response.status}`);
    return response.text();
  }, final.run_id);
  assert(report.includes(initial.answer), "download lost persisted answer");
  await page.screenshot({ path: `${output}/before-reload.png`, fullPage: true });
  await page.reload();
  await page.getByText(initial.answer, { exact: true }).waitFor();
  assert(await page.getByText(initial.answer, { exact: true }).count() === 1, "reload duplicated answer");
  assert(await page.getByRole("button", { name: "取消运行" }).isDisabled(), "reload lost terminal status");
  const reloaded = await state();
  assert(reloaded.subscriptions.length === final.subscriptions.length, "terminal snapshot should not restart SSE");
  await page.screenshot({ path: `${output}/after-reload.png`, fullPage: true });
  const recorded = await page.request.post(`${origin}/__sse_test__/record`, { data: {
    scope: final.scope, run_id: final.run_id, cut_count: final.cut_count,
    subscriptions: final.subscriptions, persisted_status: final.snapshot.runs[0].status,
    persisted_last_seq: final.snapshot.runs[0].last_seq, answer: initial.answer,
    answer_count: 1, reload_count: 1, report_download_verified: true,
    model_acceptance: "not_performed", fixtures_only: true,
  } });
  assert(recorded.ok(), "evidence write failed");
  console.log("PASS: native SSE reconnected at seq=4, drained seq=6, reloaded and exported persisted answer");
}
