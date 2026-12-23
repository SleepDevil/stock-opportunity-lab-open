import { useMemo, useState } from 'react';
import type { EvolutionDailyPoint, EvolutionKnowledgeSection } from '../../types/api';

type TrajectoryProps = {
  points: EvolutionDailyPoint[];
};

/**
 * 每日胜率与累计胜率双轨演进 SVG 折线图，支持悬浮查看当日样本与平均收益。
 */
export function EvolutionTrajectoryChart({ points }: TrajectoryProps) {
  const [hoverIdx, setHoverIdx] = useState<number | null>(null);

  const geometry = useMemo(() => {
    const width = 720;
    const height = 240;
    const padL = 44;
    const padR = 20;
    const padT = 20;
    const padB = 34;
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

    const cumLine = points.map((p, i) => `${i === 0 ? 'M' : 'L'}${toX(i).toFixed(1)},${toY(p.cumulative_win_rate_pct).toFixed(1)}`).join(' ');
    const cumArea = points.length > 0
      ? `${cumLine} L${toX(points.length - 1).toFixed(1)},${(padT + plotH).toFixed(1)} L${toX(0).toFixed(1)},${(padT + plotH).toFixed(1)} Z`
      : '';
    const dayLine = points.map((p, i) => `${i === 0 ? 'M' : 'L'}${toX(i).toFixed(1)},${toY(p.win_rate_pct).toFixed(1)}`).join(' ');

    return { width, height, padL, padR, padT, padB, plotW, plotH, toX, toY, cumLine, cumArea, dayLine };
  }, [points]);

  if (points.length === 0) {
    return <p className="evo-meta-text">暂无已完成结算的推荐样本，收盘对账后将自动绘制演进曲线。</p>;
  }

  const activeIdx = hoverIdx !== null && hoverIdx < points.length ? hoverIdx : points.length - 1;
  const activePoint = points[activeIdx];
  const neutralCount = activePoint.neutral_count ?? Math.max(0, activePoint.total_count - activePoint.met_count - activePoint.missed_count);

  return (
    <div className="evo-chart-wrap" onMouseLeave={() => setHoverIdx(null)}>
      <div className="evo-chart-summary-bar">
        <strong>{activePoint.date}</strong>
        <span>累计达标率 <b className="evo-text-accent">{activePoint.cumulative_win_rate_pct.toFixed(1)}%</b>（共 {activePoint.cumulative_total} 笔）</span>
        <span>
          当日达标率 <b className="evo-text-green">{activePoint.win_rate_pct.toFixed(1)}%</b>
          （达 {activePoint.met_count} / 平待 {neutralCount} / 失 {activePoint.missed_count}，共 {activePoint.total_count} 笔）
        </span>
        {activePoint.avg_ret_pct !== null ? (
          <span>
            当日均收益{' '}
            <b className={activePoint.avg_ret_pct >= 0 ? 'evo-text-green' : 'evo-text-red'}>
              {activePoint.avg_ret_pct >= 0 ? '+' : ''}{activePoint.avg_ret_pct.toFixed(2)}%
            </b>
          </span>
        ) : null}
        <span className="evo-chart-hint">悬停或点击节点切换交易日</span>
      </div>

      <svg
        viewBox={`0 0 ${geometry.width} ${geometry.height}`}
        className="evo-chart-svg"
        role="img"
        aria-label="每日胜率与累计胜率演进图"
      >
        <defs>
          <linearGradient id="evoCumFill" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor="#38BDF8" stopOpacity="0.28" />
            <stop offset="100%" stopColor="#38BDF8" stopOpacity="0.01" />
          </linearGradient>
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
                stroke="rgba(148,163,184,0.14)"
                strokeDasharray={tick === 50 ? '4 4' : undefined}
              />
              <text
                x={geometry.padL - 8}
                y={y + 4}
                textAnchor="end"
                fill="#94A3B8"
                fontSize="12"
              >
                {tick}%
              </text>
            </g>
          );
        })}

        {geometry.cumArea ? <path d={geometry.cumArea} fill="url(#evoCumFill)" /> : null}
        {geometry.cumLine ? (
          <path d={geometry.cumLine} fill="none" stroke="#38BDF8" strokeWidth="2.4" strokeLinecap="round" />
        ) : null}
        {geometry.dayLine ? (
          <path
            d={geometry.dayLine}
            fill="none"
            stroke="#34D399"
            strokeWidth="1.6"
            strokeDasharray="4 4"
            opacity="0.85"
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
              <rect
                x={cx - 18}
                y={geometry.padT}
                width="36"
                height={geometry.plotH}
                fill="transparent"
              />
              {isActive ? (
                <line
                  x1={cx}
                  x2={cx}
                  y1={geometry.padT}
                  y2={geometry.padT + geometry.plotH}
                  stroke="rgba(56,189,248,0.45)"
                />
              ) : null}
              <circle
                cx={cx}
                cy={cyCum}
                r={isActive ? 5 : 3.2}
                fill={isActive ? '#38BDF8' : '#0C121E'}
                stroke="#38BDF8"
                strokeWidth="2"
              />
              {showLabel ? (
                <text
                  x={cx}
                  y={geometry.height - 10}
                  textAnchor="middle"
                  fill="#94A3B8"
                  fontSize="12"
                >
                  {pt.date.slice(5)}
                </text>
              ) : null}
            </g>
          );
        })}
      </svg>
    </div>
  );
}

type ConstellationProps = {
  sections: EvolutionKnowledgeSection[];
  selectedSectionId: string | 'ALL';
  onSelectSection: (sectionId: string | 'ALL') => void;
};

const SECTION_CN_LABELS: Array<[string, string]> = [
  ['Core Guardrail', '核心护栏与客观原则'],
  ['Tail-End Overnight', '尾盘筛选与硬红线'],
  ['Hidden Resonance', '隐形共振与龙头辨识'],
  ['Pre-Decision', '盘前环境与持仓检查'],
  ['Four-Tier Position', '四层仓位与风控锁'],
  ['Mandatory Independent', '独立风控官审核'],
];

/**
 * 将 SKILL.md 原始英文章节标题映射为统一的中文短标题，供星图节点与规则列表共同复用。
 */
export function mapSectionShortLabel(rawTitle: string): string {
  const matched = SECTION_CN_LABELS.find(([en]) => rawTitle.toLowerCase().includes(en.toLowerCase()));
  if (matched) return matched[1];
  return rawTitle.replace(/^\d+\.\s*/, '');
}

/**
 * 交互式 Agent 知识星图：桌面端以放射 SVG 节点呈现，移动端降级为清晰可点的中文章节胶囊网格。
 */
export function KnowledgeConstellationMap({
  sections,
  selectedSectionId,
  onSelectSection,
}: ConstellationProps) {
  const layout = useMemo(() => {
    const cx = 420;
    const cy = 140;
    const rx = 300;
    const ry = 88;
    const nodes = sections.map((sec, idx) => {
      const angle = (idx / Math.max(1, sections.length)) * Math.PI * 2 - Math.PI / 2;
      const x = cx + Math.cos(angle) * rx;
      const y = cy + Math.sin(angle) * ry;
      const shortTitle = mapSectionShortLabel(sec.title);
      return { sec, x, y, shortTitle };
    });
    return { cx, cy, nodes };
  }, [sections]);

  return (
    <div className="evo-constellation-wrap">
      <svg
        viewBox="0 0 840 280"
        className="evo-constellation-svg"
        role="img"
        aria-label="Agent 知识章节星图"
      >
        {layout.nodes.map(({ sec, x, y }) => {
          const active = selectedSectionId === 'ALL' || selectedSectionId === sec.id;
          return (
            <line
              key={`edge-${sec.id}`}
              x1={layout.cx}
              y1={layout.cy}
              x2={x}
              y2={y}
              stroke={active ? 'rgba(56,189,248,0.42)' : 'rgba(148,163,184,0.14)'}
              strokeWidth={selectedSectionId === sec.id ? 2 : 1.2}
            />
          );
        })}

        <g
          className="evo-constellation-node"
          onClick={() => onSelectSection('ALL')}
        >
          <circle cx={layout.cx} cy={layout.cy} r="38" fill="rgba(56,189,248,0.12)" stroke="#38BDF8" strokeWidth="1.5" />
          <text x={layout.cx} y={layout.cy - 2} textAnchor="middle" fill="#F1F5F9" fontSize="13" fontWeight="700">
            核心纪律
          </text>
          <text x={layout.cx} y={layout.cy + 16} textAnchor="middle" fill="#94A3B8" fontSize="11">
            查看全部
          </text>
        </g>

        {layout.nodes.map(({ sec, x, y, shortTitle }) => {
          const isSelected = selectedSectionId === sec.id;
          const radius = Math.min(24, 14 + sec.rules.length * 0.65);
          return (
            <g
              key={sec.id}
              className="evo-constellation-node"
              opacity={selectedSectionId === 'ALL' || isSelected ? 1 : 0.45}
              onClick={() => onSelectSection(isSelected ? 'ALL' : sec.id)}
            >
              <circle
                cx={x}
                cy={y}
                r={radius}
                fill={isSelected ? 'rgba(52,211,153,0.22)' : '#111929'}
                stroke={isSelected ? '#34D399' : '#38BDF8'}
                strokeWidth={isSelected ? 2 : 1.2}
              />
              <text
                x={x}
                y={y + 4}
                textAnchor="middle"
                fill="#F1F5F9"
                fontSize="12"
                fontWeight="600"
              >
                {sec.rules.length}
              </text>
              <text
                x={x}
                y={y > layout.cy ? y + radius + 18 : y - radius - 10}
                textAnchor="middle"
                fill={isSelected ? '#34D399' : '#CBD5E1'}
                fontSize="12"
              >
                {shortTitle}
              </text>
            </g>
          );
        })}
      </svg>

      <div className="evo-constellation-mobile-grid" role="group" aria-label="知识章节筛选">
        <button
          type="button"
          className="evo-section-pill"
          aria-pressed={selectedSectionId === 'ALL'}
          onClick={() => onSelectSection('ALL')}
        >
          <span>全部章节</span>
          <span className="evo-pill-count evo-num">
            {sections.reduce((acc, s) => acc + s.rules.length, 0)}
          </span>
        </button>
        {layout.nodes.map(({ sec, shortTitle }) => {
          const isSelected = selectedSectionId === sec.id;
          return (
            <button
              key={`mob-${sec.id}`}
              type="button"
              className="evo-section-pill"
              aria-pressed={isSelected}
              onClick={() => onSelectSection(isSelected ? 'ALL' : sec.id)}
            >
              <span>{shortTitle}</span>
              <span className="evo-pill-count evo-num">{sec.rules.length}</span>
            </button>
          );
        })}
      </div>
    </div>
  );
}
