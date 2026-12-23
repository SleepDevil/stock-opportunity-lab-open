import assert from 'node:assert/strict';
import { after, test } from 'node:test';
import { fileURLToPath } from 'node:url';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MantineProvider } from '@mantine/core';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { createServer } from 'vite';
import 'dayjs/locale/zh-cn.js';

const server = await createServer({ root: fileURLToPath(new URL('..', import.meta.url)), server: { middlewareMode: true, hmr: false }, logLevel: 'error' });
const { tradePosition } = await server.ssrLoadModule('/src/features/backtest/tradeLedgerModel.ts');
const { TradeLedgerPanel } = await server.ssrLoadModule('/src/features/backtest/TradeLedgerPanel.tsx');
const { fetchTradeLedger, fetchTradeReviews, fetchRecommendationPerformance } = await server.ssrLoadModule('/src/lib/api.ts');
after(() => server.close());

const strategy = { version: 'risk-exit-v1.0', config_hash: 'opaque-hash', parameters: {
  exit: { stop_loss_pct: .055, take_profit_pct: .085, max_holding_sessions: 10 }, costs: { commission_bps: 3 }
} };
function record(code = '000001', board = 'main') {
  return { id: code, code, name: `股票${code}`, report_date: '20261105', exit_date: '20261106',
    scope: 'original_report', strategy_key: 'rule_a', classification_label: '目标价成交', net_return_pct: 8.3,
    decision_snapshot: { '机会标签': '趋势增强 / 换手充分', '交易板块代码': board, '换手率': 5 }, evidence: [],
    outcome: { status: 'closed', entry_date: '20261106', entry_execution: { fill_price: 10 }, take_profit_price: 10.85, stop_price: 9.45 }
  };
}

test('quantity estimate respects commission and main board round lots', () => {
  const position = tradePosition(record(), 10000, strategy);
  assert.equal(position.quantity, 900);
  assert.ok(Math.abs(position.amount - 9002.7) < .0001);
  assert.equal(position.basis, 'estimated');
  assert.ok(position.amount <= 10000);
});

test('STAR and Beijing respect minimum quantities and one-share increments', () => {
  assert.equal(tradePosition(record('688001', 'star'), 1999, strategy).quantity, 0);
  assert.equal(tradePosition(record('688001', 'star'), 10000, strategy).quantity, 999);
  assert.equal(tradePosition(record('920001', 'bse'), 999, strategy).quantity, 0);
  assert.equal(tradePosition(record('920001', 'bse'), 10000, strategy).quantity, 999);
});

test('unfilled orders are never assigned shares and recorded quantities are preserved', () => {
  const row = record();
  row.outcome.status = 'pending_entry';
  assert.equal(tradePosition(row, 10000, strategy).quantity, 0);
  row.outcome.status = 'closed';
  row.outcome.quantity = 200;
  assert.equal(tradePosition(row, 0, strategy).quantity, 200);
  assert.equal(tradePosition(row, 0, strategy).basis, 'recorded');
  delete row.outcome.quantity;
  assert.equal(tradePosition(row, 0, strategy).quantity, null);
});

test('daily table defaults to original recommendations and renders every stock with the sell plan', () => {
  const queryClient = new QueryClient();
  const group = { scope: 'original_report', strategy_key: 'rule_a', strategy, metrics: {}, patterns: [], classifications: {}, overlap_skipped: 0 };
  queryClient.setQueryData(['trade-reviews', '20261108', []], { groups: [
    { ...group, scope: 'historical_backfill' }, group
  ] });
  queryClient.setQueryData(['trading-calendar'], { today: '2026-11-08', dates: ['2026-11-05', '2026-11-06'] });
  queryClient.setQueryData(['trade-ledger', '20261108', 'original_report', 'rule_a', null, []], {
    buy_date: '20261106', days: [{ date: '20261106', filled_count: 30 }], day_metrics: { filled_count: 30, closed_count: 30 },
    records: Array.from({ length: 30 }, (_, index) => record(String(index).padStart(6, '0')))
  });
  const html = renderToStaticMarkup(createElement(MantineProvider, null,
    createElement(QueryClientProvider, { client: queryClient }, createElement(TradeLedgerPanel, { asOfDate: '20261108' }))));
  for (const title of ['每日交易记录', '买入日期', '买入原因', '买入数量', '买入金额', '预期卖出价', '止损价', '预算估算']) assert.ok(html.includes(title), title);
  assert.ok(html.includes('股票000029'), 'the last stock is visible, not cut off at 8 or 20');
  assert.match(html, /value="原始推荐"/);
  assert.ok(html.includes('10.85'));
  assert.ok(html.includes('未记录实际股数'));
  assert.ok(!html.includes('opaque-hash'), 'technical hash is hidden from the main table');
  queryClient.clear();
});

test('review, daily ledger and replay requests carry global board exclusions', async () => {
  const original = globalThis.fetch;
  const urls = [];
  globalThis.fetch = async (url) => { urls.push(String(url)); return new Response('{}', { status: 200, headers: { 'Content-Type': 'application/json' } }); };
  try {
    const boards = ['startup', 'star', 'bse'];
    await fetchTradeReviews('20261108', boards);
    await fetchTradeLedger({ as_of_date: '20261108', scope: 'original_report', strategy_key: 'rule_a', exclude_boards: boards });
    await fetchRecommendationPerformance({ exclude_boards: boards });
    assert.equal(urls.length, 3);
    for (const url of urls) assert.deepEqual(new URL(url, 'http://localhost').searchParams.getAll('exclude_boards'), ['startup', 'star', 'bse']);
  } finally { globalThis.fetch = original; }
});
