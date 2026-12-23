import { useMemo, useState } from 'react';
import { motion } from 'framer-motion';
import { ArrowUpRight, ShieldAlert, Sparkles, TrendingUp, Zap } from 'lucide-react';
import type { AgentEvolutionOverviewResponse } from '../../types/api';
import { AnimatedCounter, HoloRingGauge, SpotlightCard } from './MotionPrimitives';

type EvolutionPulseViewProps = {
  data: AgentEvolutionOverviewResponse;
  onJumpToDecision: (decisionId: string) => void;
};

const cardEnter = {
  initial: { opacity: 0, y: 18, scale: 0.985 },
  animate: { opacity: 1, y: 0, scale: 1 },
};

/**
 * 进化脉冲视图：采用不对称极光 Bento 魔方布局，呈现激光胜率轨迹、全息能量环、战法能量条与可点击复盘光带。
 */
export function EvolutionPulseView({ data, onJumpToDecision }: EvolutionPulseViewProps) {
  const [hoverIdx, setHoverIdx] = useState<number | null>(null);
  const { summary_stats: stats, memory, daily_curve: points } = data;

  const geometry = useMemo(() => {
    const width = 760;
    const height = 264;
    const padL = 44;
    const padR = 22;
    const padT = 22;
    const padB = 36;
    const plotW = width - padL - padR;
    const plotH = height - padT - padB;

    const toX = (idx: number): number => {
      if (points.length <= 1) return padL + plotW / 2;
      return padL + (idx / (points.length - 1)) * plotW;
    };
    const toY = (pct: number): number => {
      const clamped = Math.max(0, Math.min(100, pct));
      return padT + plotH - (clamped / 100) * plotH;
    };

    const cumLine = points
      .map((p, i) => `${i === 0 ? 'M' : 'L'}${toX(i).toFixed(1)},${toY(p.cumulative_win_rate_pct).toFixed(1)}`)
      .join(' ');
    const cumArea =
      points.length > 0
        ? `${cumLine} L${toX(points.length - 1).toFixed(1)},${(padT + plotH).toFixed(1)} L${toX(0).toFixed(1)},${(padT + plotH).toFixed(1)} Z`
        : '';
    const dayLine = points
      .map((p, i) => `${i === 0 ? 'M' : 'L'}${toX(i).toFixed(1)},${toY(p.win_rate_pct).toFixed(1)}`)
      .join(' ');

    return { width, height, padL, padR, padT, padB, plotW, plotH, toX, toY, cumLine, cumArea, dayLine };
  }, [points]);

  const activeIdx = hoverIdx !== null && hoverIdx < points.length ? hoverIdx : Math.max(0, points.length - 1);
  const activePoint = points[activeIdx] ?? null;
  const activeNeutral = activePoint
    ? activePoint.neutral_count ?? Math.max(0, activePoint.total_count - activePoint.met_count - activePoint.missed_count)
    : 0;

  // 在决策列表中查找卖出/误杀项对应的真实 decision id，支持一键跳转思维回放
  const findDecisionIdByCode = (date: string | undefined, code: string | undefined, type: 'SELL' | 'VETO'): string | null => {
    if (!code) return null;
    const hit = data.decisions.find(
      (d) => d.code === code && d.decision_type === type && (!date || d.date === date),
    ) ?? data.decisions.find((d) => d.code === code);
    return hit ? hit.id : null;
  };

  return (
    <div className="evo-pulse-grid">
      {/* 主魔方：胜率激光轨迹（带流光描边） */}
      <motion.div
        className="evo-bento-span-7"
        {...cardEnter}
        transition={{ duration: 0.45, ease: [0.22, 1, 0.36, 1] }}
      >
        <SpotlightCard beam className="evo-bento-full">
          <div className="evo-bento-head">
            <h2 className="evo-h2">
              <Zap size={17} className="evo-icon-cyan" />
              胜率激光演进轨迹
            </h2>
            <span className="evo-meta-text">青紫实线为累计 · 翡翠虚线为当日</span>
          </div>

          {!activePoint ? (
            <p className="evo-meta-text">暂无已完成结算的推荐样本，收盘对账后将自动绘制演进轨迹。</p>
          ) : (
            <div className="evo-chart-wrap" onMouseLeave={() => setHoverIdx(null)}>
              <div className="evo-laser-telemetry">
                <strong className="evo-num">{activePoint.date}</strong>
                <span>
                  累计 <b className="evo-text-cyan">{activePoint.cumulative_win_rate_pct.toFixed(1)}%</b>（共 {activePoint.cumulative_total} 笔）
                </span>
                <span>
                  当日 <b className="evo-text-green">{activePoint.win_rate_pct.toFixed(1)}%</b>
                  （达 {activePoint.met_count} / 平待 {activeNeutral} / 失 {activePoint.missed_count}，共 {activePoint.total_count} 笔）
                </span>
                {activePoint.avg_ret_pct !== null ? (
                  <span>
                    均收益{' '}
                    <b className={activePoint.avg_ret_pct >= 0 ? 'evo-text-green' : 'evo-text-red'}>
                      {activePoint.avg_ret_pct >= 0 ? '+' : ''}{activePoint.avg_ret_pct.toFixed(2)}%
                    </b>
                  </span>
                ) : null}
              </div>

              <svg
                viewBox={`0 0 ${geometry.width} ${geometry.height}`}
                className="evo-laser-svg"
                role="img"
                aria-label="胜率激光演进轨迹图"
              >
                <defs>
                  <linearGradient id="evoLaserStroke" x1="0%" y1="0%" x2="100%" y2="0%">
                    <stop offset="0%" stopColor="#818CF8" />
                    <stop offset="55%" stopColor="#22D3EE" />
                    <stop offset="100%" stopColor="#34D399" />
                  </linearGradient>
                  <linearGradient id="evoLaserFill" x1="0" y1="0" x2="0" y2="1">
                    <stop offset="0%" stopColor="#22D3EE" stopOpacity="0.32" />
                    <stop offset="65%" stopColor="#6366F1" stopOpacity="0.08" />
                    <stop offset="100%" stopColor="#04060E" stopOpacity="0" />
                  </linearGradient>
                  <filter id="evoLaserGlow" x="-20%" y="-20%" width="140%" height="140%">
                    <feGaussianBlur stdDeviation="3.2" result="blur" />
                    <feMerge>
                      <feMergeNode in="blur" />
                      <feMergeNode in="SourceGraphic" />
                    </feMerge>
                  </filter>
                </defs>

                {[0, 25, 50, 75, 100].map((tick) => {
                  const y = geometry.toY(tick);
                  return (
                    <g key={tick}>
                      <line
                        x1={geometry.padL}
                        x2={geometry.width - geometry.padR}
                        y1={y}
                        y2={y}
                        stroke="rgba(148,163,184,0.12)"
                        strokeDasharray={tick === 50 ? '4 5' : undefined}
                      />
                      <text x={geometry.padL - 8} y={y + 4} textAnchor="end" fill="#94A3B8" fontSize="11.5">
                        {tick}%
                      </text>
                    </g>
                  );
                })}

                {geometry.cumArea ? (
                  <motion.path
                    d={geometry.cumArea}
                    fill="url(#evoLaserFill)"
                    initial={{ opacity: 0 }}
                    animate={{ opacity: 1 }}
                    transition={{ duration: 0.7, delay: 0.15 }}
                  />
                ) : null}

                {geometry.dayLine ? (
                  <motion.path
                    d={geometry.dayLine}
                    fill="none"
                    stroke="#34D399"
                    strokeWidth="1.6"
                    strokeDasharray="4 4"
                    opacity="0.72"
                    initial={{ pathLength: 0 }}
                    animate={{ pathLength: 1 }}
                    transition={{ duration: 0.9, delay: 0.15, ease: [0.22, 1, 0.36, 1] }}
                  />
                ) : null}

                {geometry.cumLine ? (
                  <motion.path
                    d={geometry.cumLine}
                    fill="none"
                    stroke="url(#evoLaserStroke)"
                    strokeWidth="2.8"
                    strokeLinecap="round"
                    filter="url(#evoLaserGlow)"
                    initial={{ pathLength: 0 }}
                    animate={{ pathLength: 1 }}
                    transition={{ duration: 1.0, ease: [0.22, 1, 0.36, 1] }}
                  />
                ) : null}

                {points.map((pt, idx) => {
                  const cx = geometry.toX(idx);
                  const cyCum = geometry.toY(pt.cumulative_win_rate_pct);
                  const isActive = idx === activeIdx;
                  const showLabel = points.length <= 8 || idx === 0 || idx === points.length - 1 || idx % 2 === 0;
                  return (
                    <g
                      key={pt.date}
                      onMouseEnter={() => setHoverIdx(idx)}
                      onClick={() => setHoverIdx(idx)}
                      style={{ cursor: 'crosshair' }}
                    >
                      <rect x={cx - 22} y={geometry.padT} width="44" height={geometry.plotH} fill="transparent" />
                      {isActive ? (
                        <line
                          x1={cx}
                          x2={cx}
                          y1={geometry.padT}
                          y2={geometry.padT + geometry.plotH}
                          stroke="rgba(34,211,238,0.42)"
                        />
                      ) : null}
                      {isActive ? (
                        <circle cx={cx} cy={cyCum} r="11" fill="rgba(34,211,238,0.18)" />
                      ) : null}
                      <circle
                        cx={cx}
                        cy={cyCum}
                        r={isActive ? 5.2 : 3.2}
                        fill={isActive ? '#22D3EE' : '#090D1C'}
                        stroke="#E0F2FE"
                        strokeWidth={isActive ? 2 : 1.5}
                      />
                      {showLabel ? (
                        <text x={cx} y={geometry.height - 10} textAnchor="middle" fill={isActive ? '#E2E8F0' : '#94A3B8'} fontSize="11.5">
                          {pt.date.slice(5)}
                        </text>
                      ) : null}
                    </g>
                  );
                })}
              </svg>
            </div>
          )}
        </SpotlightCard>
      </motion.div>

      {/* 侧魔方：全息胜率环 + 滚动遥测数字 */}
      <motion.div
        className="evo-bento-span-5"
        {...cardEnter}
        transition={{ duration: 0.45, delay: 0.06, ease: [0.22, 1, 0.36, 1] }}
      >
        <SpotlightCard className="evo-bento-full evo-holo-panel">
          <div className="evo-bento-head">
            <h2 className="evo-h2">
              <Sparkles size={17} className="evo-icon-violet" />
              核心进化能级
            </h2>
            <span className="evo-meta-text evo-num">
              {data.updated_at.slice(5, 16).replace('T', ' ')}
            </span>
          </div>

          <div className="evo-holo-layout">
            <HoloRingGauge
              percent={stats.cumulative_win_rate_pct}
              label="累计达标"
              sublabel={`${stats.buy_filled}/${stats.buy_total} 笔`}
              size={148}
            />
            <div className="evo-holo-stats">
              <div className="evo-holo-stat-item">
                <span className="evo-meta-text">纪律神经元</span>
                <AnimatedCounter value={stats.knowledge_rule_count} suffix=" 条" className="evo-stat-big" />
                <span className="evo-meta-text evo-num">沉淀 {stats.knowledge_case_count} 个战例</span>
              </div>
              <div className="evo-holo-stat-item">
                <span className="evo-meta-text">卖出后验</span>
                <span className="evo-stat-big evo-num">
                  <span className="evo-text-green">{stats.sell_good_count}</span>
                  <span className="evo-meta-text"> / </span>
                  <span className="evo-text-red">{stats.sell_early_count}</span>
                </span>
                <span className="evo-meta-text">逃顶 / 卖飞</span>
              </div>
              <div className="evo-holo-stat-item">
                <span className="evo-meta-text">避雷 / 抓漏</span>
                <span className="evo-stat-big evo-num">
                  <span className="evo-text-cyan">{stats.veto_good_count}</span>
                  <span className="evo-meta-text"> · </span>
                  <span className="evo-text-amber">{stats.missed_winner_count}</span>
                </span>
                <span className="evo-meta-text">风控拦截与漏网</span>
              </div>
            </div>
          </div>
        </SpotlightCard>
      </motion.div>

      {/* 中左魔方：高胜率能量战法条 */}
      <motion.div
        className="evo-bento-span-6"
        {...cardEnter}
        transition={{ duration: 0.45, delay: 0.12, ease: [0.22, 1, 0.36, 1] }}
      >
        <SpotlightCard className="evo-bento-full">
          <div className="evo-bento-head">
            <h2 className="evo-h2">
              <TrendingUp size={17} className="evo-icon-emerald" />
              高胜率能量战法
            </h2>
            <span className="evo-meta-text">已验证正期望打法</span>
          </div>
          {memory.top_winning_strategies.length === 0 ? (
            <p className="evo-meta-text">样本积累中。</p>
          ) : (
            <div className="evo-energy-list">
              {memory.top_winning_strategies.map((row) => (
                <div key={row.strategy} className="evo-energy-card">
                  <div className="evo-energy-top">
                    <span className="evo-energy-name">{row.strategy}</span>
                    <span className="evo-energy-metrics evo-num">
                      <b className="evo-text-green">{row.met_rate_pct.toFixed(1)}%</b>
                      <b className={row.avg_ret_pct >= 0 ? 'evo-text-green' : 'evo-text-red'}>
                        {row.avg_ret_pct >= 0 ? '+' : ''}{row.avg_ret_pct.toFixed(2)}%
                      </b>
                      <span className="evo-meta-text">{row.n} 笔</span>
                    </span>
                  </div>
                  <div className="evo-energy-track">
                    <motion.div
                      className="evo-energy-fill evo-fill-emerald"
                      initial={{ scaleX: 0 }}
                      animate={{ scaleX: Math.max(0.06, Math.min(1, row.met_rate_pct / 100)) }}
                      transition={{ duration: 0.85, ease: [0.22, 1, 0.36, 1] }}
                    />
                  </div>
                </div>
              ))}
            </div>
          )}

          <div className="evo-pulse-lessons">
            <div className="evo-sub-head">近 {memory.window_days} 日提炼教训</div>
            <ul className="evo-lesson-pulse-list">
              {memory.concise_lessons.map((lesson, idx) => (
                <li key={idx} className="evo-lesson-pulse-item">
                  <span className="evo-pulse-dot" aria-hidden="true" />
                  <span>{lesson}</span>
                </li>
              ))}
            </ul>
          </div>
        </SpotlightCard>
      </motion.div>

      {/* 中右魔方：警惕战法与翻车雷达 */}
      <motion.div
        className="evo-bento-span-6"
        {...cardEnter}
        transition={{ duration: 0.45, delay: 0.16, ease: [0.22, 1, 0.36, 1] }}
      >
        <SpotlightCard className="evo-bento-full">
          <div className="evo-bento-head">
            <h2 className="evo-h2">
              <ShieldAlert size={17} className="evo-icon-rose" />
              警惕战法与翻车雷达
            </h2>
            <span className="evo-meta-text">实盘自动注入提醒</span>
          </div>

          <div className="evo-energy-list">
            {memory.weak_strategies_caution.map((row) => {
              const isPositiveRet = row.avg_ret_pct >= 0;
              return (
                <div key={`weak-${row.strategy}`} className="evo-energy-card">
                  <div className="evo-energy-top">
                    <span className="evo-energy-name">{row.strategy}</span>
                    <span className="evo-energy-metrics evo-num">
                      <b className="evo-text-red">{row.met_rate_pct.toFixed(1)}%</b>
                      <b className={isPositiveRet ? 'evo-text-amber' : 'evo-text-red'}>
                        {row.avg_ret_pct >= 0 ? '+' : ''}{row.avg_ret_pct.toFixed(2)}%
                      </b>
                      <span className="evo-meta-text">{row.n} 笔</span>
                    </span>
                  </div>
                  <div className="evo-energy-track">
                    <motion.div
                      className={isPositiveRet ? 'evo-energy-fill evo-fill-amber' : 'evo-energy-fill evo-fill-rose'}
                      initial={{ scaleX: 0 }}
                      animate={{ scaleX: Math.max(0.06, Math.min(1, row.met_rate_pct / 100)) }}
                      transition={{ duration: 0.85, ease: [0.22, 1, 0.36, 1] }}
                    />
                  </div>
                </div>
              );
            })}
          </div>

          {memory.top_failure_reasons.length > 0 ? (
            <div className="evo-pulse-lessons">
              <div className="evo-sub-head">高频翻车根因 Top {memory.top_failure_reasons.length}</div>
              <ul className="evo-reason-list">
                {memory.top_failure_reasons.map((fr) => (
                  <li key={`fr-${fr.reason}`} className="evo-reason-item">
                    <span>{fr.reason}</span>
                    <span className="evo-text-amber evo-num evo-nowrap">{fr.count} 次</span>
                  </li>
                ))}
              </ul>
            </div>
          ) : null}
        </SpotlightCard>
      </motion.div>

      {/* 底部光带：可点击直达思维回放的卖飞与误杀复盘卡片 */}
      <motion.div
        className="evo-bento-span-12"
        {...cardEnter}
        transition={{ duration: 0.45, delay: 0.22, ease: [0.22, 1, 0.36, 1] }}
      >
        <div className="evo-bento-head" style={{ padding: '0 4px' }}>
          <h2 className="evo-h2">卖飞与风控复盘光带</h2>
          <span className="evo-meta-text">点击任意战例直达 AI 思维脉冲回放</span>
        </div>
        <div className="evo-replay-ribbon">
          {memory.recent_sold_early.map((item) => {
            const targetId = findDecisionIdByCode(item.date, item.code, 'SELL');
            return (
              <SpotlightCard
                key={`ribbon-se-${item.date}-${item.code}`}
                className="evo-ribbon-card evo-ribbon-rose"
                onClick={targetId ? () => onJumpToDecision(targetId) : undefined}
              >
                <div className="evo-ribbon-top">
                  <span className="evo-type-pill evo-type-sell">疑似卖飞</span>
                  <span className="evo-meta-text evo-num">{item.date}</span>
                </div>
                <div className="evo-ribbon-main">
                  <strong>{item.name}（{item.code}）</strong>
                  <span className="evo-text-red evo-num">
                    {item.max_up_5d_pct !== null && item.max_up_5d_pct !== undefined
                      ? `卖后最高 +${item.max_up_5d_pct.toFixed(2)}%`
                      : '—'}
                  </span>
                </div>
                <div className="evo-ribbon-foot">
                  <span className="evo-meta-text evo-num">卖出参考价：{item.sell_price ?? '—'} 元</span>
                  {targetId ? (
                    <span className="evo-ribbon-link">
                      回放思维 <ArrowUpRight size={14} />
                    </span>
                  ) : null}
                </div>
              </SpotlightCard>
            );
          })}
          {memory.recent_false_vetos.map((item, idx) => {
            const targetId = findDecisionIdByCode(item.date, item.code, 'VETO');
            return (
              <SpotlightCard
                key={`ribbon-fv-${item.date ?? idx}-${item.code ?? idx}`}
                className="evo-ribbon-card evo-ribbon-amber"
                onClick={targetId ? () => onJumpToDecision(targetId) : undefined}
              >
                <div className="evo-ribbon-top">
                  <span className="evo-type-pill evo-type-veto">疑似误杀</span>
                  <span className="evo-meta-text evo-num">{item.date ?? '—'}</span>
                </div>
                <div className="evo-ribbon-main">
                  <strong>{item.name ?? '—'}（{item.code ?? '—'}）</strong>
                  <span className="evo-text-amber evo-num">
                    {item.max_up_5d_pct !== null && item.max_up_5d_pct !== undefined
                      ? `后 5 日 +${item.max_up_5d_pct.toFixed(2)}%`
                      : '—'}
                  </span>
                </div>
                <div className="evo-ribbon-foot">
                  <span className="evo-meta-text">{item.reason ?? '—'}</span>
                  {targetId ? (
                    <span className="evo-ribbon-link">
                      回放思维 <ArrowUpRight size={14} />
                    </span>
                  ) : null}
                </div>
              </SpotlightCard>
            );
          })}
          {memory.recent_sold_early.length === 0 && memory.recent_false_vetos.length === 0 ? (
            <SpotlightCard className="evo-ribbon-card">
              <p className="evo-meta-text" style={{ margin: 0 }}>近 30 日暂无卖飞或误杀记录，规则纪律保持良好。</p>
            </SpotlightCard>
          ) : null}
        </div>
      </motion.div>
    </div>
  );
}
