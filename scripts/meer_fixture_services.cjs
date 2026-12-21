// Run in a private Linux network namespace, with a disposable copy of the app.
// Only the two local test listeners are exported via sockets inside the run root.
'use strict';
const {spawn} = require('node:child_process');
const crypto = require('node:crypto');
const fs = require('node:fs');
const http = require('node:http');
const net = require('node:net');
const path = require('node:path');

const [dir, server, api] = process.argv.slice(2);
const ports = [server, api].map(Number);
if (ports.some(p => !Number.isInteger(p) || p < 1024 || p > 65535) || ports[0] === ports[1]) {
  throw Error('invalid test service ports');
}
const base = 'http://10.0.2.2:' + ports[1];
const app = process.cwd();
const children = [];
const seen = {mock_login: 0, bundle: 0, metro_manifest: 0};
function save() {
  const target = path.join(dir, 'observations.json');
  fs.writeFileSync(target + '.tmp', JSON.stringify(seen), {mode: 0o600});
  fs.renameSync(target + '.tmp', target);
}
function launch(args, env) {
  const child = spawn(process.execPath, args, {
    cwd: app, stdio: ['ignore', 'inherit', 'inherit'], env: {...process.env, ...env},
  });
  children.push(child);
  child.once('exit', () => process.exit(1));
}
function serve(kind, port) {
  const socket = path.join(dir, kind + '.sock');
  const listener = http.createServer((req, res) => {
    // Keep the original Host header for Expo's manifest and asset URLs.
    const remote = http.request({
      hostname: '127.0.0.1', port, path: req.url, method: req.method,
      headers: {...req.headers, connection: 'close'}, agent: false,
    }, reply => {
      res.writeHead(reply.statusCode, reply.headers);
      const url = req.url.split('?')[0];
      const bundle = kind === 'metro' && url.endsWith('.bundle');
      const hash = bundle ? crypto.createHash('sha256') : null;
      let bytes = 0;
      reply.on('data', chunk => { bytes += chunk.length; if (hash) hash.update(chunk); });
      reply.on('error', () => res.destroy());
      reply.on('end', () => {
        if (reply.statusCode !== 200 || !reply.complete || bytes === 0) return;
        if (bundle) {
          seen.bundle++;
          seen.bundle_transport_sha256 = hash.digest('hex');
          seen.bundle_bytes = bytes;
        } else if (kind === 'api' && req.method === 'POST' && url === '/auth/login') {
          seen.mock_login++;
        } else if (kind === 'metro' && url === '/') {
          seen.metro_manifest++;
        } else return;
        save();
      });
      reply.pipe(res);
    });
    res.once('close', () => { if (!res.writableFinished) remote.destroy(); });
    remote.on('error', () => {
      if (!res.headersSent) res.writeHead(503);
      res.end();
    });
    req.on('error', () => remote.destroy());
    req.pipe(remote);
  });
  if (kind === 'metro') listener.on('upgrade', (req, client, head) => {
    const peer = net.connect(port, '127.0.0.1', () => {
      peer.write(req.method + ' ' + req.url + ' HTTP/1.1\r\n');
      for (let i = 0; i < req.rawHeaders.length; i += 2) {
        peer.write(req.rawHeaders[i] + ': ' + req.rawHeaders[i + 1] + '\r\n');
      }
      peer.write('\r\n');
      if (head.length) peer.write(head);
      peer.pipe(client).pipe(peer);
    });
    peer.on('error', () => client.destroy());
    client.on('error', () => peer.destroy());
    client.on('close', () => peer.destroy());
  });
  listener.listen(socket);
}
save();
serve('metro', ports[0]);
serve('api', ports[1]);
launch(['mock-server/server.js'], {
  MOCK_SERVER_PORT: String(ports[1]), MOCK_SERVER_HOST: '127.0.0.1', MOCK_SERVER_BASE_URL: base,
});
launch(['node_modules/expo/bin/cli', 'start', '--dev-client', '--port', server, '--offline',
        '--max-workers', '2'], {
  MEER_E2E_OMIT_DEV_MANIFEST_SIGNING: '1', REACT_NATIVE_PACKAGER_HOSTNAME: '10.0.2.2',
  EXPO_PUBLIC_API_BASE_URL: base, EXPO_PUBLIC_DEV_API_BASE_URL: base,
  EXPO_PUBLIC_IGNORE_DEBUG_API_BASE_URL_OVERRIDE: 'true', EXPO_PUBLIC_E2E_DISABLE_NATIVE_MAP: '1',
  EXPO_PUBLIC_E2E_FORCE_ADS_ENABLED: '0', EXPO_PUBLIC_E2E_NATIVE_AD_STUB: '0',
  EXPO_PUBLIC_E2E_CONTENT_DIALOGS: '0', EXPO_PUBLIC_E2E_NATIVE_ADDRESS_SCENARIOS: '0',
});
