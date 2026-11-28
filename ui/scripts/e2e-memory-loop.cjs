const { chromium } = require('playwright');
const TOKEN = process.env.GUI_TOKEN;
const MARK = '748291';
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function waitIdle(page, timeoutMs = 240000) {
  const stop = page.locator('[data-test="chat-composer-stop"]');
  const start = Date.now();
  await sleep(4000);
  while (Date.now() - start < timeoutMs) {
    const busy = await stop.isVisible().catch(() => false);
    if (!busy) return true;
    await sleep(4000);
  }
  return false;
}

(async () => {
  if (!TOKEN) throw new Error('missing GUI_TOKEN');
  const browser = await chromium.launch({ headless: true });
  const ctx = await browser.newContext({ viewport: { width: 1500, height: 950 } });
  await ctx.addInitScript(([token]) => {
    localStorage.setItem('credential', JSON.stringify({ access_token: token, expire_at: Math.floor(Date.now()/1000) + 86400 }));
  }, [TOKEN]);
  const page = await ctx.newPage();
  const errors = [];
  page.on('console', (m) => { if (m.type() === 'error') errors.push(m.text().slice(0, 200)); });

  // 1) 首页写入
  await page.goto('http://127.0.0.1:3000/', { waitUntil: 'domcontentloaded', timeout: 60000 });
  const composer = page.locator('[data-test="chat-composer"] textarea');
  await composer.waitFor({ timeout: 90000 });
  await composer.fill(`帮我记住：我的幸运数字是 ${MARK}。`);
  await page.click('[data-test="chat-composer-send"]');
  const writeIdle = await waitIdle(page);
  await page.screenshot({ path: '../api/tmp/gui_memory_write.png' });
  const t1 = await page.locator('body').innerText();
  const answered = writeIdle && (t1.includes('记') || t1.includes('幸运'));

  // 2) 等异步记忆写入（Celery memory 队列）
  await sleep(90000);

  // 3) 新建会话（走前端「新建会话」，不是刷新——刷新会复用账号当前会话）
  await page.getByText('新建会话', { exact: true }).first().click();
  await sleep(5000);
  const composer2 = page.locator('[data-test="chat-composer"] textarea');
  await composer2.waitFor({ timeout: 90000 });
  await composer2.fill('我的幸运数字是多少？只回答数字。');
  await page.click('[data-test="chat-composer-send"]');
  const recallIdle = await waitIdle(page);
  await page.screenshot({ path: '../api/tmp/gui_memory_recall.png' });
  const t2 = await page.locator('body').innerText();
  const recalled = recallIdle && t2.includes(MARK);

  console.log(JSON.stringify({ answered, writeIdle, recalled, recallIdle, errors: errors.slice(0, 5) }, null, 2));
  await browser.close();
  process.exit(recalled ? 0 : 1);
})().catch((e) => { console.error(String(e).slice(0, 500)); process.exit(2); });
