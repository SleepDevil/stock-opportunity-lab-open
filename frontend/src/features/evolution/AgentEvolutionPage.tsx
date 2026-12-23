import { useMemo, useRef, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Link } from '@tanstack/react-router';
import { AnimatePresence, motion } from 'framer-motion';
import {
  Activity,
  ArrowLeft,
  ArrowUpRight,
  ChevronDown,
  ChevronRight,
  Minus,
  Network,
  Orbit,
  Plus,
  RefreshCw,
  RotateCcw,
  ScrollText,
  Sparkles,
  X,
} from 'lucide-react';
import { fetchAgentEvolutionOverview } from '../../lib/api';
import { mapSectionShortLabel } from './EvolutionCharts';
import { EvolutionMarkdown } from './EvolutionMarkdown';
import { EvolutionPulseView } from './EvolutionPulseView';
import { AnimatedCounter, SpotlightCard } from './MotionPrimitives';
import { NeuralBrainCanvas } from './NeuralBrainCanvas';
import type { NeuralBrainHandle, NeuralLayerFilter, NeuralSelection } from './NeuralBrainCanvas';
import { ThoughtReplayView } from './ThoughtReplayView';
import './evolution.css';

type SpatialMode = 'nebula' | 'pulse' | 'replay' | 'archive';

const ARCHIVE_SLOTS = [
  { slot: 'morning', shortLabel: '09:25 早盘', fullLabel: '09:25 早盘竞价' },
  { slot: 'tail_end', shortLabel: '14:40 尾盘', fullLabel: '14:40 尾盘决断' },
  { slot: 'postclose', shortLabel: '15:10 复盘', fullLabel: '15:10 收盘复盘' },
] as const;

const DOCK_ITEMS = [
  { key: 'nebula', label: '神经星云', icon: Orbit },
  { key: 'pulse', label: '进化脉冲', icon: Activity },
  { key: 'replay', label: '思维回放', icon: Network },
  { key: 'archive', label: '简报卷轴', icon: ScrollText },
] as const;

/**
 * 活体神经网络星云版「Agent 神经进化舱」：全屏可旋转 3D 神经大脑、VisionOS 液态玻璃浮窗、极光脉冲魔方与思维回放。
 */
export function AgentEvolutionPage() {
  const [mode, setMode] = useState<SpatialMode>('nebula');
  const [layerFilter, setLayerFilter] = useState<NeuralLayerFilter>('ALL');
  const [nebulaSearch, setNebulaSearch] = useState('');
  const [selection, setSelection] = useState<NeuralSelection | null>(null);
  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(null);
  const [expandedRuleId, setExpandedRuleId] = useState<string>('');
  const [replayTargetId, setReplayTargetId] = useState<string>('');
  const [selectedArchiveDate, setSelectedArchiveDate] = useState<string>('');
  const [selectedArchiveSlot, setSelectedArchiveSlot] = useState<string>('');
  const brainRef = useRef<NeuralBrainHandle | null>(null);

  const { data, isLoading, isFetching, error, refetch } = useQuery({
    queryKey: ['agent-evolution-overview'],
    queryFn: fetchAgentEvolutionOverview,
    staleTime: 30_000,
  });

  const activeArchiveDay = useMemo(() => {
    const days = data?.archives ?? [];
    return days.find((d) => d.date === selectedArchiveDate) ?? days[0] ?? null;
  }, [data?.archives, selectedArchiveDate]);

  const activeArchiveEntry = useMemo(() => {
    const entries = activeArchiveDay?.entries ?? [];
    return entries.find((e) => e.slot === selectedArchiveSlot) ?? entries[0] ?? null;
  }, [activeArchiveDay, selectedArchiveSlot]);

  const handleJumpToDecision = (decisionId: string): void => {
    setReplayTargetId(decisionId);
    setSelection(null);
    setSelectedNodeId(null);
    setMode('replay');
  };

  const handleNodeSelect = (nextSel: NeuralSelection | null, nodeId: string | null): void => {
    setSelection(nextSel);
    setSelectedNodeId(nodeId);
    setExpandedRuleId('');
  };

  const stats = data?.summary_stats;

  return (
    <div className="evo-space">
      {/* 深空流体极光背景层（GPU transform 合成） */}
      <div className="evo-aurora-bg" aria-hidden="true">
        <span className="evo-orb evo-orb-violet" />
        <span className="evo-orb evo-orb-cyan" />
        <span className="evo-orb evo-orb-indigo" />
        <span className="evo-grid-veil" />
      </div>

      {/* 顶部极简悬浮玻璃导航岛 */}
      <header className="evo-float-header">
        <div className="evo-header-island evo-island-left">
          <Link to="/" className="evo-back-pill">
            <ArrowLeft size={15} />
            <span>选股台</span>
          </Link>
          <span className="evo-island-sep" aria-hidden="true" />
          <h1 className="evo-space-brand">
            <Sparkles size={17} className="evo-icon-cyan" />
            <span>Agent 神经进化舱</span>
          </h1>
        </div>

        <div className="evo-header-island evo-island-right">
          {stats ? (
            <div className="evo-micro-telemetry">
              <span className="evo-micro-item">
                达标 <AnimatedCounter value={stats.cumulative_win_rate_pct} decimals={1} suffix="%" className="evo-text-cyan" />
              </span>
              <span className="evo-micro-dot" aria-hidden="true" />
              <span className="evo-micro-item">
                规则 <AnimatedCounter value={stats.knowledge_rule_count} className="evo-text-violet" />
              </span>
              <span className="evo-micro-dot" aria-hidden="true" />
              <span className="evo-micro-item">
                战例 <AnimatedCounter value={stats.knowledge_case_count} className="evo-text-amber" />
              </span>
            </div>
          ) : null}
          <button
            type="button"
            className="evo-circle-btn"
            onClick={() => void refetch()}
            disabled={isFetching}
            title="同步最新记忆"
            aria-label="刷新记忆"
          >
            <RefreshCw size={15} className={isFetching ? 'evo-spin' : undefined} />
          </button>
        </div>
      </header>

      {/* 主空间内容 */}
      {isLoading ? (
        <div className="evo-center-state">
          <div className="evo-loading-orb" />
          <p className="evo-meta-text">正在唤醒 AI 神经记忆星云...</p>
        </div>
      ) : error ? (
        <div className="evo-center-state">
          <SpotlightCard>
            <h2 className="evo-h2">神经连接中断</h2>
            <p className="evo-meta-text" style={{ marginTop: 8 }}>
              {error instanceof Error ? error.message : '请确认本地后端服务（127.0.0.1:8000）已启动。'}
            </p>
          </SpotlightCard>
        </div>
      ) : data && stats ? (
        <AnimatePresence mode="wait">
          {mode === 'nebula' ? (
            <motion.section
              key="mode-nebula"
              className="evo-nebula-stage"
              initial={{ opacity: 0 }}
              animate={{ opacity: 1 }}
              exit={{ opacity: 0 }}
              transition={{ duration: 0.28 }}
            >
              <NeuralBrainCanvas
                handleRef={brainRef}
                sections={data.knowledge.sections}
                decisions={data.decisions}
                winRatePct={stats.cumulative_win_rate_pct}
                layerFilter={layerFilter}
                searchQuery={nebulaSearch}
                selectedId={selectedNodeId}
                onSelect={handleNodeSelect}
              />

              {/* 左上轻盈标题提示 */}
              <div className="evo-nebula-caption">
                <div className="evo-caption-title">拖拽旋转 · 点击神经元检视记忆</div>
                <div className="evo-caption-legend">
                  <span><i className="evo-dot evo-dot-cyan" />纪律星团 {data.knowledge.sections.length}</span>
                  <span><i className="evo-dot evo-dot-amber" />战例规则 {stats.knowledge_case_count}</span>
                  <span><i className="evo-dot evo-dot-emerald" />达标脉冲</span>
                  <span><i className="evo-dot evo-dot-rose" />卖飞警示</span>
                </div>
              </div>

              {/* 左下悬浮控制胶囊 */}
              <div className="evo-nebula-controls">
                <div className="evo-layer-pills" role="group" aria-label="神经图层过滤">
                  {([
                    ['ALL', '全脑'],
                    ['KNOWLEDGE', '纪律星团'],
                    ['DECISIONS', '实战脉冲'],
                  ] as const).map(([key, label]) => (
                    <button
                      key={key}
                      type="button"
                      className="evo-mini-pill"
                      aria-pressed={layerFilter === key}
                      onClick={() => setLayerFilter(key)}
                    >
                      {label}
                    </button>
                  ))}
                </div>
                <input
                  type="search"
                  className="evo-nebula-search"
                  placeholder="定位股名或规则..."
                  value={nebulaSearch}
                  onChange={(e) => setNebulaSearch(e.target.value)}
                />
                <div className="evo-zoom-group">
                  <button type="button" className="evo-zoom-btn" onClick={() => brainRef.current?.zoomIn()} title="放大" aria-label="放大">
                    <Plus size={14} />
                  </button>
                  <button type="button" className="evo-zoom-btn" onClick={() => brainRef.current?.zoomOut()} title="缩小" aria-label="缩小">
                    <Minus size={14} />
                  </button>
                  <button type="button" className="evo-zoom-btn" onClick={() => brainRef.current?.resetView()} title="重置视角" aria-label="重置视角">
                    <RotateCcw size={13} />
                  </button>
                </div>
              </div>

              {/* 右侧 VisionOS 液态玻璃检视抽屉 */}
              <AnimatePresence>
                {selection ? (
                  <motion.aside
                    key={selectedNodeId ?? 'inspector'}
                    className="evo-glass-drawer"
                    initial={{ opacity: 0, x: 42, scale: 0.97 }}
                    animate={{ opacity: 1, x: 0, scale: 1 }}
                    exit={{ opacity: 0, x: 42, scale: 0.97 }}
                    transition={{ type: 'spring', stiffness: 320, damping: 30 }}
                  >
                    <div className="evo-drawer-head">
                      <div>
                        <div className="evo-drawer-kicker">
                          {selection.kind === 'core'
                            ? '中枢核心'
                            : selection.kind === 'section'
                              ? `纪律星团 · ${selection.section.rules.length} 条规则`
                              : selection.kind === 'rule'
                                ? selection.sectionTitle
                                : `实战脉冲 · ${selection.decision.date}`}
                        </div>
                        <h2 className="evo-drawer-title">
                          {selection.kind === 'core'
                            ? 'AI 进化总览'
                            : selection.kind === 'section'
                              ? selection.shortTitle
                              : selection.kind === 'rule'
                                ? selection.rule.title
                                : `${selection.decision.name}（${selection.decision.code}）`}
                        </h2>
                      </div>
                      <button
                        type="button"
                        className="evo-circle-btn"
                        onClick={() => handleNodeSelect(null, null)}
                        aria-label="关闭检视面板"
                      >
                        <X size={16} />
                      </button>
                    </div>

                    <div className="evo-drawer-body">
                      {selection.kind === 'core' ? (
                        <div className="evo-drawer-stack">
                          <p className="evo-meta-text">
                            近 {data.memory.window_days} 日已追踪 {stats.buy_total} 笔建议，已结算 {stats.buy_filled} 笔，累计达标率{' '}
                            <strong className="evo-text-cyan">{stats.cumulative_win_rate_pct.toFixed(1)}%</strong>。
                          </p>
                          <div className="evo-sub-head">最新提炼教训</div>
                          <ul className="evo-lesson-pulse-list">
                            {data.memory.concise_lessons.map((lesson, idx) => (
                              <li key={idx} className="evo-lesson-pulse-item">
                                <span className="evo-pulse-dot" aria-hidden="true" />
                                <span>{lesson}</span>
                              </li>
                            ))}
                          </ul>
                          <button type="button" className="evo-drawer-cta" onClick={() => setMode('pulse')}>
                            打开进化脉冲魔方 <ArrowUpRight size={15} />
                          </button>
                        </div>
                      ) : selection.kind === 'section' ? (
                        <div className="evo-drawer-stack">
                          {selection.section.rules.map((rule) => {
                            const expanded = expandedRuleId === rule.id;
                            const canExpand = rule.details.length > 0 || rule.summary.length > 160;
                            return (
                              <div key={rule.id} className="evo-drawer-rule">
                                {canExpand ? (
                                  <button
                                    type="button"
                                    className="evo-rule-toggle"
                                    aria-expanded={expanded}
                                    onClick={() => setExpandedRuleId(expanded ? '' : rule.id)}
                                  >
                                    <span className="evo-rule-title">{rule.title}</span>
                                    {expanded ? <ChevronDown size={15} /> : <ChevronRight size={15} />}
                                  </button>
                                ) : (
                                  <div className="evo-rule-title" style={{ fontWeight: 600 }}>{rule.title}</div>
                                )}
                                {rule.summary ? (
                                  <div className={!expanded && rule.summary.length > 160 ? 'evo-rule-body evo-rule-clamped' : 'evo-rule-body'}>
                                    <EvolutionMarkdown content={rule.summary} compact />
                                  </div>
                                ) : null}
                                {rule.lessons.length > 0 ? (
                                  <div className="evo-case-chips">
                                    {rule.lessons.map((lsn) => (
                                      <span key={lsn} className="evo-case-chip">{lsn}</span>
                                    ))}
                                  </div>
                                ) : null}
                                {expanded && rule.details.length > 0 ? (
                                  <ul className="evo-rule-details">
                                    {rule.details.map((d, i) => (
                                      <li key={i}><EvolutionMarkdown content={d} compact /></li>
                                    ))}
                                  </ul>
                                ) : null}
                              </div>
                            );
                          })}
                        </div>
                      ) : selection.kind === 'rule' ? (
                        <div className="evo-drawer-stack">
                          {selection.rule.summary ? (
                            <EvolutionMarkdown content={selection.rule.summary} compact />
                          ) : null}
                          {selection.rule.details.length > 0 ? (
                            <ul className="evo-rule-details">
                              {selection.rule.details.map((d, i) => (
                                <li key={i}><EvolutionMarkdown content={d} compact /></li>
                              ))}
                            </ul>
                          ) : null}
                          {selection.rule.lessons.length > 0 ? (
                            <>
                              <div className="evo-sub-head">起源实战案例</div>
                              <div className="evo-case-chips" style={{ marginTop: 0 }}>
                                {selection.rule.lessons.map((lsn) => (
                                  <span key={lsn} className="evo-case-chip">{lsn}</span>
                                ))}
                              </div>
                            </>
                          ) : null}
                        </div>
                      ) : (
                        <div className="evo-drawer-stack">
                          <div className="evo-drawer-kv">
                            <span>操作：{selection.decision.strategy_label || selection.decision.decision_type}</span>
                            <span>结果：{selection.decision.outcome_label}</span>
                          </div>
                          {selection.decision.trigger_basis ? (
                            <p className="evo-meta-text">{selection.decision.trigger_basis}</p>
                          ) : null}
                          {selection.decision.failure_reason ? (
                            <p className="evo-text-amber" style={{ fontSize: '0.84rem', margin: 0 }}>
                              归因：{selection.decision.failure_reason}
                            </p>
                          ) : null}
                          <button
                            type="button"
                            className="evo-drawer-cta"
                            onClick={() => handleJumpToDecision(selection.decision.id)}
                          >
                            进入完整思维脉冲回放 <ArrowUpRight size={15} />
                          </button>
                        </div>
                      )}
                    </div>
                  </motion.aside>
                ) : null}
              </AnimatePresence>
            </motion.section>
          ) : (
            <motion.main
              key={`mode-${mode}`}
              className="evo-spatial-main"
              initial={{ opacity: 0, y: 14 }}
              animate={{ opacity: 1, y: 0 }}
              exit={{ opacity: 0, y: -10 }}
              transition={{ duration: 0.28, ease: [0.22, 1, 0.36, 1] }}
            >
              {mode === 'pulse' ? (
                <EvolutionPulseView data={data} onJumpToDecision={handleJumpToDecision} />
              ) : null}

              {mode === 'replay' ? (
                <ThoughtReplayView decisions={data.decisions} initialDecisionId={replayTargetId} />
              ) : null}

              {mode === 'archive' ? (
                <div className="evo-archive-layout">
                  <SpotlightCard className="evo-replay-sidebar">
                    <div className="evo-bento-head">
                      <h2 className="evo-h2">归档交易日</h2>
                      <span className="evo-meta-text evo-num">{data.archives.length} 天</span>
                    </div>
                    <div className="evo-decision-list" style={{ margin: '0 -20px -20px' }}>
                      {data.archives.length === 0 ? (
                        <div style={{ padding: '16px 20px' }} className="evo-meta-text">暂无归档报告。</div>
                      ) : (
                        data.archives.map((day) => (
                          <button
                            key={day.date}
                            type="button"
                            className="evo-decision-row"
                            aria-selected={activeArchiveDay?.date === day.date}
                            onClick={() => {
                              setSelectedArchiveDate(day.date);
                              setSelectedArchiveSlot('');
                            }}
                          >
                            <div className="evo-row-top">
                              <span className="evo-row-name evo-num">{day.date}</span>
                              <span className="evo-meta-text evo-num">{day.entries.length} 份</span>
                            </div>
                          </button>
                        ))
                      )}
                    </div>
                  </SpotlightCard>

                  <SpotlightCard beam>
                    {!activeArchiveDay ? (
                      <p className="evo-meta-text">请选择左侧归档日期查看早报、尾盘报与收盘复盘。</p>
                    ) : (
                      <>
                        <div className="evo-bento-head evo-archive-head">
                          <h2 className="evo-h2">{activeArchiveDay.date} 交易简报卷轴</h2>
                          <div className="evo-segmented evo-archive-slots" role="tablist" aria-label="归档时段切换">
                            {ARCHIVE_SLOTS.map(({ slot, shortLabel, fullLabel }) => {
                              const matched = activeArchiveDay.entries.find((e) => e.slot === slot);
                              const isSelected = Boolean(matched && activeArchiveEntry?.slot === slot);
                              return (
                                <button
                                  key={slot}
                                  type="button"
                                  role="tab"
                                  className="evo-seg-tab"
                                  aria-selected={isSelected}
                                  disabled={!matched}
                                  title={matched ? fullLabel : `${fullLabel}：当日未归档`}
                                  onClick={() => {
                                    if (matched) setSelectedArchiveSlot(slot);
                                  }}
                                >
                                  <span className="evo-slot-full">{fullLabel}</span>
                                  <span className="evo-slot-short">{shortLabel}</span>
                                </button>
                              );
                            })}
                          </div>
                        </div>
                        <EvolutionMarkdown content={activeArchiveEntry?.content ?? ''} />
                      </>
                    )}
                  </SpotlightCard>
                </div>
              ) : null}
            </motion.main>
          )}
        </AnimatePresence>
      ) : null}

      {/* 底部 VisionOS 液态玻璃悬浮 Dock */}
      <nav className="evo-dock" role="tablist" aria-label="进化舱视图切换">
        {DOCK_ITEMS.map(({ key, label, icon: Icon }) => {
          const active = mode === key;
          return (
            <button
              key={key}
              type="button"
              role="tab"
              aria-selected={active}
              className="evo-dock-item"
              onClick={() => {
                setMode(key);
                if (key !== 'nebula') {
                  setSelection(null);
                  setSelectedNodeId(null);
                }
              }}
            >
              {active ? (
                <motion.span
                  layoutId="evo-dock-active"
                  className="evo-dock-pill"
                  transition={{ type: 'spring', stiffness: 390, damping: 30 }}
                />
              ) : null}
              <span className="evo-dock-content">
                <Icon size={16} />
                <span>{label}</span>
              </span>
            </button>
          );
        })}
      </nav>
    </div>
  );
}

// 保持章节中文映射导出，便于后续跨模块复用
export { mapSectionShortLabel };
