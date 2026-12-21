'use strict';
// Only the packaged test application may consume this immutable bundle. No
// source, server control, project files or general proxy routes are exposed.
const fs = require('node:fs');
const http = require('node:http');
const path = require('node:path');
const crypto = require('node:crypto');
const {createRequire} = require('node:module');
const root = process.cwd();
const source = path.resolve(__dirname, '../fixtures/reactnative');
const fixture = createRequire(path.join(source, 'package.json'));
const metro = fixture('metro');
const {mergeConfig} = fixture('@react-native/metro-config');
process.umask(0o077);
const {branch, epoch, alias} = JSON.parse(fs.readFileSync('mock/identity.json', 'utf8'));
if (!['cedar', 'indigo'].includes(branch) || !/^[0-9a-f]{32}$/.test(epoch)
    || !/^[0-9a-f]{16}$/.test(alias)) throw new Error('invalid test identity');
const counters = {downloads: 0, users: 0, refusals: 0};
const servers = [];

function bind(handler) {
  return new Promise((resolve, reject) => {
    const server = http.createServer({maxHeaderSize: 8192, requestTimeout: 10000}, (req, res) => {
      const [status, body, mime] = req.method === 'GET' ? handler(req.url) : [405, ''];
      const bytes = Buffer.from(body);
      res.writeHead(status, {'Content-Type': mime || 'text/plain', 'Content-Length': bytes.length,
        'Cache-Control': 'no-store', 'Connection': 'close'});
      res.end(bytes);
    });
    server.maxConnections = 8;
    server.on('error', reject);
    server.listen(0, '127.0.0.1', () => {
      servers.push(server);
      resolve(server.address().port);
    });
  });
}

async function build() {
  // Resolve the shared framework dependencies but keep inputs and caches per lease.
  process.env.ASHNAZG_METRO_CACHE = path.join(root, 'metro');
  const deps = path.join(source, 'node_modules');
  const config = mergeConfig(fixture('./metro.config.js'), {
    projectRoot: path.join(root, 'app'),
    watchFolders: [path.join(root, 'app'), deps],
    resolver: {nodeModulesPaths: [deps], useWatchman: false},
    maxWorkers: 1,
    reporter: {update() {}},
  });
  const options = {entry: 'index.js', platform: 'android', dev: false, minify: false, sourceMap: false};
  const {code} = await metro.runBuild(config, options);
  const bundle = Buffer.from(code);
  if (bundle.length < 1024 || bundle.length > 16 * 1024 * 1024 || !code.includes(epoch))
    throw new Error('unexpected Metro output');
  fs.writeFileSync('metro/index.bundle', bundle, {flag: 'wx', mode: 0o400});
  const digest = crypto.createHash('sha256').update(bundle).digest('hex');
  const bundlePort = await bind(url => {
    if (url === '/index.bundle') {
      counters.downloads++;
      return [200, bundle, 'application/javascript'];
    }
    if (url === '/observations') return [200, JSON.stringify(counters), 'application/json'];
    return [404, ''];
  });
  const mockPort = await bind(url => {
    if (url === '/identity/' + epoch) {
      counters.users++;
      return [200, JSON.stringify({epoch, branch, alias}), 'application/json'];
    }
    counters.refusals++;
    return [403, ''];
  });
  fs.writeFileSync('metro/started.tmp',
      JSON.stringify({schema: 1, branch, epoch, digest, bundlePort, mockPort}), {flag: 'wx'});
  fs.renameSync('metro/started.tmp', 'metro/ready.json');
}

function stop() {
  for (const server of servers) {
    server.close();
    server.closeAllConnections();
  }
  process.exit(0);
}
process.on('SIGTERM', stop);
process.on('SIGINT', stop);
build().catch(error => {
  console.error(error);
  process.exit(1);
});
