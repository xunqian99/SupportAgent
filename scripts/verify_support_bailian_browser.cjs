// Real model text, native product HTTP, native browser SSE and downloads.
async (page) => {
  const origin = new URL(page.url()).origin;
  const assert = (value, message) => { if (!value) throw new Error(message); };
  const state = async () => (await page.request.get(`${origin}/__live_browser__/state`)).json();
  const initial = await state();
  const output = initial.output.replaceAll("\\", "/");
  const checks = {};
  const wait = async (predicate, label, timeout = 180000) => {
    const until = Date.now() + timeout;
    while (Date.now() < until) {
      const value = await state();
      if (predicate(value)) return value;
      await page.waitForTimeout(200);
    }
    throw new Error(`Timed out: ${label}`);
  };
  const run = (value, id) => value.snapshot.runs.find(item => item.id === id);
  const answers = (value, id) => value.snapshot.messages.filter(item => item.run_id === id && item.role === "assistant");
  const execute = async (runId) => {
    const response = await page.request.post(`${origin}/__live_browser__/execute`, { data: { run_id: runId } });
    assert(response.status() === 202, `actual worker not scheduled: ${response.status()}`);
  };
  const stopped = async () => page.waitForFunction(() => document.querySelector('[aria-label="取消运行"]')?.disabled, null, { timeout: 15000 });
  const download = async (format, label, expected) => {
    const pending = page.waitForEvent("download", { timeout: 30000 });
    const response = page.waitForResponse(r => r.request().method() === "POST" && /\/reports$/.test(new URL(r.url()).pathname));
    await page.getByRole("button", { name: format === "md" ? "下载 Markdown 报告" : "下载 HTML 报告", exact: true }).click();
    const reportResponse = await response;
    assert(reportResponse.ok(), "report generation failed");
    const report = await reportResponse.json();
    assert(report.markdown.includes(expected), "report lost persisted model text");
    const file = await pending;
    await file.saveAs(`${output}/${label}.${format}`);
    assert(await file.failure() === null, "native download failed");
    return { path: `${output}/${label}.${format}`, report_id: report.id, format };
  };
  await page.evaluate(token => sessionStorage.setItem("techresearch_token", token), initial.token);
  await page.reload();
  await page.getByRole("heading", { name: "真实模型流式恢复验收", exact: true }).waitFor();
  const downloads = [];
  let first, old;
  if (initial.executions.length === 0) {
  const question = "请先检索知识库中的Celery官方文档，详细解释worker消费队列如何与生产者路由对应、怎样使用定向inspect检查，以及没有结果时的证据边界。按三个部分写约1200字，每个资料事实引用本轮目录。这是文档问答，不查询当前环境。";
  const accepted = page.waitForResponse(r => r.request().method() === "POST" && r.url().endsWith(`/conversations/${initial.conversation_id}/messages`));
  await page.getByRole("textbox", { name: "输入问题", exact: true }).fill(question);
  await page.getByRole("button", { name: "发送", exact: true }).click();
  const firstResponse = await accepted;
  assert(firstResponse.status() === 202, "first message rejected");
  first = await firstResponse.json();
  await execute(first.run_id);
  const interrupted = await wait(value => value.executions[0] && value.executions[0].status !== "running", "real provider cut saved");
  assert(interrupted.executions[0].status === "controlled_provider_cut" && run(interrupted, first.run_id)?.status === "failed", "first run never reached the intended real stream cut");
  old = answers(interrupted, first.run_id)[0];
  assert(old?.status === "partial" && old.content.length >= 160, "real model prefix not persisted");
  await stopped();
  downloads.push(await download("md", "interrupted-attempt-1", old.content));
  await page.screenshot({ path: `${output}/interrupted.png`, fullPage: true });
  checks.actual_model_prefix_preserved = true;

  const resumedResponse = page.waitForResponse(r => r.request().method() === "POST" && r.url().endsWith(`/runs/${first.run_id}/resume`));
  await page.getByRole("button", { name: "继续原运行", exact: true }).click();
  assert((await resumedResponse).status() === 202, "resume rejected");
  await execute(first.run_id);
  const streaming = await wait(value => {
    const cut = value.subscriptions.find(item => item.cut);
    const seq = cut?.events.at(-1)?.seq;
    const reconnected = seq && value.subscriptions.some(item => !item.cut && item.run_id === first.run_id
      && item.after_seq === seq && item.last_event_id === String(seq) && item.events.some(e => e.type === "message.delta"));
    return value.cut_count === 1 && reconnected && run(value, first.run_id)?.attempt === 2
      && run(value, first.run_id)?.status === "running" && answers(value, first.run_id).some(item => item.id !== old.id && item.content.length >= 200);
  }, "resumed real model stream and automatic SSE reconnect before refresh");
  const fresh = answers(streaming, first.run_id).find(item => item.id !== old.id);
  assert(answers(streaming, first.run_id).find(item => item.id === old.id)?.content === old.content, "attempt 1 changed");
  await page.screenshot({ path: `${output}/streaming-after-socket-cut.png`, fullPage: true });
  await page.reload();
  await page.getByText(fresh.content, { exact: true }).waitFor({ timeout: 15000 }).catch(async () => {
    // The persisted prefix may have grown during navigation; inspect actual text.
    assert((await page.locator(".support-thread").innerText()).includes(fresh.content), "refresh lost saved prefix");
  });
  checks.refresh_during_actual_generation = true;
  } else {
    assert(initial.executions.length === 2 && initial.executions[0].status === "controlled_provider_cut"
      && initial.executions[1].status === "finished", "unexpected saved browser phase");
    first = { run_id: initial.executions[0].run_id };
    assert(initial.executions[1].run_id === first.run_id && run(initial, first.run_id)?.attempt === 2, "saved resume identity mismatch");
    old = answers(initial, first.run_id)[0];
    assert(old?.status === "partial" && old.content.length >= 160, "saved first model prefix missing");
    const priorCut = initial.subscriptions.find(item => item.cut);
    const cutSeq = priorCut?.events.at(-1)?.seq;
    assert(cutSeq && initial.subscriptions.some(item => item.after_seq === cutSeq && item.last_event_id === String(cutSeq)
      && item.events.some(event => event.type === "message.delta")), "saved automatic reconnect proof missing");
    assert(initial.subscriptions.some(item => item.after_seq > cutSeq && item.events.some(event => event.type === "message.delta")
      && item.events.some(event => ["run.completed", "run.partial"].includes(event.type))), "saved refresh while generation was active missing");
    checks.actual_model_prefix_preserved = true;
    checks.refresh_during_actual_generation = true;
    checks.continued_after_terminal_expectation_timeout = true;
    downloads.push({ path: `${output}/interrupted-attempt-1.md`, format: "md" });
  }
  const finished = await wait(value => ["completed", "partial"].includes(run(value, first.run_id)?.status) && value.executions.length >= 2 && value.executions[1].status === "finished", "resumed generation reached terminal state");
  const current = answers(finished, first.run_id).find(item => item.id !== old.id);
  assert(current?.status === run(finished, first.run_id).status && current.citations.length > 0, "resumed answer or citations missing");
  assert(answers(finished, first.run_id).find(item => item.id === old.id)?.content === old.content, "old prefix was rewritten");
  const cut = finished.subscriptions.find(item => item.cut);
  const tail = finished.subscriptions.filter(item => item.run_id === first.run_id && item.after_seq >= cut.events.at(-1).seq);
  assert(tail.length > 0 && tail.some(item => item.events.some(e => e.type === `run.${run(finished, first.run_id).status}`)), "native reconnect did not drain terminal event");
  assert(finished.subscriptions.every(item => item.bearer_present), "SSE authentication missing");
  await stopped();
  downloads.push(await download("md", "resumed-attempt-2", current.content));
  downloads.push(await download("html", "resumed-attempt-2", current.content));
  await page.reload();
  await page.getByText(current.content, { exact: true }).waitFor();
  assert(await page.getByText(current.content, { exact: true }).count() === 1, "snapshot duplicated final answer");
  await page.getByRole("button", { name: "查看引用", exact: true }).last().click();
  await page.locator(".support-citations").waitFor({ state: "visible" });
  const displayedQuotes = await page.locator(".support-citations blockquote").allTextContents();
  assert(current.citations.every(citation => displayedQuotes.includes(citation.quote)), "citation drawer differs from persisted evidence");
  await page.screenshot({ path: `${output}/saved-citation-quotes.png`, fullPage: true });
  await page.getByRole("button", { name: "关闭", exact: true }).click();
  checks.current_citation_quotes_match = true;
  checks.native_socket_reconnect_and_final_tail = true;
  checks.resume_kept_attempts_separate = true;

  const secondResponse = page.waitForResponse(r => r.request().method() === "POST" && r.url().endsWith(`/conversations/${initial.conversation_id}/messages`));
  await page.getByRole("textbox", { name: "输入问题", exact: true }).fill("请重新检索当前知识库，详细解释Celery任务的soft和hard time limit、expires与result_expires的区别，写约1200字并引用本轮资料。只回答文档问题，不查询环境。");
  await page.getByRole("button", { name: "发送", exact: true }).click();
  const second = await (await secondResponse).json();
  await execute(second.run_id);
  await wait(value => run(value, second.run_id)?.status === "running" && answers(value, second.run_id).some(item => item.content.length >= 80), "second actual model stream");
  await page.getByRole("button", { name: "取消运行", exact: true }).click();
  const cancelled = await wait(value => run(value, second.run_id)?.status === "cancelled" && value.executions[2]?.status !== "running", "cancel actual model");
  const cancelledText = answers(cancelled, second.run_id).at(-1)?.content;
  assert(cancelledText?.length >= 80 && answers(cancelled, second.run_id).at(-1).status === "partial", "cancelled model prefix missing");
  await stopped();
  downloads.push(await download("md", "cancelled", cancelledText));
  await page.reload();
  await page.getByText(cancelledText, { exact: true }).waitFor({ timeout: 15000 });
  assert((await page.locator(".support-thread").innerText()).includes(cancelledText), "refresh lost cancelled model text");
  checks.cancelled_real_generation_preserved = true;

  const retryResponse = page.waitForResponse(r => r.request().method() === "POST" && r.url().endsWith(`/runs/${second.run_id}/retry`));
  await page.getByRole("button", { name: "重新尝试", exact: true }).click();
  const retryHttp = await retryResponse;
  assert(retryHttp.status() === 202, "retry rejected");
  const retried = await retryHttp.json();
  assert(retried.run_id !== second.run_id, "retry reused cancelled run identity");
  await execute(retried.run_id);
  const final = await wait(value => ["completed", "partial"].includes(run(value, retried.run_id)?.status) && value.executions[3]?.status === "finished", "retry actual model reached terminal state");
  assert(answers(final, second.run_id).at(-1).content === cancelledText, "retry changed cancelled text");
  const retriedText = answers(final, retried.run_id).at(-1).content;
  await stopped();
  downloads.push(await download("html", "retried", retriedText));
  await page.screenshot({ path: `${output}/completed-recovery.png`, fullPage: true });
  checks.retry_created_independent_real_answer = true;
  const evidence = { checks, downloads, conversation_id: initial.conversation_id,
    interrupted_run_id: first.run_id, cancelled_run_id: second.run_id, retry_run_id: retried.run_id,
    scope: final.scope, subscription_count: final.subscriptions.length, cut_count: final.cut_count,
    resumed_run_status: run(final, first.run_id).status, retry_run_status: run(final, retried.run_id).status,
    actual_model_calls: true, formal_quality_evaluation: false, human_review_performed: false };
  assert((await page.request.post(`${origin}/__live_browser__/record`, { data: evidence })).ok(), "browser evidence not saved");
  assert((await page.request.post(`${origin}/__live_browser__/shutdown`)).ok(), "server still has active worker");
  console.log(JSON.stringify({ status: "passed_real_model_browser_recovery", checks }));
}
