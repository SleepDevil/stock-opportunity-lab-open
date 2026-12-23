import type { CompleteTradeReview, RecommendationStrategySnapshot } from '../../types/api';
import { formatNumber, formatPct } from '../../lib/format';

export function tradePosition(record: CompleteTradeReview, budget: number, strategy?: RecommendationStrategySnapshot) {
  const price = record.outcome.entry_execution?.fill_price;
  const filled = ['closed', 'open'].includes(record.outcome.status ?? '') && price != null && price > 0 && Number.isFinite(price);
  if (!filled) return { quantity: 0, amount: 0, basis: 'unfilled' as const };
  const saved = record.outcome.quantity;
  const commission = Math.max(0, strategy?.parameters?.costs?.commission_bps ?? 0) / 10_000;
  if (saved != null && Number.isInteger(saved) && saved > 0) {
    return { quantity: saved, amount: saved * price * (1 + commission), basis: 'recorded' as const };
  }
  if (!Number.isFinite(budget) || budget <= 0) return { quantity: null, amount: null, basis: 'unknown' as const };
  const board = record.decision_snapshot['交易板块代码'];
  const star = board === 'star' || record.code.startsWith('688');
  const bse = board === 'bse' || /^(4|8|92)/.test(record.code);
  const minimum = star ? 200 : 100;
  const affordable = Math.floor(budget / (price * (1 + commission)));
  const quantity = affordable < minimum ? 0 : star || bse ? affordable : Math.floor(affordable / 100) * 100;
  return { quantity, amount: quantity * price * (1 + commission), basis: 'estimated' as const };
}

export function ledgerStrategyLabel(strategy: RecommendationStrategySnapshot) {
  const exit = strategy.parameters?.exit;
  if (!exit) return strategy.name || '买卖规则';
  return `止损 ${formatPct((exit.stop_loss_pct ?? 0) * 100)} · 止盈 ${formatPct((exit.take_profit_pct ?? 0) * 100)} · 最长 ${exit.max_holding_sessions ?? '—'} 个交易日`;
}

export function buyReason(record: CompleteTradeReview) {
  const f = record.decision_snapshot;
  const facts = [];
  for (const [key, suffix] of [['涨跌幅', '%'], ['换手率', '%'], ['量比', '']] as const) {
    const value = f[key];
    if (typeof value === 'number' && Number.isFinite(value)) facts.push(`${key} ${formatNumber(value, 2)}${suffix}`);
  }
  if (f['名称题材']) facts.push(`名称联动 ${f['名称题材']}`);
  return { reason: String(f['机会标签'] || '原报告未记录入选原因').split('/').map(t => t.trim()).join(' · '), facts };
}
