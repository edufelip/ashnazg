const path = require('node:path');
const root = path.resolve(__dirname, '../reactnative');
const {getDefaultConfig, mergeConfig} = require(
  require.resolve('@react-native/metro-config', {paths: [root]}),
);

module.exports = mergeConfig(getDefaultConfig(root), {
  watchFolders: [__dirname],
  resolver: {nodeModulesPaths: [path.join(root, 'node_modules')]},
});
