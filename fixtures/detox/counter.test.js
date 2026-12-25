const {device, element, by, expect: see} = require('detox');

describe('counter', () => {
  beforeEach(async () => { await device.launchApp({newInstance: true}); });

  it('increments once', async () => {
    await element(by.id('rn-button')).tap();
    await see(element(by.label('React Native count: 1')).atIndex(0)).toBeVisible();
  });

  // Fails on every attempt: one tap can never show 2.
  it('wrong total', async () => {
    await element(by.id('rn-button')).tap();
    await see(element(by.label('React Native count: 2')).atIndex(0)).toBeVisible();
  });
});
