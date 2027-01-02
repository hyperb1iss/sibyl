// Photographs pages of the made-up team. tools/showcase/pictures.py runs the
// servers and calls this: node capture-showcase.mjs <web url> <picture>...
import { fileURLToPath } from 'node:url';
import { chromium } from 'playwright';

const [webUrl, ...names] = process.argv.slice(2);
const { SHOWCASE_EMAIL: email, SHOWCASE_PASSWORD: password } = process.env;
const folder = fileURLToPath(new URL('../../../docs/public/screenshots/', import.meta.url));

/** For each picture: the page, and what has to be there before it is taken. */
const pages = {
  dashboard: ['/', page => page.locator('.stream-hex')],
  projects: ['/projects', page => page.getByText('open the board')],
  tasks: ['/tasks', page => page.getByText('Add the order total constraint')],
  entities: ['/entities', page => page.locator('main a[href^="/entities/"]')],
  search: [
    '/search?q=orders+migration',
    page => page.getByText('Ship the orders migration in two phases'),
  ],
  sources: ['/sources', page => page.getByText('API guidelines')],
  net: ['/net', page => page.getByText('decided')],
  graph: ['/graph', page => page.getByRole('heading', { name: /\d things\.$/ })],
};

const browser = await chromium.launch();
try {
  const context = await browser.newContext({
    viewport: { width: 1322, height: 916 },
    deviceScaleFactor: 2,
    colorScheme: 'dark',
    timezoneId: 'UTC',
  });
  await context.addInitScript(() => {
    localStorage.setItem('sibyl-theme', 'neon');
    localStorage.setItem('sibyl-project-context', JSON.stringify({ mode: 'all' }));
  });
  const page = await context.newPage();
  await page.goto(`${webUrl}/login`);
  await page.evaluate(
    async body => {
      const post = async (path, json) => {
        const answer = await fetch(path, {
          method: 'POST',
          headers: { 'content-type': 'application/json' },
          body: JSON.stringify(json),
        });
        if (!answer.ok) throw new Error(`${path} answered ${answer.status}`);
      };
      await post('/api/auth/local/login', body);
      await post('/api/orgs/acme/switch', {});
    },
    { email, password }
  );

  for (const name of names) {
    const [path, ready] = pages[name];
    await page.goto(`${webUrl}${path}`, { waitUntil: 'domcontentloaded' });
    await page.addStyleTag({ content: 'nextjs-portal { display: none !important; }' });
    // A page can hold a second, hidden copy of its content for narrow screens.
    const there = ready(page).filter({ visible: true }).first().waitFor({ timeout: 20_000 });
    await there.catch(async () => {
      throw new Error(`${path} is not ready:\n${await page.locator('body').innerText()}`);
    });
    await page.waitForTimeout(name === 'graph' ? 5_000 : 2_500);
    await page.screenshot({ path: `${folder}web-${name}.png`, caret: 'hide' });
    console.log(`took web-${name}.png`);
  }
} finally {
  await browser.close();
}
