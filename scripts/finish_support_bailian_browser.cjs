// Continue the same actual browser run after the cancelled-snapshot render wait.
async (page) => {
  const origin = new URL(page.url()).origin;
  const state = async () => (await page.request.get(`${origin}/__live_browser__/state`)).json();
  const assert = (value, message) => { if (!value) throw new Error(message); };
  const initial = await state();
  assert(initial.executions.length === 3 && initial.executions[0].status === "controlled_provider_cut", "unexpected actual browser phase");
  const output = initial.output.replaceAll("\\", "/");
  const firstId = initial.executions[0].run_id;
  const cancelId = initial.executions[2].run_id;
  const run = (value, id) => value.snapshot.runs.find(item => item.id === id);
  const answers = (value, id) => value.snapshot.messages.filter(item => item.role === "assistant" && item.run_id === id);
  const firstAnswers = answers(initial, firstId);
  const cancelledText = answers(initial, cancelId).at(-1)?.content;
  assert(run(initial, firstId).attempt === 2 && firstAnswers.length === 2 && firstAnswers[0].id !== firstAnswers[1].id, "attempt separation lost");
  assert(run(initial, cancelId).status === "cancelled" && cancelledText.length >= 80, "actual cancellation evidence missing");
  const cut = initial.subscriptions.find(item => item.cut);
  const cutSeq = cut?.events.at(-1)?.seq;
  assert(cutSeq && initial.cut_count === 1, "native socket cut missing");
  assert(initial.subscriptions.some(item => item.after_seq === cutSeq && item.last_event_id === String(cutSeq)
    && item.events.some(event => event.type === "message.delta")), "automatic reconnect cursor proof missing");
  assert(initial.subscriptions.some(item => item.after_seq > cutSeq && item.events.some(event => event.type === "message.delta")
    && item.events.some(event => ["run.partial", "run.completed"].includes(event.type))), "refresh during actual generation proof missing");
  const downloads = [];
  const download = async (format, label, text) => {
    const pending = page.waitForEvent("download", { timeout: 30000 });
    const reportResponse = page.waitForResponse(r => r.request().method() === "POST" && /\/reports$/.test(new URL(r.url()).pathname));
    await page.getByRole("button", { name: format === "md" ? "下载 Markdown 报告" : "下载 HTML 报告", exact: true }).click();
    const response = await reportResponse;
    assert(response.ok() && (await response.json()).markdown.includes(text), "report body changed");
    const file = await pending;
    const path = `${output}/${label}.${format}`;
    await file.saveAs(path);
    assert(await file.failure() === null, "native download failed");
    downloads.push({ path, format });
  };
  await page.reload();
  await page.getByText(cancelledText, { exact: true }).waitFor({ timeout: 15000 });
  assert(await page.getByText(cancelledText, { exact: true }).count() === 1, "cancelled snapshot duplicated text");
  assert(await page.getByRole("button", { name: "取消运行", exact: true }).isDisabled(), "cancelled snapshot still active");
  await page.getByRole("button", { name: "查看引用", exact: true }).last().click();
  await page.locator(".support-citations").waitFor({ state: "visible" });
  const quotes = await page.locator(".support-citations blockquote").allTextContents();
  assert(firstAnswers[1].citations.every(item => quotes.includes(item.quote)), "saved citations differ in browser");
  await page.screenshot({ path: `${output}/citation-quotes-verified.png`, fullPage: true });
  await page.getByRole("button", { name: "关闭", exact: true }).click();
  await download("md", "cancelled-after-refresh", cancelledText);
  await download("html", "cancelled-after-refresh", cancelledText);
  const retryResponse = page.waitForResponse(r => r.request().method() === "POST" && r.url().endsWith(`/runs/${cancelId}/retry`));
  await page.getByRole("button", { name: "重新尝试", exact: true }).click();
  const response = await retryResponse;
  assert(response.status() === 202, "retry rejected");
  const accepted = await response.json();
  assert(accepted.run_id !== cancelId, "retry reused cancelled identity");
  assert((await page.request.post(`${origin}/__live_browser__/execute`, { data: { run_id: accepted.run_id } })).status() === 202, "actual retry worker not scheduled");
  const deadline = Date.now() + 180000;
  let final;
  while (Date.now() < deadline) {
    final = await state();
    if (["partial", "completed"].includes(run(final, accepted.run_id)?.status) && final.executions[3]?.status === "finished") break;
    await page.waitForTimeout(200);
  }
  assert(final.executions[3]?.status === "finished", "retry did not finish");
  const retried = answers(final, accepted.run_id).at(-1);
  assert(retried?.content.length >= 200 && retried.citations.length > 0, "retry lost actual answer or citations");
  assert(answers(final, cancelId).at(-1).content === cancelledText, "retry changed cancelled model text");
  assert(run(final, accepted.run_id).parent_run_id === cancelId, "retry parent identity missing");
  await page.waitForFunction(() => document.querySelector('[aria-label="取消运行"]')?.disabled, null, { timeout: 15000 });
  await download("md", "retried-final", retried.content);
  await download("html", "retried-final", retried.content);
  await page.screenshot({ path: `${output}/completed-recovery.png`, fullPage: true });
  const checks = { actual_model_prefix_preserved: true, refresh_during_actual_generation: true,
    native_socket_reconnect_and_final_tail: true, resume_kept_attempts_separate: true,
    current_citation_quotes_match: true, cancelled_real_generation_preserved: true,
    retry_created_independent_real_answer: true, snapshot_after_cancel_deduplicated: true };
  const evidence = { checks, downloads, conversation_id: initial.conversation_id,
    interrupted_run_id: firstId, cancelled_run_id: cancelId, retry_run_id: accepted.run_id,
    resumed_run_status: run(final, firstId).status, retry_run_status: run(final, accepted.run_id).status,
    scope: final.scope, cut_count: final.cut_count, subscription_count: final.subscriptions.length,
    continuation: "Same run after expected-completed timeout and a corrected asynchronous snapshot-render wait; earlier CLI failures retained.",
    actual_model_calls: true, formal_quality_evaluation: false, human_review_performed: false };
  assert((await page.request.post(`${origin}/__live_browser__/record`, { data: evidence })).ok(), "record failed");
  assert((await page.request.post(`${origin}/__live_browser__/shutdown`)).ok(), "worker not yet drained");
  console.log(JSON.stringify({ status: "passed_real_model_browser_recovery", checks,
    resumed_run_status: evidence.resumed_run_status, retry_run_status: evidence.retry_run_status }));
}
