module.exports = {
  rootDir: '..', testMatch: ['<rootDir>/e2e/**/*.test.js'], testTimeout: 60000, maxWorkers: 1,
  globalSetup: 'detox/runners/jest/globalSetup', globalTeardown: 'detox/runners/jest/globalTeardown',
  reporters: ['detox/runners/jest/reporter', ['jest-junit', {outputDirectory: process.env.JUNIT_DIR || 'reports'}]],
  testEnvironment: 'detox/runners/jest/testEnvironment', verbose: true,
  transform: {'\\.js$': 'babel-jest'},
};
