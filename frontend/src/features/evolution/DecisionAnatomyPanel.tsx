import { useMemo, useRef, useState } from 'react';
import { Check, Copy } from 'lucide-react';
import type { EvolutionDecisionItem } from '../../types/api';

type DecisionFilter = 'ALL' | 'BUY' | 'SELL' | 'VETO';

type PanelProps = {
  decisions: EvolutionDecisionItem[];
};

const TYPE_LABELS: Record<EvolutionDecisionItem['decision_type'], string> = {
  BUY: '买入建议',
  SELL: '卖出复盘',
  VETO: '风控否决',
};

const TYPE_PILL_CLASSES: Record<EvolutionDecisionItem['decision_type'], string> = {
  BUY: 'evo-type-pill evo-type-buy',
  SELL: 'evo-type-pill evo-type-sell',
  VETO: 'evo-type-pill evo-type-veto',
};

function outcomeColorClass(status: string): string {
  const upper = status.toUpperCase();
  if (upper.includes('MET') || upper.includes('GOOD') || upper === 'T0_ON_TRACK') {
    return 'evo-text-green';
  }
  if (upper.includes('MISSED') || upper.includes('STOP') || upper.includes('EARLY') || upper.includes('FALSE')) {
    return 'evo-text-red';
  }
  return 'evo-text-muted';
}

/**
 * 防御性剥离预设剧本中自带的重复前缀，避免前端标签与文本内容双重拼接。
 */
function stripPlanPrefix(raw: string): string {
  return raw.replace(/^(?:(?:达预期|不及预期|破位止损|破位证伪)[：:]\s*)+/, '').trim();
}

/**
 * 格式化决策列表右侧的后验收益指标，避免卖出卖飞场景下出现正收益标绿的语义误导。
 */
function renderDecisionReturnBadge(item: EvolutionDecisionItem): { text: string; className: string } {
  if (item.actual_ret_pct === null) {
    return {
      text: item.outcome_status === 'PENDING' ? '待验证' : '—',
      className: 'evo-text-muted evo-num',
    };
  }
  const signed = `${item.actual_ret_pct >= 0 ? '+' : ''}${item.actual_ret_pct.toFixed(2)}%`;
  const upper = item.outcome_status.toUpperCase();
  if (item.decision_type === 'SELL') {
    const isSoldEarly = upper.includes('EARLY');
    return {
      text: `卖后最高 ${signed}`,
      className: `${isSoldEarly ? 'evo-text-red' : 'evo-text-green'} evo-num`,
    };
  }
  return {
    text: signed,
    className: `${item.actual_ret_pct >= 0 ? 'evo-text-green' : 'evo-text-red'} evo-num`,
  };
}

/**
 * 决策思考解剖双栏面板：左侧按类型与关键词筛选历史决策，右侧呈现结构化思考链与现场证据。
 */
export function DecisionAnatomyPanel({ decisions }: PanelProps) {
  const [filterType, setFilterType] = useState<DecisionFilter>('ALL');
  const [keyword, setKeyword] = useState('');
  const [selectedId, setSelectedId] = useState<string>('');
  const [copiedId, setCopiedId] = useState<string>('');
  const detailRef = useRef<HTMLDivElement | null>(null);

  const typeCounts = useMemo(() => {
    const counts: Record<DecisionFilter, number> = {
      ALL: decisions.length,
      BUY: 0,
      SELL: 0,
      VETO: 0,
    };
    for (const d of decisions) {
      counts[d.decision_type] += 1;
    }
    return counts;
  }, [decisions]);

  const filtered = useMemo(() => {
    const kw = keyword.trim().toLowerCase();
    return decisions.filter((item) => {
      if (filterType !== 'ALL' && item.decision_type !== filterType) {
        return false;
      }
      if (!kw) return true;
      return (
        item.name.toLowerCase().includes(kw) ||
        item.code.toLowerCase().includes(kw) ||
        item.strategy_label.toLowerCase().includes(kw) ||
        item.date.toLowerCase().includes(kw)
      );
    });
  }, [decisions, filterType, keyword]);

  const activeItem = useMemo(() => {
    return filtered.find((d) => d.id === selectedId) ?? filtered[0] ?? null;
  }, [filtered, selectedId]);

  const handleSelectDecision = (id: string): void => {
    setSelectedId(id);
    if (typeof window !== 'undefined' && window.innerWidth <= 1024) {
      window.setTimeout(() => {
        detailRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' });
      }, 40);
    }
  };

  const handleCopyConvId = (convId: string): void => {
    if (!navigator.clipboard) return;
    void navigator.clipboard.writeText(convId).then(() => {
      setCopiedId(convId);
      window.setTimeout(() => setCopiedId(''), 1800);
    });
  };

  return (
    <div className="evo-anatomy-layout">
      <div className="evo-panel">
        <div className="evo-filter-row">
          <div className="evo-segmented evo-segmented-full" role="tablist" aria-label="决策类型筛选">
            {([
              ['ALL', '全部'],
              ['BUY', '买入'],
              ['SELL', '卖出'],
              ['VETO', '否决'],
            ] as const).map(([key, label]) => (
              <button
                key={key}
                type="button"
                role="tab"
                className="evo-seg-tab"
                aria-selected={filterType === key}
                onClick={() => setFilterType(key)}
              >
                {label} <span className="evo-tab-count evo-num">{typeCounts[key]}</span>
              </button>
            ))}
          </div>
          <input
            type="search"
            className="evo-search-input"
            placeholder="搜索股票名称、代码、日期或战法"
            value={keyword}
            onChange={(e) => setKeyword(e.target.value)}
          />
        </div>

        <div className="evo-decision-list-wrap">
          <div className="evo-decision-list">
            {filtered.length === 0 ? (
              <div style={{ padding: '20px 22px' }} className="evo-meta-text">
                没有匹配的决策记录。
              </div>
            ) : (
              filtered.map((item) => {
                const isSelected = activeItem?.id === item.id;
                const retBadge = renderDecisionReturnBadge(item);
                return (
                  <button
                    key={item.id}
                    type="button"
                    className="evo-decision-row"
                    aria-selected={isSelected}
                    onClick={() => handleSelectDecision(item.id)}
                  >
                    <div className="evo-row-top">
                      <span className="evo-row-name">
                        {item.name} <span className="evo-meta-text evo-num">{item.code}</span>
                      </span>
                      <span className={TYPE_PILL_CLASSES[item.decision_type]}>
                        {TYPE_LABELS[item.decision_type]}
                      </span>
                    </div>
                    <div className="evo-row-meta">
                      <span className="evo-num">{item.date} {item.session}</span>
                      <span className={retBadge.className}>{retBadge.text}</span>
                    </div>
                  </button>
                );
              })
            )}
          </div>
          {filtered.length > 8 ? <div className="evo-list-fade" aria-hidden="true" /> : null}
        </div>
      </div>

      <div className="evo-panel" ref={detailRef}>
        {!activeItem ? (
          <p className="evo-meta-text">从左侧选择一条决策记录，查看其完整的结构化思考解剖。</p>
        ) : (
          <>
            <div className="evo-section-head">
              <div>
                <h2 className="evo-h2">
                  {activeItem.name}（{activeItem.code}）思考解剖
                </h2>
                <div className="evo-meta-text evo-num">
                  {activeItem.date} · {activeItem.session} · {activeItem.strategy_label || TYPE_LABELS[activeItem.decision_type]}
                </div>
              </div>
              {activeItem.trace?.conversation_id ? (
                <button
                  type="button"
                  className="evo-copy-btn"
                  onClick={() => handleCopyConvId(activeItem.trace?.conversation_id ?? '')}
                >
                  {copiedId === activeItem.trace.conversation_id ? <Check size={14} /> : <Copy size={14} />}
                  {copiedId === activeItem.trace.conversation_id ? '已复制会话 ID' : '复制会话 ID'}
                </button>
              ) : null}
            </div>

            <div className="evo-steps-chain">
              <div className="evo-step-block">
                <div className="evo-step-stage">触发与依据</div>
                <div className="evo-step-content">
                  <div>{activeItem.trigger_basis || '无额外触发描述。'}</div>
                  <div className="evo-kv-row">
                    <span>
                      {activeItem.decision_type === 'SELL' ? '卖出参考价' : '建议参考价'}：
                      <strong>{activeItem.entry_price !== null ? `${activeItem.entry_price} 元` : '—'}</strong>
                    </span>
                    {activeItem.stop_loss_price !== null ? (
                      <span>硬止损：<strong>{activeItem.stop_loss_price} 元</strong></span>
                    ) : null}
                  </div>
                </div>
              </div>

              <div className="evo-step-block">
                <div className="evo-step-stage">现场与板块共振</div>
                <div className="evo-step-content">
                  {activeItem.market_snapshot ? (
                    <>
                      <div className="evo-kv-row">
                        <span>
                          雷达快照价{activeItem.market_snapshot.captured_at ? `（${activeItem.market_snapshot.captured_at.slice(11, 16)}）` : ''}：
                          <strong>{activeItem.market_snapshot.price ?? '—'} 元</strong>
                        </span>
                        <span>涨跌：<strong>{activeItem.market_snapshot.pct_change !== null ? `${activeItem.market_snapshot.pct_change >= 0 ? '+' : ''}${activeItem.market_snapshot.pct_change}%` : '—'}</strong></span>
                        <span>成交额：<strong>{activeItem.market_snapshot.amount_yi !== null ? `${activeItem.market_snapshot.amount_yi} 亿` : '—'}</strong></span>
                        <span>量比：<strong>{activeItem.market_snapshot.est_vol_ratio_5d ?? '—'}</strong></span>
                        {activeItem.market_snapshot.bid1_seal_yi !== null ? (
                          <span>买一封单：<strong>{activeItem.market_snapshot.bid1_seal_yi} 亿</strong></span>
                        ) : null}
                      </div>
                      {activeItem.market_snapshot.top_theme || activeItem.market_snapshot.sector_regime_label ? (
                        <div className="evo-meta-text">
                          真题材：{activeItem.market_snapshot.top_theme || '—'} · {activeItem.market_snapshot.sector_regime_label || '—'}
                        </div>
                      ) : null}
                      {activeItem.market_snapshot.notices.length > 0 ? (
                        <div className="evo-meta-text">
                          近 7 日公告排雷：{activeItem.market_snapshot.notices.join('；')}
                        </div>
                      ) : (
                        <div className="evo-meta-text">近 7 日无敏感公告雷。</div>
                      )}
                    </>
                  ) : activeItem.sector_context ? (
                    <>
                      {activeItem.sector_context.driving_themes?.length ? (
                        <div>关联驱动题材：{activeItem.sector_context.driving_themes.join(' / ')}</div>
                      ) : null}
                      {activeItem.sector_context.sell_day_pioneer_signals_20261217?.length ? (
                        <div className="evo-meta-text">
                          卖出日先锋先兆：{activeItem.sector_context.sell_day_pioneer_signals_20261217.join('；')}
                        </div>
                      ) : null}
                      {activeItem.sector_context.rebound_day_linkage_20261221 ? (
                        <div className="evo-meta-text">
                          联动验证：{activeItem.sector_context.rebound_day_linkage_20261221}
                        </div>
                      ) : null}
                    </>
                  ) : (
                    <div className="evo-meta-text">该条记录未留存当日盘中快照（早盘或历史导入记录）。</div>
                  )}
                </div>
              </div>

              <div className="evo-step-block">
                <div className="evo-step-stage">三情景预设剧本</div>
                <div className="evo-step-content">
                  <div>达预期：{stripPlanPrefix(activeItem.plan_if_met) || '—'}</div>
                  <div>不及预期：{stripPlanPrefix(activeItem.plan_if_miss) || '—'}</div>
                  <div>破位止损：{stripPlanPrefix(activeItem.plan_if_stop) || '—'}</div>
                </div>
              </div>

              <div className="evo-step-block">
                <div className="evo-step-stage">后验结果与归因</div>
                <div className="evo-step-content">
                  <div className={outcomeColorClass(activeItem.outcome_status)}>
                    {activeItem.outcome_label}
                  </div>
                  {activeItem.failure_reason ? (
                    <div className="evo-meta-text">复盘归因：{activeItem.failure_reason}</div>
                  ) : null}
                </div>
              </div>

              {activeItem.trace ? (
                <div className="evo-step-block">
                  <div className="evo-step-stage">推送溯源</div>
                  <div className="evo-step-content">
                    <div className="evo-kv-row">
                      <span>推送时间：<strong>{activeItem.trace.sent_at}</strong></span>
                      <span>标题：<strong>{activeItem.trace.title}</strong></span>
                    </div>
                  </div>
                </div>
              ) : null}
            </div>
          </>
        )}
      </div>
    </div>
  );
}
