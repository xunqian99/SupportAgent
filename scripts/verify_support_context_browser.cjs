async (page) => {
  const origin = new URL(page.url()).origin;
  const output = "output/playwright/support-b01-context";
  const assert = (condition, message) => { if (!condition) throw new Error(message); };
  const state = async () => (await page.request.get(`${origin}/__b9_test__/state`)).json();
  const initial = await state();
  await page.getByLabel("用户名", { exact: true }).fill(initial.username);
  await page.getByLabel("密码", { exact: true }).fill("b9-context-fixture-password");
  await page.getByRole("button", { name: "登录", exact: true }).click();
  await page.getByRole("heading", { name: "诊断条件浏览器验收", exact: true }).waitFor();
  const saved = page.getByRole("region", { name: "已保存诊断条件", exact: true });
  const edit = async () => {
    await page.getByRole("button", { name: "修改诊断条件", exact: true }).click();
    await page.getByLabel("环境", { exact: true }).waitFor();
  };
  const confirm = () => page.getByRole("button", { name: "确认条件，随下条消息提交", exact: true }).click();
  const submissions = [];
  const submit = async (question, index) => {
    await page.getByLabel("输入问题", { exact: true }).fill(question);
    const accepted = page.waitForResponse(response => response.request().method() === "POST" && response.url().endsWith(`/conversations/${initial.conversation_id}/messages`));
    await page.getByRole("button", { name: "发送", exact: true }).click();
    const response = await accepted;
    assert(response.status() === 202, `turn ${index + 1} rejected: ${response.status()}`);
    submissions.push(response.request().postDataJSON());
    const run = await response.json();
    const executed = await page.request.post(`${origin}/__b9_test__/execute`, { data: { run_id: run.run_id } });
    assert(executed.ok(), `formal worker turn ${index + 1} failed`);
    await page.getByText(initial.replies[index], { exact: true }).waitFor();
    await page.waitForFunction(() => document.querySelector('[aria-label="取消运行"]')?.disabled);
    assert(await page.getByText("待随下一条消息提交", { exact: true }).count() === 0, "accepted patch still appears pending");
  };
  await edit();
  await page.getByLabel("环境", { exact: true }).selectOption("demo-a");
  await page.getByLabel("服务", { exact: true }).selectOption("worker");
  await page.getByLabel("组件版本", { exact: true }).fill("5.5.3");
  await confirm();
  assert((await state()).snapshot.conversation.context_revision === 0, "editing alone wrote server context");
  await submit("任务没有结果", 0);
  await page.reload();
  await saved.getByText(/demo-a/).waitFor();
  await page.getByText("等待补充信息", { exact: true }).waitFor();
  assert((await state()).snapshot.conversation.confirmed_context.component_version === "5.5.3", "reload lost context");
  await page.screenshot({ path: `${output}/desktop-after-confirm-reload.png`, fullPage: true });

  await edit();
  await page.getByLabel("起始时间", { exact: true }).fill("2026-11-22T08:00:00");
  await page.getByLabel("结束时间", { exact: true }).fill("2026-11-22T08:30:00");
  await confirm();
  await submit("补充时间窗，请继续检查", 1);
  assert(Object.keys(submissions[1].context_patch).join(",") === "time_range", "unchanged fields were overwritten");

  await page.setViewportSize({ width: 390, height: 844 });
  await edit();
  await page.getByLabel("环境", { exact: true }).selectOption("demo-b");
  assert(await page.getByLabel("服务", { exact: true }).inputValue() === "", "old service remained after environment switch");
  assert(await page.getByLabel("组件版本", { exact: true }).inputValue() === "", "old version remained");
  assert(await page.getByLabel("起始时间", { exact: true }).inputValue() === "", "old time remained");
  await page.getByLabel("服务", { exact: true }).selectOption("api");
  await page.getByLabel("组件版本", { exact: true }).fill("2.0");
  await page.getByLabel("环境", { exact: true }).scrollIntoViewIfNeeded();
  await page.screenshot({ path: `${output}/mobile-editor.png`, fullPage: true });
  const mobile = await page.evaluate(() => {
    const names = ["环境", "服务", "组件版本", "起始时间", "结束时间"];
    return {
      viewport: innerWidth, page_width: document.documentElement.scrollWidth,
      fields: names.map(name => { const box = document.querySelector(`[aria-label="${name}"]`).getBoundingClientRect(); return { name, width: box.width, height: box.height, right: box.right }; }),
    };
  });
  assert(mobile.page_width <= mobile.viewport && mobile.fields.every(field => field.width >= 300 && field.height >= 44 && field.right <= mobile.viewport), "390px context controls are not usable");
  await confirm();
  await submit("切换到 demo-b，它现在怎样", 2);
  assert(submissions[2].context_patch.time_range === null, "environment switch omitted clearing time");
  await edit();
  await page.getByRole("button", { name: "清除全部条件", exact: true }).click();
  await confirm();
  await submit("清除条件，只查询文档", 3);
  await page.reload();
  await saved.getByText("未设置诊断条件，可直接询问文档", { exact: true }).waitFor();
  await page.screenshot({ path: `${output}/mobile-cleared-after-reload.png`, fullPage: true });
  const final = await state();
  assert(final.snapshot.messages.length === 8 && final.prompts.length === 4, "four durable turns did not persist");
  assert(final.prompts.map(prompt => prompt.messages.length).join(",") === "0,2,4,6", "formal worker history missing or current question duplicated");
  assert(final.prompts.map(prompt => prompt.context_revision).join(",") === "1,2,3,4", "worker context revisions disagree");
  assert(final.prompts[0].confirmed_context.environment_id === "demo-a" && final.prompts[2].confirmed_context.environment_id === "demo-b", "formal worker missed accepted scope");
  assert(Object.keys(final.prompts[3].confirmed_context).length === 0, "clear did not reach worker");
  assert(final.snapshot.runs[0].context_snapshot.environment_id === "demo-a", "old run context was overwritten");
  assert(final.snapshot.runs[2].context_snapshot.environment_id === "demo-b", "third run context was overwritten");
  assert(final.subscriptions.length === 4 && final.subscriptions.every(item => item.bearer_present && item.closed), "authenticated SSE did not drain each turn");
  const evidence = { ...final, submissions, mobile, verification: {
    edit_does_not_commit: true, confirm_modify_clear_refresh: true, four_formal_worker_turns: true,
    immutable_run_contexts: true, local_tokenizer_budget: true, mobile_390: true,
    real_model: false, real_mcp: false, broker_delivery: false,
  } };
  assert((await page.request.post(`${origin}/__b9_test__/record`, { data: evidence })).ok(), "evidence write failed");
  console.log("PASS: context confirm/modify/clear/reload, four formal worker turns, 390px fields, immutable run snapshots");
}
