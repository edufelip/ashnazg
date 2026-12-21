const {getDefaultConfig, mergeConfig} = require('@react-native/metro-config');
const {FileStore} = require('metro-cache');
const path = require('node:path');

const cache = process.env.ASHNAZG_METRO_CACHE;
if (cache) require('node:fs').mkdirSync(path.join(cache, 'maps'), {recursive: true, mode: 0o700});
module.exports = mergeConfig(getDefaultConfig(__dirname), cache ? {
  cacheStores: [new FileStore({root: path.join(cache, 'transforms')})],
  fileMapCacheDirectory: path.join(cache, 'maps'),
} : {});
