import type { RegulatorySignal } from '../../types/api';

export function isRegulatorySignalVisible(signal: Pick<RegulatorySignal, 'rule' | 'status'>, view: string): boolean {
  return view === 'severe'
    ? signal.rule !== 'ordinary' && signal.rule !== 'turnover'
    : view === 'warning' && signal.status === 'warning';
}

export function regulatoryTriggerGap(signal: Pick<RegulatorySignal, 'trigger_price' | 'direction'>, price?: number): number | null {
  if ((signal.direction !== 'up' && signal.direction !== 'down')
    || typeof price !== 'number' || !Number.isFinite(price) || price <= 0
    || typeof signal.trigger_price !== 'number' || !Number.isFinite(signal.trigger_price) || signal.trigger_price <= 0) return null;
  const cents = Math.round(signal.trigger_price * 100) - Math.round(price * 100);
  return (signal.direction === 'down' ? -cents : cents) / 100;
}
