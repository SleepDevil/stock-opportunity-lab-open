import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { mkdirSync, rmSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import test from 'node:test';

const root = join(dirname(fileURLToPath(import.meta.url)), '..');
const outDir = join(root, '.tmp-tests', 'regulatory-alert-model');
rmSync(outDir, { recursive: true, force: true });
mkdirSync(outDir, { recursive: true });
execFileSync(join(root, 'node_modules', '.bin', 'tsc'), [
  'src/features/alerts/regulatoryAlertModel.ts', '--ignoreConfig', '--outDir', outDir,
  '--module', 'ES2022', '--target', 'ES2022', '--moduleResolution', 'Bundler', '--strict', '--skipLibCheck'
], { cwd: root, stdio: 'pipe' });
const model = await import(pathToFileURL(join(outDir, 'features/alerts/regulatoryAlertModel.js')).href);

test('shows a near-threshold severe warning in the default severe view', () => {
  const jiuyangWarning = { rule: 'severe_30', status: 'warning', deviation: 199.9441666, threshold: 200, trigger_price: 26.76 };
  assert.equal(model.isRegulatorySignalVisible(jiuyangWarning, 'severe'), true);
  assert.equal(model.isRegulatorySignalVisible({ ...jiuyangWarning, status: 'triggered' }, 'severe'), true);
});

test('keeps ordinary and turnover signals out of the severe view', () => {
  assert.equal(model.isRegulatorySignalVisible({ rule: 'ordinary', status: 'warning' }, 'severe'), false);
  assert.equal(model.isRegulatorySignalVisible({ rule: 'ordinary', status: 'triggered' }, 'severe'), false);
  assert.equal(model.isRegulatorySignalVisible({ rule: 'turnover', status: 'triggered' }, 'severe'), false);
  assert.equal(model.isRegulatorySignalVisible({ rule: 'repeated', status: 'triggered' }, 'severe'), true);
});

test('keeps the warning view limited to warnings and disclosure view free of price rows', () => {
  assert.equal(model.isRegulatorySignalVisible({ rule: 'severe_10', status: 'warning' }, 'warning'), true);
  assert.equal(model.isRegulatorySignalVisible({ rule: 'ordinary', status: 'warning' }, 'warning'), true);
  assert.equal(model.isRegulatorySignalVisible({ rule: 'severe_30', status: 'triggered' }, 'warning'), false);
  assert.equal(model.isRegulatorySignalVisible({ rule: 'severe_30', status: 'warning' }, 'disclosures'), false);
});

test('computes trigger distance in cents for both price directions', () => {
  assert.equal(model.regulatoryTriggerGap({ direction: 'up', trigger_price: 26.76 }, 26.75), 0.01);
  assert.equal(model.regulatoryTriggerGap({ direction: 'down', trigger_price: 9.99 }, 10), 0.01);
  assert.equal(model.regulatoryTriggerGap({ direction: 'up', trigger_price: 26.76 }, 26.8), -0.04);
  assert.equal(model.regulatoryTriggerGap({ direction: 'down', trigger_price: 10 }, 9.98), -0.02);
});

test('does not invent a trigger distance without valid price and direction', () => {
  assert.equal(model.regulatoryTriggerGap({ direction: 'up' }, 26.75), null);
  assert.equal(model.regulatoryTriggerGap({ direction: 'up', trigger_price: 26.76 }, undefined), null);
  assert.equal(model.regulatoryTriggerGap({ direction: 'up', trigger_price: Infinity }, 26.75), null);
  assert.equal(model.regulatoryTriggerGap({ direction: null, trigger_price: 26.76 }, 26.75), null);
});
