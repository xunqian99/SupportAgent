// Diagnostic native Chromium probe: no product fetch mock and no token output.
async (page) => {
  const origin = new URL(page.url()).origin;
  const state = async () => (await page.request.get(`${origin}/__b06_test__/state`)).json();
  const control = async (path, data) => (await page.request.post(`${origin}/__b06_test__/${path}`, { data })).json();
  const initial = await state();
  const conversation = initial.cases.resume.conversation_id;
  const results = [];
  for (const mode of ["default", "no-store"]) {
    const gate = await control("gate", { conversation_id: conversation, response_status: 503 });
    await page.evaluate(({ conversation, mode }) => {
      window.__b06CacheProbe = { statuses: [] };
      for (let index = 0; index < 2; index++) {
        fetch(`/api/v2/conversations/${conversation}/snapshot`, {
          headers: { Authorization: `Bearer ${sessionStorage.getItem("techresearch_token")}` }, cache: mode,
        }).then(async (response) => {
          await response.text();
          window.__b06CacheProbe.statuses.push(response.status);
        }).catch(() => window.__b06CacheProbe.statuses.push("network-error"));
      }
    }, { conversation, mode });
    await page.waitForTimeout(600);
    const before = await page.evaluate(() => [...window.__b06CacheProbe.statuses]);
    await control("release", { id: gate.id });
    await page.waitForFunction(() => window.__b06CacheProbe.statuses.length === 2, null, { timeout: 10000 });
    const statuses = await page.evaluate(() => [...window.__b06CacheProbe.statuses]);
    results.push({ cache: mode, completed_before_release: before, statuses });
  }
  const response = await control("record", { phase: "epoch", kind: "native_snapshot_cache_probe", results });
  if (!response.recorded) throw new Error("cache diagnostic evidence not saved");
  console.log(JSON.stringify(results));
}
