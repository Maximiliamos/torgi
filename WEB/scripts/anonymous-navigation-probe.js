async (page) => {
  const browser = page.context().browser();
  const outcomes = [];
  for (let attempt = 1; attempt <= 4; attempt++) {
    const context = await browser.newContext();
    const probe = await context.newPage();
    const cdp = await context.newCDPSession(probe);
    await cdp.send('Network.enable');
    const events = [];
    const requests = new Map();
    const start = Date.now();
    cdp.on('Network.requestWillBeSent', (event) => {
      const url = new URL(event.request.url);
      if (url.hostname === 'sterdez.online' && (url.pathname === '/' || url.pathname.startsWith('/assets/'))) {
        requests.set(event.requestId, url.pathname);
        events.push({stage:'request', path:url.pathname, ms:Date.now()-start});
      }
    });
    cdp.on('Network.responseReceived', (event) => {
      const path = requests.get(event.requestId);
      if (path) events.push({stage:'response', path, ms:Date.now()-start,
        status:event.response.status, protocol:event.response.protocol,
        keyExchangeGroup:event.response.securityDetails?.keyExchangeGroup});
    });
    cdp.on('Network.loadingFinished', (event) => {
      const path = requests.get(event.requestId);
      if (path) events.push({stage:'finished', path, ms:Date.now()-start, bytes:event.encodedDataLength});
    });
    cdp.on('Network.loadingFailed', (event) => {
      const path = requests.get(event.requestId);
      if (path) events.push({stage:'failed', path, ms:Date.now()-start, error:event.errorText});
    });
    let error = null;
    try { await probe.goto('https://sterdez.online/', {waitUntil:'domcontentloaded', timeout:12000}); }
    catch (failure) { error = String(failure.message).split('\n')[0]; }
    outcomes.push({attempt, ms:Date.now()-start, error, events});
    await context.close();
  }
  return {browser:browser.version(), outcomes};
}
