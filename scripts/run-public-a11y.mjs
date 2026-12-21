import { mkdir, readFile } from 'node:fs/promises';
import { dirname } from 'node:path';
import pa11y from 'pa11y';

const { defaults, urls } = JSON.parse(
  await readFile(new URL('../.pa11yci', import.meta.url), 'utf8'),
);
if (!Array.isArray(urls) || urls.length === 0) {
  throw new Error('No accessibility audit routes configured');
}
if (process.argv.includes('--negative-control')) {
  const { issues } = await pa11y('http://localhost:8888/__audit_negative_control.html', defaults);
  for (const runner of ['axe', 'htmlcs']) {
    if (!issues.some(issue => issue.runner === runner &&
        issue.selector === '#a11y-negative-image')) {
      throw new Error(`Expected ${runner} to flag the deliberately inaccessible image`);
    }
  }
  console.log('Both engines flagged the deliberately inaccessible image.');
  process.exit(0);
}
let failures = 0;
for (const route of urls) {
  const { url, ...overrides } = typeof route === 'string' ? { url: route } : route;
  const options = { ...defaults, ...overrides };
  try {
    if (options.screenCapture) await mkdir(dirname(options.screenCapture), { recursive: true });
    const { issues } = await pa11y(url, options);
    if (issues.length) failures++;
    console.log(`${url}: ${issues.length} issue(s)`);
    for (const issue of issues) console.error(`${issue.code}: ${issue.message} (${issue.selector})`);
  } catch (error) {
    failures++;
    console.error(`${url}: ${error.message}`);
  }
}
if (failures) process.exitCode = 1;
