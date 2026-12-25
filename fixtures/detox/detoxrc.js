const serial = process.env.DETOX_SERIAL;
if (!serial) throw new Error('DETOX_SERIAL must name the emulator, for example emulator-5590');

module.exports = {
  testRunner: {args: {$0: 'jest', config: 'e2e/jest.config.js'}, jest: {setupTimeout: 180000}},
  apps: {fixture: {type: 'android.apk', binaryPath: 'build/outputs/apk/debug/reactnative-debug.apk',
    testBinaryPath: 'build/outputs/apk/androidTest/debug/reactnative-debug-androidTest.apk'}},
  devices: {attached: {type: 'android.attached', device: {adbName: serial}}},
  configurations: {attached: {device: 'attached', app: 'fixture'}},
};
