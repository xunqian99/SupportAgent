async (page) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.getByRole("textbox", { name: "输入问题", exact: true }).waitFor();
  await page.waitForFunction(() => document.querySelector('.support-thread').getBoundingClientRect().width >= 300
    && document.querySelector('[aria-label="输入问题"]').getBoundingClientRect().width >= 300
    && document.querySelector('.support-sidebar').getBoundingClientRect().width >= window.innerWidth - 1
    && getComputedStyle(document.querySelector('[aria-label="输入问题"]')).fontSize === "16px", undefined, { timeout: 3000 });
  const measurements = await page.evaluate(() => {
    const rect = selector => {
      const element = document.querySelector(selector);
      const box = element.getBoundingClientRect();
      return { x: box.x, y: box.y, width: box.width, height: box.height, fontSize: getComputedStyle(element).fontSize };
    };
    return {
      viewport: window.innerWidth, scrollWidth: document.documentElement.scrollWidth,
      sidebar: rect('.support-sidebar'),
      thread: rect('.support-thread'), input: rect('[aria-label="输入问题"]'),
      send: rect('[aria-label="发送"]'), cancel: rect('[aria-label="取消运行"]'),
    };
  });
  const fits = box => box.x >= 0 && box.x + box.width <= 391;
  const passed = measurements.thread.width >= 300 && measurements.input.width >= 300 && fits(measurements.input)
    && measurements.send.height >= 44 && measurements.cancel.height >= 44 && fits(measurements.send) && fits(measurements.cancel)
    && measurements.scrollWidth <= 390 && parseFloat(measurements.input.fontSize) >= 16;
  console.log(JSON.stringify({ passed, ...measurements }));
  await page.screenshot({ path: `output/playwright/support-b01-history/mobile-width-${passed ? "after" : "before"}.png`, fullPage: true });
  if (!passed) throw new Error(`390px controls are not usable: ${JSON.stringify(measurements)}`);
  await page.setViewportSize({ width: 1280, height: 900 });
  return { passed, ...measurements };
}
