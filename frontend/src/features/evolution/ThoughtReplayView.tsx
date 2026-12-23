import { useEffect, useMemo, useRef, useState } from 'react';
import { AnimatePresence, motion } from 'framer-motion';
import { Check, Copy, Play, Radio, Radar, ShieldCheck, Target, Zap } from 'lucide-react';
import type { EvolutionDecisionItem } from '../../types/api';
import { SpotlightCard } from './MotionPrimitives';

type DecisionFilter = 'ALL' | 'BUY' | 'SELL' | 'VETO';

type ThoughtReplayViewProps = {
  decisions: EvolutionDecisionItem[];
  initialDecisionId?: string;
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
 * 脉冲思维回放工作台：左侧弹簧筛选历史决策，右侧沿发光神经导管逐级重演 AI 思考链。
 */
export function ThoughtReplayView({ decisions, initialDecisionId }: ThoughtReplayViewProps) {
  const [filterType, setFilterType] = useState<DecisionFilter>('ALL');
  const [keyword, setKeyword] = useState('');
  const [selectedId, setSelectedId] = useState<string>(initialDecisionId ?? '');
  const [replayNonce, setReplayNonce] = useState<number>(0);
  const [copiedId, setCopiedId] = useState<string>('');
  const detailRef = useRef<HTMLDivElement | null>(null);

  // 当从 3D 星云或复盘光带跳转带入指定决策 ID 时自动定位
  useEffect(() => {
    if (!initialDecisionId) return;
    setFilterType('ALL');
    setKeyword('');
    setSelectedId(initialDecisionId);
    setReplayNonce((n) => n + 1);
  }, [initialDecisionId]);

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
    setReplayNonce((n) => n + 1);
    if (typeof window !== 'undefined' && window.innerWidth <= 1024) {
      window.setTimeout(() => {
        detailRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' });
      }, 60);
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
      <SpotlightCard className="evo-replay-sidebar">
        <div className="evo-filter-row">
          <div className="evo-segmented evo-segmented-full" role="tablist" aria-label="决策类型筛选">
            {([
              ['ALL', '全部'],
              ['BUY', '买入'],
              ['SELL', '卖出'],
              ['VETO', '否决'],
            ] as const).map(([key, label]) => {
              const active = filterType === key;
              return (
                <button
                  key={key}
                  type="button"
                  role="tab"
                  className="evo-seg-tab evo-seg-rel"
                  aria-selected={active}
                  onClick={() => setFilterType(key)}
                >
                  {active ? (
                    <motion.span
                      layoutId="replay-filter-pill"
                      className="evo-seg-pill-bg"
                      transition={{ type: 'spring', stiffness: 420, damping: 32 }}
                    />
                  ) : null}
                  <span className="evo-seg-label">
                    {label} <span className="evo-tab-count evo-num">{typeCounts[key]}</span>
                  </span>
                </button>
              );
            })}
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
              <div style={{ padding: '20px 18px' }} className="evo-meta-text">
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
      </SpotlightCard>

      <div ref={detailRef} className="evo-replay-stage">
        <SpotlightCard beam>
          {!activeItem ? (
            <p className="evo-meta-text">从左侧选择一条决策记录，重演完整的 AI 思考脉冲。</p>
          ) : (
            <>
              <div className="evo-bento-head">
                <div>
                  <h2 className="evo-h2">
                    {activeItem.name}（{activeItem.code}）思维脉冲回放
                  </h2>
                  <div className="evo-meta-text evo-num" style={{ marginTop: 4 }}>
                    {activeItem.date} · {activeItem.session} · {activeItem.strategy_label || TYPE_LABELS[activeItem.decision_type]}
                  </div>
                </div>
                <div className="evo-replay-actions">
                  <button
                    type="button"
                    className="evo-ghost-pill"
                    onClick={() => setReplayNonce((n) => n + 1)}
                  >
                    <Play size={13} />
                    重演思考
                  </button>
                  {activeItem.trace?.conversation_id ? (
                    <button
                      type="button"
                      className="evo-ghost-pill"
                      onClick={() => handleCopyConvId(activeItem.trace?.conversation_id ?? '')}
                    >
                      {copiedId === activeItem.trace.conversation_id ? <Check size={13} /> : <Copy size={13} />}
                      {copiedId === activeItem.trace.conversation_id ? '已复制' : '会话 ID'}
                    </button>
                  ) : null}
                </div>
              </div>

              <AnimatePresence mode="wait">
                <motion.div
                  key={`${activeItem.id}-${replayNonce}`}
                  className="evo-neural-timeline"
                  initial="hidden"
                  animate="visible"
                >
                  <div className="evo-conduit-line" aria-hidden="true">
                    <motion.div
                      className="evo-conduit-beam"
                      initial={{ y: '-20%', opacity: 0.4 }}
                      animate={{ y: '115%', opacity: [0.4, 1, 0.2] }}
                      transition={{ duration: 1.8, repeat: Infinity, ease: 'easeInOut' }}
                    />
                  </div>

                  {/* Step 1: 信号捕获 */}
                  <motion.div
                    className="evo-pulse-step"
                    variants={{
                      hidden: { opacity: 0, x: 18 },
                      visible: { opacity: 1, x: 0 },
                    }}
                    transition={{ duration: 0.36, delay: 0.04, ease: [0.22, 1, 0.36, 1] }}
                  >
                    <span className="evo-step-node evo-node-cyan">
                      <Zap size={14} />
                    </span>
                    <div className="evo-step-glass">
                      <div className="evo-step-stage">信号捕获与触发依据</div>
                      <div className="evo-step-text">{activeItem.trigger_basis || '无额外触发描述。'}</div>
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
                  </motion.div>

                  {/* Step 2: 现场与板块共振 */}
                  <motion.div
                    className="evo-pulse-step"
                    variants={{
                      hidden: { opacity: 0, x: 18 },
                      visible: { opacity: 1, x: 0 },
                    }}
                    transition={{ duration: 0.36, delay: 0.16, ease: [0.22, 1, 0.36, 1] }}
                  >
                    <span className="evo-step-node evo-node-violet">
                      <Radar size={14} />
                    </span>
                    <div className="evo-step-glass">
                      <div className="evo-step-stage">现场盘口与板块共振</div>
                      {activeItem.market_snapshot ? (
                        <>
                          <div className="evo-kv-row">
                            <span>
                              雷达快照价{activeItem.market_snapshot.captured_at ? `（${activeItem.market_snapshot.captured_at.slice(11, 16)}）` : ''}：
                              <strong>{activeItem.market_snapshot.price ?? '—'} 元</strong>
                            </span>
                            <span>
                              涨跌：
                              <strong>
                                {activeItem.market_snapshot.pct_change !== null
                                  ? `${activeItem.market_snapshot.pct_change >= 0 ? '+' : ''}${activeItem.market_snapshot.pct_change}%`
                                  : '—'}
                              </strong>
                            </span>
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
                          <div className="evo-meta-text">
                            {activeItem.market_snapshot.notices.length > 0
                              ? `近 7 日公告排雷：${activeItem.market_snapshot.notices.join('；')}`
                              : '近 7 日无敏感公告雷。'}
                          </div>
                        </>
                      ) : activeItem.sector_context ? (
                        <>
                          {activeItem.sector_context.driving_themes?.length ? (
                            <div className="evo-step-text">关联驱动题材：{activeItem.sector_context.driving_themes.join(' / ')}</div>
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
                  </motion.div>

                  {/* Step 3: 三情景推演 */}
                  <motion.div
                    className="evo-pulse-step"
                    variants={{
                      hidden: { opacity: 0, x: 18 },
                      visible: { opacity: 1, x: 0 },
                    }}
                    transition={{ duration: 0.36, delay: 0.28, ease: [0.22, 1, 0.36, 1] }}
                  >
                    <span className="evo-step-node evo-node-indigo">
                      <Target size={14} />
                    </span>
                    <div className="evo-step-glass">
                      <div className="evo-step-stage">三情景预设推演</div>
                      <div className="evo-scenario-grid">
                        <div className="evo-scenario-item evo-sc-met">
                          <span className="evo-sc-label">达预期</span>
                          <span>{stripPlanPrefix(activeItem.plan_if_met) || '—'}</span>
                        </div>
                        <div className="evo-scenario-item evo-sc-miss">
                          <span className="evo-sc-label">不及预期</span>
                          <span>{stripPlanPrefix(activeItem.plan_if_miss) || '—'}</span>
                        </div>
                        <div className="evo-scenario-item evo-sc-stop">
                          <span className="evo-sc-label">破位止损</span>
                          <span>{stripPlanPrefix(activeItem.plan_if_stop) || '—'}</span>
                        </div>
                      </div>
                    </div>
                  </motion.div>

                  {/* Step 4: 后验结果与进化归因 */}
                  <motion.div
                    className="evo-pulse-step"
                    variants={{
                      hidden: { opacity: 0, x: 18 },
                      visible: { opacity: 1, x: 0 },
                    }}
                    transition={{ duration: 0.36, delay: 0.4, ease: [0.22, 1, 0.36, 1] }}
                  >
                    <span className="evo-step-node evo-node-emerald">
                      <ShieldCheck size={14} />
                    </span>
                    <div className="evo-step-glass">
                      <div className="evo-step-stage">后验对账与进化归因</div>
                      <div className={outcomeColorClass(activeItem.outcome_status)} style={{ fontWeight: 600 }}>
                        {activeItem.outcome_label}
                      </div>
                      {activeItem.failure_reason ? (
                        <div className="evo-meta-text" style={{ marginTop: 4 }}>
                          复盘归因：{activeItem.failure_reason}
                        </div>
                      ) : null}
                    </div>
                  </motion.div>

                  {/* Step 5: 可选推送溯源 */}
                  {activeItem.trace ? (
                    <motion.div
                      className="evo-pulse-step"
                      variants={{
                        hidden: { opacity: 0, x: 18 },
                        visible: { opacity: 1, x: 0 },
                      }}
                      transition={{ duration: 0.36, delay: 0.52, ease: [0.22, 1, 0.36, 1] }}
                    >
                      <span className="evo-step-node evo-node-cyan">
                        <Radio size={14} />
                      </span>
                      <div className="evo-step-glass">
                        <div className="evo-step-stage">飞书推送溯源</div>
                        <div className="evo-kv-row">
                          <span>推送时间：<strong>{activeItem.trace.sent_at}</strong></span>
                          <span>标题：<strong>{activeItem.trace.title}</strong></span>
                        </div>
                      </div>
                    </motion.div>
                  ) : null}
                </motion.div>
              </AnimatePresence>
            </>
          )}
        </SpotlightCard>
      </div>
    </div>
  );
}
