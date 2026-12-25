const {device, element, by, expect: see} = require('detox');
const fs = require('node:fs');

describe('recovery', () => {
  // Fails on the first attempt and passes on the retry. The marker is owned by this run.
  it('passes on retry', async () => {
    await device.launchApp({newInstance: true});
    const first = !fs.existsSync(process.env.RETRY_MARKER);
    fs.writeFileSync(process.env.RETRY_MARKER, '1');
    await element(by.id('rn-button')).tap();
    await see(element(by.label(`React Native count: ${first ? 2 : 1}`)).atIndex(0)).toBeVisible();
  });
});
