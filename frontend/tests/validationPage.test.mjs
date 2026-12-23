import assert from 'node:assert/strict';
import { after, test } from 'node:test';
import { fileURLToPath } from 'node:url';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MantineProvider } from '@mantine/core';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { createMemoryHistory, createRootRoute, createRoute, createRouter, RouterProvider } from '@tanstack/react-router';
import { createServer } from 'vite';
import 'dayjs/locale/zh-cn.js';

const server = await createServer({ root: fileURLToPath(new URL('..', import.meta.url)), server: { middlewareMode: true }, logLevel: 'error' });
const { BacktestPage } = await server.ssrLoadModule('/src/features/backtest/BacktestPage.tsx');
const { BacktestTable } = await server.ssrLoadModule('/src/components/BacktestTable.tsx');
const { validTradingDates, previousTradingDate } = await server.ssrLoadModule('/src/lib/tradingDates.ts');
const { TradingDatePicker } = await server.ssrLoadModule('/src/components/TradingDatePicker.tsx');
after(() => server.close());

async function renderValidation(boughtCount, reportDate = '2026-11-03') {
  const queryClient = new QueryClient();
  queryClient.setQueryData(['learning-summary'], {});
  queryClient.setQueryData(['trading-calendar'], { today: '2026-11-08', dates: ['2026-11-03', '2026-11-04', '2026-11-05', '2026-11-06'] });
  queryClient.setQueryData(['screen-reports'], { dates: ['20261103'], latest: '20261103' });
  queryClient.setQueryData(['recommendation-performance', 'report', '20261103', []], {
    cohorts: [{ report_date: '20261103', status: 'pending_entry', candidate_count: 30, tracked_count: 0, curve: [], stocks: [], message: '等待行情' }],
    data_quality: { valuation_basis: '最近收盘' },
    outcome_metrics: { closed_count: boughtCount, filled_count: boughtCount, realized_win_rate_pct: 0 },
  });
  const state = {
    screenDate: reportDate, actualDate: '2026-11-08',
    setScreenDate() {}, setActualDate() {}, handleBacktest() {},
    backtest: { screen_date: '20261103', actual_date: '20261108', rows: [], summary: { candidate_count: 30, bought_count: boughtCount, entry_rate: 0, win_rate: 0 } }
  };
  const root = createRootRoute();
  const route = createRoute({ getParentRoute: () => root, path: '/backtest', validateSearch: () => ({ workspace: 'validation' }), component: () => createElement(BacktestPage, { state }) });
  const router = createRouter({ routeTree: root.addChildren([route]), history: createMemoryHistory({ initialEntries: ['/backtest?workspace=validation'] }) });
  await router.load();
  const html = renderToStaticMarkup(createElement(MantineProvider, null, createElement(QueryClientProvider, { client: queryClient }, createElement(RouterProvider, { router }))));
  queryClient.clear();
  return html;
}

test('shows an unavailable win rate when no simulated buy was triggered', async () => {
  assert.match(await renderValidation(0), /暂不统计/);
});

test('uses automatic strategy exits without a manually selected sell date', async () => {
  const html = await renderValidation(0);
  assert.match(html, /按策略自动生成/);
  assert.doesNotMatch(html, /选择要检查的交易日/);
  assert.match(html, /止盈、止损和最长持有期/);
});

test('explains a missing report on an open trading day', async () => {
  assert.match(await renderValidation(0, '2026-11-05'), /这一天还没有选股报告/);
});

test('keeps a measured zero win rate when simulated buys exist', async () => {
  const html = await renderValidation(2);
  assert.match(html, /0\.00%/);
  assert.doesNotMatch(html, /暂不统计/);
});

test('does not treat a missing risk observation as an untouched stop', () => {
  const queryClient = new QueryClient();
  const renderRisk = (touched) => renderToStaticMarkup(createElement(MantineProvider, null,
    createElement(QueryClientProvider, { client: queryClient }, createElement(BacktestTable, {
      rows: [{ 代码: '600259', 名称: '中稀有色', 是否买入: false, 买入方式: '缺少实际交易日行情', 盘中触及止损: touched }]
    }))));
  assert.match(renderRisk(null), /未验证/);
  assert.match(renderRisk(false), /未触及/);
  queryClient.clear();
});

test('date options exclude holidays absent from the calendar, weekends and future sessions', () => {
  const dates = validTradingDates(['2026-09-30', '2026-10-08', '2026-11-06', '2026-11-08', '2026-11-09'], '2026-11-08');
  assert.deepEqual(dates, ['2026-11-06', '2026-10-08', '2026-09-30']);
  assert.equal(previousTradingDate('2026-11-08', dates), '2026-11-06');
  assert.equal(previousTradingDate('2026-10-01', dates), '2026-09-30');
});

test('renders weekday calendar headings with closed and future dates disabled', () => {
  const queryClient = new QueryClient();
  queryClient.setQueryData(['trading-calendar'], { today: '2026-11-08', dates: ['2026-09-30', '2026-10-08', '2026-11-03', '2026-11-04', '2026-11-06'] });
  const renderMonth = (month) => renderToStaticMarkup(createElement(MantineProvider, null,
    createElement(QueryClientProvider, { client: queryClient }, createElement(TradingDatePicker, {
      label: '选股报告日期', value: '2026-11-06', onChange() {}, date: month,
      popoverProps: { opened: true, withinPortal: false, transitionProps: { duration: 0 } }
    }))));
  const november = renderMonth('2026-11-01');
  assert.match(november, /周一/);
  assert.match(november, /周日/);
  const button = (html, date) => html.match(new RegExp('<button[^>]*aria-label="' + date + '[^"\\n]*"[^>]*>', 'g'))?.[0] ?? '';
  assert.ok(button(november, '2026-11-06'), 'a valid Friday is present');
  assert.doesNotMatch(button(november, '2026-11-06'), /disabled/);
  assert.match(button(november, '2026-11-08'), /disabled/);
  assert.match(button(november, '2026-11-09'), /disabled/);
  assert.match(button(renderMonth('2026-10-01'), '2026-10-01'), /disabled/);
  queryClient.clear();
});
