// playwright-cli run-code --filename; native UI/HTTP only, no page.route/fetch mocks.
// Open fixture URL first. ?b06_phase=core (default), transport or epoch selects a
// bounded independent section. Run only after B06 component gates are complete.
async (page) => {
  const assert = (value, message) => { if (!value) throw new Error(message); };
  const origin = new URL(page.url()).origin;
  const phase = new URL(page.url()).searchParams.get("b06_phase") || "core";
  const control = async (path, data = {}) => {
    const response = await page.request.post(`${origin}/__b06_test__/${path}`, { data, timeout: 15000 });
    assert(response.ok(), `fixture control ${path}: HTTP ${response.status()}`);
    return response.json();
  };
  const state = async () => {
    const response = await page.request.get(`${origin}/__b06_test__/state`, { timeout: 15000 });
    assert(response.ok(), `fixture state HTTP ${response.status()}`);
    return response.json();
  };
  const waitForState = async (predicate, label, milliseconds = 20000) => {
    const deadline = Date.now() + milliseconds;
    while (Date.now() < deadline) {
      const value = await state();
      if (predicate(value)) return value;
      await page.waitForTimeout(100);
    }
    throw new Error(`Timed out: ${label}`);
  };
  const evidence = { phase, scope: "real product HTTP/PG/browser; scripted model, no broker/model quality claim", status: "running", checks: {} };
  const savedReports = new Map();
  const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
  const canonicalBody = (body) => JSON.stringify(Object.fromEntries(Object.keys(body).sort().map(key => [key, body[key]])));
  // Capture rendered DOM before locating controls; selectors use actual ARIA and
  // text exposed by the unmodified production bundle.
  evidence.initial_dom = await page.locator("body").innerText();
  const initial = await state();
  const output = initial.output_dir;
  const suffix = () => `${phase}-${Date.now()}`;
  const select = async (name) => {
    await page.getByRole("button", { name: initial.cases[name].title, exact: true }).click({ timeout: 10000 });
    await page.getByRole("heading", { name: initial.cases[name].title, exact: true }).waitFor({ timeout: 15000 });
  };
  const requests = (value, operation, runId) => value.requests.filter(row => row.operation === operation && row.run_id === runId);
  const messageFor = (value, name, runId) => value.cases[name].snapshot.messages.filter(row => row.role === "assistant" && (!runId || row.run_id === runId));
  const assertStopped = async () => {
    await page.waitForFunction(() => document.querySelector('button[aria-label="取消运行"]')?.disabled, null, { timeout: 15000 });
    assert(await page.getByRole("button", { name: "取消运行", exact: true }).isDisabled(), "UI did not apply run terminal state");
  };
  const report = async (runId, attempt, format, label) => {
    const pending = page.waitForEvent("download", { timeout: 15000 });
    await page.getByRole("button", { name: format === "md" ? "下载 Markdown 报告" : "下载 HTML 报告", exact: true }).click();
    const download = await pending;
    const path = `${output}/${label}-${suffix()}.${format}`;
    await download.saveAs(path);
    assert(await download.failure() === null, "native report download failed");
    const current = await state();
    const matching = current.requests.filter(row => row.operation === "report" && row.run_id === runId);
    const key = `workbench:${runId}:attempt:${attempt}:report`;
    assert(matching.length && matching[matching.length - 1].body.operation_key === key, "report key omitted actual attempt");
    const reports = current.reports[runId] || [];
    assert(reports.filter(item => item.operation_key === key).length === 1, "same-attempt formats did not reuse one report");
    const savedReport = reports.find(item => item.operation_key === key);
    const serialized = JSON.stringify(savedReport);
    assert(!savedReports.has(key) || savedReports.get(key) === serialized, "a saved report changed on repeated download");
    savedReports.set(key, serialized);
    evidence.downloads = [...(evidence.downloads || []), { run_id: runId, attempt, format, path, key }];
  };
  const retryUnknownSubmission = async (name, operation, button) => {
    const runId = initial.cases[name].run_id;
    await control("arm", { kind: "lost_control_response", operation, run_id: runId });
    await page.getByRole("button", { name: button, exact: true }).click();
    const uncertain = await waitForState(value => requests(value, operation, runId).some(row => row.response_dropped), `${operation} committed before response loss`);
    const first = requests(uncertain, operation, runId)[0];
    assert(first.status === 202 && first.accepted && first.response_dropped, "response loss must happen after genuine acceptance");
    assert(uuid.test(first.body.client_request_id), "control request did not use UUID identity");
    assert(Object.keys(first.body).sort().join(",") === (operation === "resume" ? "client_request_id,expected_attempt" : "client_request_id"), "unexpected control request fields");
    if (operation === "resume") assert(first.body.expected_attempt === 1, "resume used a changed initial attempt");
    await page.getByRole("button", { name: button, exact: true }).waitFor({ state: "visible", timeout: 15000 });
    await page.waitForFunction((label) => {
      const element = [...document.querySelectorAll("button")].find(item => item.getAttribute("aria-label") === label || item.textContent?.trim() === label);
      return element && !element.disabled;
    }, button, { timeout: 15000 });
    await page.getByRole("button", { name: button, exact: true }).click();
    const replay = await waitForState(value => requests(value, operation, runId).filter(row => row.status === 202).length >= 2, `${operation} explicit idempotent resubmission`);
    const sent = requests(replay, operation, runId);
    assert(sent.length === 2 && canonicalBody(sent[0].body) === canonicalBody(sent[1].body), "uncertain resubmission changed UUID or complete body");
    assert(sent.every(row => row.bearer_present), "control API request omitted bearer header");
    evidence.checks[`${operation}_uncertain_identity_reused`] = true;
    return { accepted: sent[1].accepted, state: replay };
  };
  try {
    await page.waitForFunction(() => document.querySelector('[aria-label="用户名"]') || document.querySelector(".support-conversations button"), null, { timeout: 15000 });
    if (await page.getByRole("textbox", { name: "用户名", exact: true }).isVisible()) {
      await page.getByRole("textbox", { name: "用户名", exact: true }).fill(initial.username);
      await page.getByLabel("密码", { exact: true }).fill(initial.password);
      await page.getByRole("button", { name: "登录", exact: true }).click();
    }
    await page.getByRole("button", { name: initial.cases.resume.title, exact: true }).waitFor({ timeout: 15000 });
    if (phase === "core") {
      await select("resume");
      await page.getByText(initial.answers.resume_old, { exact: true }).waitFor({ timeout: 15000 });
      await report(initial.cases.resume.run_id, 1, "md", "resume-before");
      await report(initial.cases.resume.run_id, 1, "html", "resume-before");
      const resumed = await retryUnknownSubmission("resume", "resume", "继续原运行");
      const accepted = resumed.accepted;
      assert(accepted.run_id === initial.cases.resume.run_id && accepted.from_attempt === 1 && accepted.target_attempt === 2, "resume replaced run or claimed a future attempt");
      assert(resumed.state.cases.resume.resume_requests.length === 1, "duplicate resume authorization");
      const queued = resumed.state.cases.resume.snapshot.runs.find(row => row.id === accepted.run_id);
      assert(queued.status === "queued" && queued.attempt === 1, "accepted resume was shown as already executed");
      await waitForState(value => value.subscriptions.some(row => row.run_id === accepted.run_id && row.after_seq >= accepted.accepted_seq && row.last_event_id === String(row.after_seq)), "subscription after resume accepted_seq");
      await control("arm", { kind: "cut_finalized", run_id: accepted.run_id });
      await control("execute", { run_id: accepted.run_id });
      const finished = await waitForState(value => value.cases.resume.snapshot.runs.find(row => row.id === accepted.run_id)?.status === "completed", "resumed product worker completes");
      await page.getByText(initial.answers.resume_new, { exact: true }).waitFor({ timeout: 15000 });
      await assertStopped();
      const resumeRows = messageFor(finished, "resume", accepted.run_id);
      assert(resumeRows.length === 2 && resumeRows.some(row => row.content === initial.answers.resume_old && row.status === "partial") && resumeRows.some(row => row.content === initial.answers.resume_new && row.status === "completed"), "attempt bodies were lost or concatenated");
      assert(await page.getByText(initial.answers.resume_old, { exact: true }).count() === 1 && await page.getByText(initial.answers.resume_new, { exact: true }).count() === 1, "UI duplicated or overwrote an attempt message");
      const r = finished.cases.resume;
      assert(r.run.attempt === 2 && r.run.first_started_at === initial.cases.resume.run.first_started_at && r.run.tool_calls === initial.cases.resume.run.tool_calls, "resume reset original time or retrieval usage");
      assert(r.events.some(row => row.type === "message.superseded"), "no persisted replacement relationship");
      const citation = resumeRows.find(row => row.status === "completed").citations[0];
      assert(citation?.position_verified && citation.quote && citation.chunk_id, "new message lacks a verified saved-source citation");
      await page.getByRole("button", { name: "查看引用", exact: true }).last().click();
      await page.getByText(citation.quote, { exact: true }).last().waitFor({ timeout: 10000 });
      await page.keyboard.press("Escape");
      const tail = await waitForState(value => value.subscriptions.some(row => row.run_id === accepted.run_id && row.cut_after_finalized) && value.subscriptions.some(row => row.run_id === accepted.run_id && row.delivered.some(event => event.type === "run.completed" && event.attempt === 2)), "native reconnect drains run tail");
      const cut = tail.subscriptions.find(row => row.run_id === accepted.run_id && row.cut_after_finalized);
      const finalSeq = cut.delivered.find(row => row.type === "message.finalized" && row.attempt === 2).seq;
      assert(tail.subscriptions.some(row => row.run_id === accepted.run_id && row.after_seq === finalSeq && row.last_event_id === String(finalSeq)), "native reconnect cursor skipped finalized frame boundary");
      await report(accepted.run_id, 2, "md", "resume-after");
      await report(accepted.run_id, 2, "html", "resume-after");
      assert((await state()).reports[accepted.run_id].length === 2, "attempt report versions collapsed");
      evidence.checks.resume_same_run_separate_messages_and_native_reconnect = true;

      await select("retry");
      await page.getByText(initial.answers.retry_old, { exact: true }).waitFor({ timeout: 15000 });
      const retried = await retryUnknownSubmission("retry", "retry", "重新尝试");
      const child = retried.accepted;
      assert(child.run_id !== initial.cases.retry.run_id && child.parent_run_id === initial.cases.retry.run_id, "retry did not create the correct child run");
      assert(retried.state.cases.retry.children.length === 1, "uncertain retry created multiple children");
      const acceptedChild = retried.state.cases.retry.children[0];
      assert(acceptedChild.attempt === 1 && acceptedChild.first_started_at === null && acceptedChild.decision_calls === 0 && acceptedChild.tool_calls === 0, "new retry budget was not fresh before claim");
      await control("execute", { run_id: child.run_id });
      const done = await waitForState(value => value.cases.retry.children.some(row => row.id === child.run_id && row.status === "completed"), "retry child completes");
      await page.getByText(initial.answers.retry_new, { exact: true }).waitFor({ timeout: 15000 });
      await assertStopped();
      assert(done.cases.retry.run.status === "failed" && done.cases.retry.run.first_started_at === initial.cases.retry.run.first_started_at, "retry mutated its failed parent");
      assert(!((await page.locator('[role="alert"]').allTextContents()).join(" ")).includes(initial.failure_message), "parent failure displayed as current successful child failure");
      await report(child.run_id, 1, "md", "retry-child");
      await report(child.run_id, 1, "html", "retry-child");
      evidence.checks.retry_new_run_new_budget_parent_error_isolated = true;
      await page.screenshot({ path: `${output}/core-${suffix()}.png`, fullPage: true });
      await page.reload();
      await select("retry");
      await page.getByText(initial.answers.retry_new, { exact: true }).waitFor({ timeout: 15000 });
      assert(await page.getByText(initial.answers.retry_new, { exact: true }).count() === 1, "reload duplicated successful child answer");
      evidence.checks.reload_preserves_saved_messages = true;

      await select("timeout");
      await page.getByText(initial.answers.timeout_old, { exact: true }).waitFor({ timeout: 15000 });
      await report(initial.cases.timeout.run_id, 1, "md", "timed-out");
      await report(initial.cases.timeout.run_id, 1, "html", "timed-out");
      const timeoutState = await state();
      const timeoutReport = timeoutState.reports[initial.cases.timeout.run_id][0];
      assert(timeoutReport.data.status === "timed_out" && JSON.stringify(timeoutReport.data).includes(initial.answers.timeout_old), "report did not retain timed_out status and saved body");
      evidence.checks.timed_out_saved_body_exported = true;
      await page.setViewportSize({ width: 390, height: 844 });
      await page.waitForTimeout(400);
      evidence.mobile = await page.evaluate(() => {
        const input = document.querySelector('textarea[aria-label="输入问题"]');
        const rect = input?.getBoundingClientRect();
        return { viewport: innerWidth, scrollWidth: document.documentElement.scrollWidth, inputWidth: rect?.width };
      });
      assert(evidence.mobile.scrollWidth <= 390 && evidence.mobile.inputWidth >= 340, "390px layout overflowed or compressed the input");
      await report(initial.cases.timeout.run_id, 1, "html", "timed-out-mobile");
      await page.screenshot({ path: `${output}/mobile-${suffix()}.png`, fullPage: true });
      await page.setViewportSize({ width: 1440, height: 1000 });
      evidence.checks.mobile_390_input_width_no_overflow_and_report_download = true;
    } else if (phase === "transport") {
      for (const [name, statuses] of [["conflict", [409, 409, 409]], ["missing", [404]]]) {
        const id = initial.cases[name].run_id;
        const before = (await state()).subscriptions.filter(row => row.run_id === id).length;
        await control("arm", { kind: "sse_statuses", run_id: id, statuses });
        await select(name);
        await waitForState(value => value.subscriptions.filter(row => row.run_id === id).length >= before + statuses.length, `native HTTP ${statuses[0]} bound`);
        await page.getByText(statuses[0] === 409 ? /会话状态无法同步.*停止自动重连/ : /运行不存在或已不可访问/).waitFor({ timeout: 15000 });
        await page.waitForTimeout(1600);
        const after = await state();
        assert(after.subscriptions.filter(row => row.run_id === id).length === before + statuses.length, `HTTP ${statuses[0]} continued retrying`);
        assert(await page.evaluate(() => Boolean(sessionStorage.getItem("techresearch_token"))), "404/409 incorrectly logged out the browser");
      }
      evidence.checks.native_409_two_recoveries_then_stop_and_404_keeps_login = true;
    } else if (phase === "epoch") {
      assert(initial.cases.resume.run.status === "completed" && initial.cases.resume.run.attempt === 2, "Run the core browser phase before the epoch phase");
      await select("resume");
      const gate = await control("gate", { conversation_id: initial.cases.resume.conversation_id, response_status: 503 });
      await page.getByRole("button", { name: "刷新会话", exact: true }).click();
      await waitForState(value => value.gates.some(row => row.id === gate.id && row.entered), "old A HTTP response gated");
      await select("retry");
      await select("resume");
      await page.getByText(initial.answers.resume_new, { exact: true }).waitFor({ timeout: 15000 });
      const beforeError = await page.locator('[role="alert"]').allTextContents();
      await control("release", { id: gate.id });
      await waitForState(value => value.gates.some(row => row.id === gate.id && row.released), "old A failure released");
      await page.waitForTimeout(500);
      assert(JSON.stringify(await page.locator('[role="alert"]').allTextContents()) === JSON.stringify(beforeError), "old A failure overwrote current A epoch");
      await page.getByRole("heading", { name: initial.cases.resume.title, exact: true }).waitFor({ timeout: 10000 });
      assert(!((await page.locator("body").innerText()).includes(initial.gate_error)), "late HTTP failure leaked into new epoch");
      evidence.checks.real_A_B_A_old_error_ignored = true;
    } else throw new Error(`Unknown b06_phase ${phase}`);
    const final = await state();
    for (const [key, serialized] of savedReports) {
      const retained = Object.values(final.reports).flat().find(item => item.operation_key === key);
      assert(JSON.stringify(retained) === serialized, "a historical attempt report changed after recovery");
    }
    assert(final.subscriptions.every(row => row.bearer_present && row.last_event_id === String(row.after_seq)), "SSE headers were not persisted-cursor authenticated");
    evidence.status = "passed";
    evidence.final = final;
    evidence.final_dom = await page.locator("body").innerText();
    await page.screenshot({ path: `${output}/${suffix()}.png`, fullPage: true });
    assert((await control("record", evidence)).recorded, "browser evidence not saved");
    console.log(`PASS B06 ${phase}: only checks recorded in evidence.checks were executed`);
  } catch (error) {
    evidence.status = "failed";
    evidence.error = error instanceof Error ? error.message : String(error);
    try { await control("record", evidence); } catch { /* The original assertion remains authoritative. */ }
    throw error;
  }
}
