import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { mkdirSync, rmSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import test from 'node:test';

const root = join(dirname(fileURLToPath(import.meta.url)), '..');
const outDir = join(root, '.tmp-tests', 'client-auth-model');

async function loadClientAuthModel() {
  rmSync(outDir, { recursive: true, force: true });
  mkdirSync(outDir, { recursive: true });
  execFileSync(
    join(root, 'node_modules', '.bin', 'tsc'),
    [
      'src/lib/clientAuthModel.ts',
      '--ignoreConfig',
      '--outDir',
      outDir,
      '--module',
      'ES2022',
      '--target',
      'ES2022',
      '--moduleResolution',
      'Bundler',
      '--strict',
      '--skipLibCheck'
    ],
    { cwd: root, stdio: 'pipe' }
  );
  return import(pathToFileURL(join(outDir, 'clientAuthModel.js')).href);
}

const clientAuthModel = await loadClientAuthModel();

test('uses the restored client-auth contract', () => {
  assert.equal(clientAuthModel.CLIENT_AUTH_PATH, '/api/client-auth');
  assert.equal(clientAuthModel.CLIENT_AUTH_HEADER, 'X-Stock-Lab-CSRF');
});

test('protects only screen and report operations', () => {
  assert.equal(clientAuthModel.requiresClientAuth('/api/screen'), true);
  assert.equal(clientAuthModel.requiresClientAuth('/api/screen-reports'), true);
  assert.equal(clientAuthModel.requiresClientAuth('/api/screen-report?date=20260820'), true);
  assert.equal(clientAuthModel.requiresClientAuth('/api/screen-report/manual-push'), true);
  assert.equal(clientAuthModel.requiresClientAuth('/api/watchlist'), false);
  assert.equal(clientAuthModel.requiresClientAuth('/api/notification-settings'), false);
  assert.equal(clientAuthModel.requiresClientAuth('/api/watchlist-commentary'), false);
});

test('protects personal regulatory queries while public market queries remain accessible', () => {
  assert.equal(clientAuthModel.requiresClientAuth('/api/regulatory-alerts?date=20261113'), false);
  assert.equal(clientAuthModel.requiresClientAuth('/api/regulatory-alerts?user_email='), false);
  assert.equal(clientAuthModel.requiresClientAuth('/api/regulatory-alerts?user_email=%20'), false);
  assert.equal(clientAuthModel.requiresClientAuth('/api/regulatory-alerts?date=20261113&user_email=reader%40example.com'), true);
});

test('routes personal regulatory queries to the same cloud API as the synced watchlist', () => {
  assert.equal(clientAuthModel.usesSyncApi('/api/watchlist?user_email=reader%40example.com'), true);
  assert.equal(clientAuthModel.usesSyncApi('/api/notification-settings'), true);
  assert.equal(clientAuthModel.usesSyncApi('/api/regulatory-alerts?user_email=reader%40example.com'), true);
  assert.equal(clientAuthModel.usesSyncApi('/api/regulatory-alerts?date=20261113'), false);
  assert.equal(clientAuthModel.usesSyncApi('/api/screen'), false);
});
