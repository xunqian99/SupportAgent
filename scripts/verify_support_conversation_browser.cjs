async (page) => {
  const origin = new URL(page.url()).origin;
  const output = "output/playwright/support-b01-budget-history";
  const assert = (condition, detail) => { if (!condition) throw new Error(detail); };
  const state = async () => (await page.request.get(`${origin}/__b01_test__/state`)).json();
  const initial = await state();
  await page.getByRole("textbox", { name: "用户名", exact: true }).fill(initial.username);
  await page.getByRole("textbox", { name: "密码", exact: true }).fill("b01-browser-fixture-password");
  await page.getByRole("button", { name: "登录", exact: true }).click();
  await page.getByRole("heading", { name: "持久化多轮链路验收", exact: true }).waitFor();

  const questions = ["任务没有结果", "环境 demo-a，服务 worker", "切换到 demo-b，它现在怎样？"];
  let mobile;
  for (let index = 0; index < questions.length; index++) {
    const accepted = page.waitForResponse(response => response.request().method() === "POST" && response.url().endsWith(`/conversations/${initial.conversation_id}/messages`));
    await page.getByRole("textbox", { name: "输入问题", exact: true }).fill(questions[index]);
    await page.getByRole("button", { name: "发送", exact: true }).click();
    const response = await accepted;
    assert(response.status() === 202, `turn ${index + 1} was not accepted: ${response.status()}`);
    const run = await response.json();
    const executed = await page.request.post(`${origin}/__b01_test__/execute`, { data: { run_id: run.run_id } });
    assert(executed.ok(), `worker turn ${index + 1} failed`);
    await page.getByText(initial.replies[index], { exact: true }).waitFor();
    await page.waitForFunction(() => document.querySelector('[aria-label="取消运行"]')?.disabled);
    if (index === 0) {
      await page.getByText("等待补充信息", { exact: true }).waitFor();
      await page.screenshot({ path: `${output}/awaiting-input-desktop.png`, fullPage: true });
      await page.setViewportSize({ width: 390, height: 844 });
      await page.waitForFunction(() => document.querySelector('.support-thread').getBoundingClientRect().width >= 300
        && document.querySelector('.support-sidebar').getBoundingClientRect().width >= window.innerWidth - 1);
      await page.screenshot({ path: `${output}/awaiting-input-mobile.png`, fullPage: true });
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), "mobile page overflows horizontally");
      mobile = await page.evaluate(() => {
        const input = document.querySelector('[aria-label="输入问题"]').getBoundingClientRect();
        const send = document.querySelector('[aria-label="发送"]').getBoundingClientRect();
        return { thread_width: document.querySelector('.support-thread').getBoundingClientRect().width,
          input_width: input.width, send_height: send.height, send_right: send.right,
          viewport: window.innerWidth };
      });
      assert(mobile.thread_width >= 300 && mobile.input_width >= 300 && mobile.send_height >= 44 && mobile.send_right <= mobile.viewport, "390px controls are not usable");
      const beforeReload = await state();
      await page.reload();
      await page.getByText(initial.replies[0], { exact: true }).waitFor();
      await page.getByText("等待补充信息", { exact: true }).waitFor();
      assert((await state()).subscriptions.length === beforeReload.subscriptions.length, "awaiting_input snapshot restarted SSE");
    }
    if (index === 1) await page.setViewportSize({ width: 1280, height: 900 });
  }
  const final = await state();
  assert(final.prompts.length === 3, "expected exactly three worker/model decisions");
  assert(final.snapshot.messages.length === 6, "expected three user and three persisted assistant messages");
  assert(final.prompts.map(prompt => prompt.messages.length).join(",") === "0,2,4", "worker omitted history or duplicated the current question");
  assert(final.prompts.every(prompt => prompt.observations.length === 0), "new run inherited runtime observations");
  assert(final.prompts[2].question === questions[2], "worker used an old question or assistant reply");
  assert(final.snapshot.runs.map(run => run.status).join(",") === "awaiting_input,completed,completed", "incorrect persisted run states");
  assert(final.subscriptions.length === 3 && final.subscriptions.every(item => item.bearer_present && item.closed), "each turn must drain and close one authenticated SSE subscription");
  await page.reload();
  await page.getByText(initial.replies[2], { exact: true }).waitFor();
  for (const reply of initial.replies) assert(await page.getByText(reply, { exact: true }).count() === 1, "reload duplicated or lost a reply");
  assert((await state()).subscriptions.length === 3, "completed snapshot restarted SSE");
  await page.screenshot({ path: `${output}/three-turns-after-reload.png`, fullPage: true });
  const evidence = { ...final, mobile, verification: {
    three_turns: true, clarification_reload_before_followup: true,
    reload_preserves_six_messages: true, subscriptions_per_turn: 1,
    desktop_and_390px: true, mobile_followup_sent: true, real_model: false, real_mcp: false,
  } };
  assert((await page.request.post(`${origin}/__b01_test__/record`, { data: evidence })).ok(), "evidence write failed");
  console.log("PASS: three persisted turns, clarification reload, worker history 0/2/4 plus current question, six messages after reload, SSE drained without resubscription");
}
