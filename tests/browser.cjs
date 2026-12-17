// Run through browser_fixture.py, which owns the fixture and server lifetime.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const { chromium } = require(process.env.PLAYWRIGHT_CORE || 'playwright-core');
const executablePath = process.env.CHROME_BIN;
const [port, tmp] = process.argv.slice(2);
assert(/^\d{4,5}$/.test(port) && tmp === process.env.HOME && tmp === process.cwd());
const url = 'http://127.0.0.1:' + port;
const api = url + '/api/diagnostics';
const saved = () => JSON.parse(fs.readFileSync(tmp + '/diagnostics.json', 'utf8'));

async function verify(browser) {
  const context = await browser.newContext({serviceWorkers:'block'});
  const errors = [];
  await context.route('**/*', route => {
    const req = route.request();
    if ((req.method() === 'GET' && ['/', '/favicon.ico', '/api/status', '/api/meta', '/api/diagnostics']
      .some(p => req.url() === url + p)) || (req.method() === 'POST' && [api,url+'/api/features',url+'/api/method'].includes(req.url())))
      return route.continue();
    errors.push('Unexpected request blocked');
    return route.abort();
  });
  const page = await context.newPage();
  page.on('pageerror', e => errors.push(e.message));
  page.setDefaultTimeout(7000);
  await page.clock.install();
  const loc = q => page.locator(q);
  const field = key => loc('#preferences [name=' + key + ']');
  const toggle = key => loc('#preferences [name=' + key + '] + .slider').click();
  const ready = () => loc('#sample:enabled').waitFor();
  const values = () => loc('#preferences').evaluate(form => Object.fromEntries(
    [...form.querySelectorAll('input,select')].map(el =>
      [el.name, el.type === 'checkbox' ? el.checked : Number(el.value)])));
  const refresh = () => page.waitForResponse(r => r.url() === api && r.request().method() === 'GET');
  async function save(expected) {
    const next = refresh();
    await loc('#save-diagnostics').click();
    const result = await (await next).json();
    await ready();
    assert.match(await loc('#save-state').innerText(), /Saved and applied/);
    assert.deepEqual(result.settings, expected);
    assert.deepEqual(saved(), expected);
    return result;
  }

  await page.goto(url);
  await ready();
  await page.getByText('gateway ready', {exact:true}).first().waitFor();
  assert.deepEqual(await values(), {enabled:false,sessions:false,resources:false,limit:100,threshold:3,interval:0});
  assert(await field('sessions').isDisabled());
  assert.match(await loc('#diagnosis').innerText(), /off/);
  assert(!fs.existsSync(tmp + '/diagnostics.json'));
  assert.match(await loc('#gateway-start').innerText(), /PID 42/);
  assert.equal(await loc('#activation tbody [data-state=applied]').count(), 3);
  assert.match(await loc('#network-pending').innerText(), /All applicable settings match/);
  const feature = key => loc('[data-feature='+key+']');
  const features = () => JSON.parse(fs.readFileSync(tmp + '/features.json', 'utf8'));
  async function change(path, click, status=200) {
    const next = page.waitForResponse(r => r.url() === url + '/api/' + path &&
      r.request().method() === 'POST');
    await click();
    const response = await next;
    assert.equal(response.status(),status);
    await loc('#engine:enabled').waitFor();
    return response.json();
  }
  const check = key => change('features', () => loc('[data-feature='+key+'] + .slider').click());
  assert(await loc('[data-method=custom]').isDisabled());
  assert(await loc('#rotate').isDisabled());
  assert(await loc('#resume').isDisabled());
  for (const key of ['auto_rotate','auto_resume','auto_resume_auto_approve','session_strip','warp_pool','tor_fallback']) {
    const original = await feature(key).isChecked();
    const response = await check(key);
    assert.equal(response.features[key], !original);
    assert.equal(await feature(key).isChecked(), !original);
    assert.equal(features()[key], !original);
  }
  assert.match(await loc('#network-pending').innerText(), /WARP pool, Tor fallback/);
  assert.deepEqual(await loc('#activation tbody tr').last().locator('td').allTextContents(),
    ['Off', 'On', 'Pending']);
  fs.writeFileSync(tmp + '/restarted', '');
  await page.clock.fastForward(3100);
  await loc('#gateway-start').filter({hasText: 'PID 43'}).waitFor();
  assert.equal(await loc('#activation tbody [data-state=applied]').count(), 3);
  assert.deepEqual(await loc('#activation tbody tr').last().locator('td').allTextContents(),
    ['Off', 'Off', 'Applied']);
  await change('features', () => loc('#engine').selectOption('infinite'));
  assert.equal(features().recovery_engine,'infinite');
  await change('method', () => loc('[data-method=direct]').click());
  assert.equal(fs.readFileSync(tmp+'/egress-method','utf8').trim(),'direct');
  assert.equal(await loc('#method-name').innerText(),'Auto');
  assert.match(await loc('#network-pending').innerText(), /Pending activation/);
  assert.equal(await loc('[data-method=direct]').getAttribute('aria-pressed'),'true');
  await page.reload();
  await ready();
  await loc('#engine:enabled').waitFor();
  assert.equal(await loc('#engine').inputValue(),'infinite');
  assert.equal(await feature('session_strip').isChecked(),false);
  assert.equal(await loc('[data-method=direct]').getAttribute('aria-pressed'),'true');
  await loc('#engine').evaluate(el => el.add(new Option('unsupported','unsupported')));
  await change('features', () => loc('#engine').selectOption('unsupported'), 400);
  assert.match(await loc('#save-result').innerText(), /not confirmed/);
  assert.equal(await loc('#engine').inputValue(),'infinite');
  assert.equal(features().recovery_engine,'infinite');

  for (const key of ['enabled','sessions','resources']) await toggle(key);
  for (const [key,value] of Object.entries({limit:25,threshold:2,interval:15}))
    await field(key).selectOption(String(value));
  assert(await loc('#sample').isDisabled());
  const active = {enabled:true,sessions:true,resources:true,limit:25,threshold:2,interval:15};
  const snap = await save(active);
  assert.equal(snap.traffic.count, 25);
  assert.equal(snap.traffic.recovered, 23);
  assert.equal(snap.traffic.alert, true);
  assert.equal(snap.sessions.tps, 250);
  assert.equal(snap.sessions.stalls, 1);
  assert.equal(snap.sessions.gap_ms, 121600);
  assert.equal(snap.traffic.network, 25);
  assert.equal(snap.traffic.retry_ms, 11250);
  assert.match(await loc('#report').innerText(), /Median wait after tool completion/);
  assert.match(await loc('#report').innerText(), /before the final try/);
  assert(snap.services.length && snap.services.every(x => x.state === 'unknown'));
  assert(!JSON.stringify(snap).includes('fixture-secret'));
  await page.reload();
  await ready();
  assert.deepEqual(await values(), active);
  assert.match(await loc('#diagnosis').innerText(), /2 consecutive failures/);
  assert.match(await loc('#report').innerText(), /25 requests/);
  assert.match(await loc('#report').innerText(), /250/);
  assert.match(await loc('#services').innerText(), /Gateway/);
  const scheduled = refresh();
  await page.clock.fastForward(16000);
  await scheduled;
  await ready();
  await page.getByText('Recent requests', {exact:true}).click();
  for (const width of [1280,390,320]) {
    await page.setViewportSize({width,height:840});
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth),
      'Page overflow at width ' + width);
  }
  // Inject an unsupported choice so the real API, not browser validation, rejects it.
  await field('limit').evaluate(el => el.add(new Option('unsupported','999')));
  await field('limit').selectOption('999');
  const rejected = page.waitForResponse(r => r.url() === api && r.request().method() === 'POST');
  await loc('#save-diagnostics').click();
  assert.equal((await rejected).status(), 400);
  await loc('#save-state.error').waitFor();
  assert.match(await loc('#save-state').innerText(), /Save not confirmed.*limit/);
  assert.deepEqual(saved(), active);
  await loc('#discard').click();
  await ready();
  assert.deepEqual(await values(),active);
  await page.reload();
  await ready();
  assert.deepEqual(await values(), active);
  await toggle('enabled');
  const off = await save({...active, enabled:false});
  assert(!off.traffic && !off.services && !off.sessions);
  assert.equal(await loc('#report').innerText(), '');
  assert.equal(await loc('#services').innerText(), '');
  assert.deepEqual(errors, []);
  await context.close();
}

(async () => {
  const browser = await chromium.launch({executablePath, headless:true,
    args:['--disable-background-networking','--disable-component-update','--no-proxy-server',
          '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1']});
  try {
    await verify(browser);
    console.log('PASS browser: route, seven guard/proxy settings, six diagnostics settings, applied response, persistence, refresh, errors, mobile, disable');
  } finally {
    await browser.close();
  }
})().catch(err => {console.error(err); process.exitCode = 1;});
