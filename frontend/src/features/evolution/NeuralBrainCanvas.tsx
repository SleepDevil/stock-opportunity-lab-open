import { useEffect, useImperativeHandle, useMemo, useRef, useState } from 'react';
import type { Ref } from 'react';
import type { EvolutionDecisionItem, EvolutionKnowledgeRule, EvolutionKnowledgeSection } from '../../types/api';
import { mapSectionShortLabel } from './EvolutionCharts';

export type NeuralLayerFilter = 'ALL' | 'KNOWLEDGE' | 'DECISIONS';

export type NeuralSelection =
  | { kind: 'core' }
  | { kind: 'section'; section: EvolutionKnowledgeSection; shortTitle: string }
  | { kind: 'rule'; rule: EvolutionKnowledgeRule; sectionTitle: string }
  | { kind: 'decision'; decision: EvolutionDecisionItem };

export type NeuralBrainHandle = {
  zoomIn: () => void;
  zoomOut: () => void;
  resetView: () => void;
};

type BrainNode = {
  id: string;
  kind: NeuralSelection['kind'];
  label: string;
  sublabel: string;
  x: number;
  y: number;
  z: number;
  radius: number;
  color: string;
  glow: string;
  hasGoldRing: boolean;
  orbitSpeed: number;
  parentId: string | null;
  sectionId: string | null;
  searchKey: string;
  payload: NeuralSelection;
};

type BrainEdge = {
  fromIdx: number;
  toIdx: number;
  color: string;
  strength: number;
};

type PulseParticle = {
  edgeIdx: number;
  t: number;
  speed: number;
  size: number;
  reverse: boolean;
};

type BgStar = {
  x: number;
  y: number;
  size: number;
  alpha: number;
  twinklePhase: number;
  twinkleSpeed: number;
};

type ProjectedNode = {
  idx: number;
  node: BrainNode;
  sx: number;
  sy: number;
  rx: number;
  ry: number;
  rz: number;
  scale: number;
  depthAlpha: number;
};

type NeuralBrainCanvasProps = {
  sections: EvolutionKnowledgeSection[];
  decisions: EvolutionDecisionItem[];
  winRatePct: number;
  layerFilter: NeuralLayerFilter;
  searchQuery: string;
  selectedId: string | null;
  onSelect: (selection: NeuralSelection | null, nodeId: string | null) => void;
  handleRef?: Ref<NeuralBrainHandle>;
};

const SECTION_PALETTE: string[] = [
  '#22D3EE', // 荧光青
  '#A78BFA', // 星云紫
  '#60A5FA', // 电光蓝
  '#818CF8', // 靛青
  '#38BDF8', // 天青
  '#C084FC', // 幻紫
];

/**
 * 确定性伪随机生成器，保证刷新页面时 3D 星云与背景星辰排布稳定美观。
 */
function seededRandom(seed: number): () => number {
  let state = seed >>> 0;
  return () => {
    state = (state * 1664525 + 1013904223) >>> 0;
    return state / 4294967296;
  };
}

/**
 * 挑选最具代表性的外环实战记忆脉冲星（按股票代码去重，优先保留卖出卖飞与近期高价值样本）。
 */
function pickFeaturedDecisions(decisions: EvolutionDecisionItem[], maxCount = 18): EvolutionDecisionItem[] {
  const sells = decisions.filter((d) => d.decision_type === 'SELL' || d.decision_type === 'VETO');
  const buys = decisions.filter((d) => d.decision_type === 'BUY');
  const picked: EvolutionDecisionItem[] = [];
  const seenCodes = new Set<string>();
  for (const item of [...sells, ...buys]) {
    if (picked.length >= maxCount) break;
    if (seenCodes.has(item.code)) continue;
    seenCodes.add(item.code);
    picked.push(item);
  }
  return picked;
}

/**
 * 在三维球面坐标上绕 Y 轴和 X 轴旋转点并执行透视投影。
 */
function project3D(
  x: number,
  y: number,
  z: number,
  yaw: number,
  pitch: number,
  cx: number,
  cy: number,
  fov: number,
  zoom: number,
): { sx: number; sy: number; rx: number; ry: number; rz: number; scale: number; depthAlpha: number } {
  const cosY = Math.cos(yaw);
  const sinY = Math.sin(yaw);
  const x1 = x * cosY - z * sinY;
  const z1 = x * sinY + z * cosY;

  const cosX = Math.cos(pitch);
  const sinX = Math.sin(pitch);
  const y2 = y * cosX - z1 * sinX;
  const z2 = y * sinX + z1 * cosX;

  const cameraZ = 680 / zoom;
  const denom = Math.max(120, cameraZ + z2);
  const scale = fov / denom;
  const sx = cx + x1 * scale;
  const sy = cy + y2 * scale;
  const depthAlpha = Math.max(0.22, Math.min(1, 0.72 - z2 / 560));

  return { sx, sy, rx: x1, ry: y2, rz: z2, scale, depthAlpha };
}

/**
 * 全屏 60fps 真 3D 球面交互神经大脑画布，支持惯性拖拽旋转、滚轮缩放、悬停磁吸高亮与突触脉冲流。
 */
export function NeuralBrainCanvas({
  sections,
  decisions,
  winRatePct,
  layerFilter,
  searchQuery,
  selectedId,
  onSelect,
  handleRef,
}: NeuralBrainCanvasProps) {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const wrapRef = useRef<HTMLDivElement | null>(null);
  const [hoveredTip, setHoveredTip] = useState<{ x: number; y: number; title: string; sub: string; color: string } | null>(null);

  const graphData = useMemo(() => {
    const rng = seededRandom(20261222);
    const nodes: BrainNode[] = [];
    const edges: BrainEdge[] = [];
    const idxById = new Map<string, number>();

    const addNode = (node: BrainNode): number => {
      const idx = nodes.length;
      nodes.push(node);
      idxById.set(node.id, idx);
      return idx;
    };

    // 0: 中心 AI 进化核心
    const coreIdx = addNode({
      id: 'core',
      kind: 'core',
      label: `${winRatePct.toFixed(1)}%`,
      sublabel: 'AI 进化核心 · 点击查看总览',
      x: 0,
      y: 0,
      z: 0,
      radius: 34,
      color: '#22D3EE',
      glow: 'rgba(34, 211, 238, 0.65)',
      hasGoldRing: false,
      orbitSpeed: 0,
      parentId: null,
      sectionId: null,
      searchKey: 'core 核心 进化',
      payload: { kind: 'core' },
    });

    // 内环星团：6 大纪律章节（Fibonacci 球面均匀排布）
    const totalSections = Math.max(1, sections.length);
    sections.forEach((sec, sIdx) => {
      const phi = Math.acos(1 - (2 * (sIdx + 0.5)) / totalSections);
      const theta = Math.PI * (1 + Math.sqrt(5)) * sIdx;
      const dist = 165;
      const sx = dist * Math.sin(phi) * Math.cos(theta);
      const sy = dist * Math.cos(phi) * 0.85;
      const sz = dist * Math.sin(phi) * Math.sin(theta);
      const shortTitle = mapSectionShortLabel(sec.title);
      const color = SECTION_PALETTE[sIdx % SECTION_PALETTE.length];

      const secIdx = addNode({
        id: sec.id,
        kind: 'section',
        label: shortTitle,
        sublabel: `纪律星团 · ${sec.rules.length} 条规则`,
        x: sx,
        y: sy,
        z: sz,
        radius: Math.min(20, 12 + sec.rules.length * 0.55),
        color,
        glow: color,
        hasGoldRing: false,
        orbitSpeed: 0,
        parentId: 'core',
        sectionId: sec.id,
        searchKey: `${shortTitle} ${sec.title}`.toLowerCase(),
        payload: { kind: 'section', section: sec, shortTitle },
      });

      edges.push({ fromIdx: secIdx, toIdx: coreIdx, color, strength: 1 });

      // 中环神经元：归属该章节的全部真实规则
      sec.rules.forEach((rule, rIdx) => {
        const angle = (rIdx / Math.max(1, sec.rules.length)) * Math.PI * 2 + rng() * 0.35;
        const elev = (rng() - 0.5) * 1.45;
        const spread = 66 + (rIdx % 3) * 20;
        const rx = sx * 1.24 + Math.cos(angle) * Math.cos(elev) * spread;
        const ry = sy * 1.2 + Math.sin(elev) * spread * 0.88;
        const rz = sz * 1.24 + Math.sin(angle) * Math.cos(elev) * spread;
        const hasCases = rule.lessons.length > 0;

        const rNodeIdx = addNode({
          id: rule.id,
          kind: 'rule',
          label: rule.title.length > 26 ? `${rule.title.slice(0, 26)}…` : rule.title,
          sublabel: hasCases ? `${shortTitle} · 含 ${rule.lessons.length} 个战例` : shortTitle,
          x: rx,
          y: ry,
          z: rz,
          radius: hasCases ? 7.2 : 4.8,
          color: hasCases ? '#FBBF24' : color,
          glow: hasCases ? 'rgba(251, 191, 36, 0.7)' : color,
          hasGoldRing: hasCases,
          orbitSpeed: 0,
          parentId: sec.id,
          sectionId: sec.id,
          searchKey: `${rule.title} ${rule.summary} ${rule.lessons.join(' ')} ${shortTitle}`.toLowerCase(),
          payload: { kind: 'rule', rule, sectionTitle: shortTitle },
        });

        edges.push({
          fromIdx: rNodeIdx,
          toIdx: secIdx,
          color: hasCases ? '#FBBF24' : color,
          strength: hasCases ? 0.75 : 0.42,
        });
      });
    });

    // 外环实战记忆脉冲星
    const featured = pickFeaturedDecisions(decisions, 18);
    featured.forEach((dec, dIdx) => {
      const phi = Math.acos(1 - (2 * (dIdx + 0.5)) / Math.max(1, featured.length));
      const theta = dIdx * 2.39996 + 0.7;
      const dist = 292 + (dIdx % 2) * 26;
      const dx = dist * Math.sin(phi) * Math.cos(theta);
      const dy = dist * Math.cos(phi) * 0.72;
      const dz = dist * Math.sin(phi) * Math.sin(theta);

      const upper = dec.outcome_status.toUpperCase();
      const isSellEarly = dec.decision_type === 'SELL' && upper.includes('EARLY');
      const isWin = upper.includes('MET') || upper === 'T0_ON_TRACK' || upper.includes('GOOD');
      const isLoss = isSellEarly || upper.includes('MISSED') || upper.includes('STOP') || upper.includes('FALSE');
      const color = isLoss ? '#FB7185' : isWin ? '#34D399' : '#67E8F9';
      const statusText = isSellEarly
        ? '卖飞复盘'
        : dec.decision_type === 'SELL'
          ? '卖出复盘'
          : isWin
            ? '达标战例'
            : isLoss
              ? '预警复盘'
              : '待验证脉冲';

      const dNodeIdx = addNode({
        id: `dec:${dec.id}`,
        kind: 'decision',
        label: dec.name,
        sublabel: `${dec.date.slice(5)} · ${statusText}${dec.actual_ret_pct !== null ? ` (${dec.actual_ret_pct >= 0 ? '+' : ''}${dec.actual_ret_pct.toFixed(1)}%)` : ''}`,
        x: dx,
        y: dy,
        z: dz,
        radius: isSellEarly ? 10.5 : isWin ? 8.2 : 6.4,
        color,
        glow: color,
        hasGoldRing: isSellEarly,
        orbitSpeed: 0.00022 + (dIdx % 4) * 0.00004,
        parentId: 'core',
        sectionId: null,
        searchKey: `${dec.name} ${dec.code} ${dec.date} ${dec.strategy_label} ${statusText}`.toLowerCase(),
        payload: { kind: 'decision', decision: dec },
      });

      edges.push({ fromIdx: dNodeIdx, toIdx: coreIdx, color, strength: isSellEarly ? 0.85 : 0.38 });
    });

    // 活体突触脉冲粒子
    const pulses: PulseParticle[] = [];
    for (let i = 0; i < Math.min(54, Math.max(24, edges.length)); i += 1) {
      pulses.push({
        edgeIdx: i % Math.max(1, edges.length),
        t: rng(),
        speed: 0.0032 + rng() * 0.0055,
        size: 1.5 + rng() * 1.9,
        reverse: rng() > 0.78,
      });
    }

    // 深空背景微星尘
    const stars: BgStar[] = [];
    for (let i = 0; i < 120; i += 1) {
      stars.push({
        x: rng(),
        y: rng(),
        size: 0.6 + rng() * 1.5,
        alpha: 0.16 + rng() * 0.52,
        twinklePhase: rng() * Math.PI * 2,
        twinkleSpeed: 0.008 + rng() * 0.02,
      });
    }

    return { nodes, edges, pulses, stars };
  }, [sections, decisions, winRatePct]);

  // 相机状态 ref（保持在动画循环中零重渲染开销）
  const camRef = useRef({
    yaw: 0.35,
    pitch: 0.18,
    velYaw: 0,
    velPitch: 0,
    zoom: 1.0,
    targetZoom: 1.0,
    targetYaw: null as number | null,
    targetPitch: null as number | null,
    isDragging: false,
    dragMoved: false,
    lastX: 0,
    lastY: 0,
    mouseX: -9999,
    mouseY: -9999,
    hoveredIdx: -1,
    projected: [] as ProjectedNode[],
  });

  // 暴露缩放与视角重置控制给父组件悬浮工具栏
  useImperativeHandle(handleRef, () => ({
    zoomIn: () => {
      camRef.current.targetZoom = Math.min(1.85, camRef.current.targetZoom + 0.2);
    },
    zoomOut: () => {
      camRef.current.targetZoom = Math.max(0.58, camRef.current.targetZoom - 0.2);
    },
    resetView: () => {
      camRef.current.targetZoom = 1.0;
      camRef.current.targetYaw = 0.35;
      camRef.current.targetPitch = 0.18;
      camRef.current.velYaw = 0;
      camRef.current.velPitch = 0;
    },
  }), []);

  useEffect(() => {
    const canvas = canvasRef.current;
    const wrap = wrapRef.current;
    if (!canvas || !wrap) return;
    const ctx = canvas.getContext('2d');
    if (!ctx) return;

    const prefersReduced =
      typeof window !== 'undefined' &&
      window.matchMedia &&
      window.matchMedia('(prefers-reduced-motion: reduce)').matches;

    let rafId = 0;
    let width = 1;
    let height = 1;
    let dpr = 1;
    let time = 0;
    let lastTipKey = '';

    const resize = (): void => {
      const rect = wrap.getBoundingClientRect();
      width = Math.max(1, rect.width);
      height = Math.max(1, rect.height);
      dpr = Math.min(2, window.devicePixelRatio || 1);
      canvas.width = Math.round(width * dpr);
      canvas.height = Math.round(height * dpr);
      canvas.style.width = `${width}px`;
      canvas.style.height = `${height}px`;
    };
    resize();
    const ro = new ResizeObserver(resize);
    ro.observe(wrap);

    const kw = searchQuery.trim().toLowerCase();

    const matchesFilter = (node: BrainNode): boolean => {
      if (node.kind === 'core') return true;
      if (layerFilter === 'KNOWLEDGE' && node.kind === 'decision') return false;
      if (layerFilter === 'DECISIONS' && node.kind === 'rule') return false;
      return true;
    };

    const matchesSearch = (node: BrainNode): boolean => {
      if (!kw) return true;
      if (node.kind === 'core') return true;
      return node.searchKey.includes(kw);
    };

    const drawFrame = (): void => {
      time += 1;
      const cam = camRef.current;

      // 相机阻尼与聚焦飞跃插值
      if (cam.targetYaw !== null && cam.targetPitch !== null && !cam.isDragging) {
        const dy = cam.targetYaw - cam.yaw;
        const dp = cam.targetPitch - cam.pitch;
        cam.yaw += dy * 0.08;
        cam.pitch += dp * 0.08;
        if (Math.abs(dy) < 0.004 && Math.abs(dp) < 0.004) {
          cam.targetYaw = null;
          cam.targetPitch = null;
        }
      } else if (!cam.isDragging) {
        cam.yaw += cam.velYaw;
        cam.pitch += cam.velPitch;
        cam.velYaw *= 0.92;
        cam.velPitch *= 0.92;
        if (!prefersReduced && Math.abs(cam.velYaw) < 0.0008) {
          cam.yaw += 0.0014;
        }
      }
      cam.pitch = Math.max(-1.05, Math.min(1.05, cam.pitch));
      cam.zoom += (cam.targetZoom - cam.zoom) * 0.1;

      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.clearRect(0, 0, width, height);

      const cx = width / 2;
      const cy = height / 2 - (width < 720 ? 18 : 6);
      const baseScale = Math.min(width, height) / 720;
      const fov = 560 * Math.max(0.76, Math.min(1.22, baseScale * 1.08));

      // 1. 深空星尘与中央极光雾气
      for (const s of graphData.stars) {
        const twinkle = prefersReduced ? 1 : 0.65 + 0.35 * Math.sin(time * s.twinkleSpeed + s.twinklePhase);
        ctx.fillStyle = `rgba(196, 214, 255, ${(s.alpha * twinkle).toFixed(3)})`;
        ctx.beginPath();
        ctx.arc(s.x * width, s.y * height, s.size, 0, Math.PI * 2);
        ctx.fill();
      }

      const nebulaGrad = ctx.createRadialGradient(cx, cy, 10, cx, cy, Math.max(width, height) * 0.44);
      nebulaGrad.addColorStop(0, 'rgba(34, 211, 238, 0.14)');
      nebulaGrad.addColorStop(0.35, 'rgba(99, 102, 241, 0.09)');
      nebulaGrad.addColorStop(0.7, 'rgba(139, 92, 246, 0.04)');
      nebulaGrad.addColorStop(1, 'rgba(4, 6, 14, 0)');
      ctx.fillStyle = nebulaGrad;
      ctx.fillRect(0, 0, width, height);

      // 2. 投影所有 3D 节点
      const projected: ProjectedNode[] = graphData.nodes.map((node, idx) => {
        let nx = node.x;
        let ny = node.y;
        let nz = node.z;
        if (!prefersReduced && node.orbitSpeed > 0) {
          const ang = time * node.orbitSpeed;
          const cosA = Math.cos(ang);
          const sinA = Math.sin(ang);
          nx = node.x * cosA - node.z * sinA;
          nz = node.x * sinA + node.z * cosA;
        }
        const p = project3D(nx, ny, nz, cam.yaw, cam.pitch, cx, cy, fov, cam.zoom);
        return { idx, node, ...p };
      });
      cam.projected = projected;

      // 3. 悬停磁吸检测（选取离鼠标最近的可视节点）
      let hoveredIdx = -1;
      let bestDist = 34;
      for (const pn of projected) {
        if (!matchesFilter(pn.node)) continue;
        const hitR = Math.max(18, pn.node.radius * pn.scale + 10);
        const dist = Math.hypot(pn.sx - cam.mouseX, pn.sy - cam.mouseY);
        if (dist < Math.min(bestDist, hitR)) {
          bestDist = dist;
          hoveredIdx = pn.idx;
        }
      }
      cam.hoveredIdx = hoveredIdx;
      const hoveredNode = hoveredIdx >= 0 ? projected[hoveredIdx].node : null;

      // 更新浮标状态（仅当目标节点变更且未被当前抽屉选中时触发 React 更新）
      if (hoveredNode && !cam.isDragging && hoveredNode.id !== selectedId) {
        const pn = projected[hoveredIdx];
        const tipKey = `${hoveredNode.id}:${Math.round(pn.sx / 6)}:${Math.round(pn.sy / 6)}`;
        if (tipKey !== lastTipKey) {
          lastTipKey = tipKey;
          setHoveredTip({
            x: pn.sx,
            y: pn.sy,
            title: hoveredNode.kind === 'core' ? `累计达标率 ${hoveredNode.label}` : hoveredNode.label,
            sub: hoveredNode.sublabel,
            color: hoveredNode.color,
          });
        }
      } else if (lastTipKey !== '') {
        lastTipKey = '';
        setHoveredTip(null);
      }

      // 4. 倾斜轨道参考光环（营造 3D 球面空间感）
      const drawOrbitRing = (rx: number, ry: number, tilt: number, color: string): void => {
        ctx.save();
        ctx.translate(cx, cy);
        ctx.rotate(tilt);
        ctx.strokeStyle = color;
        ctx.lineWidth = 1;
        ctx.setLineDash([4, 8]);
        ctx.beginPath();
        ctx.ellipse(0, 0, rx * cam.zoom * baseScale, ry * cam.zoom * baseScale, 0, 0, Math.PI * 2);
        ctx.stroke();
        ctx.restore();
      };
      drawOrbitRing(225, 86, -0.22 + cam.pitch * 0.25, 'rgba(34, 211, 238, 0.12)');
      drawOrbitRing(325, 118, 0.19 - cam.pitch * 0.2, 'rgba(167, 139, 250, 0.10)');

      // 5. 绘制突触连线
      for (const edge of graphData.edges) {
        const a = projected[edge.fromIdx];
        const b = projected[edge.toIdx];
        if (!matchesFilter(a.node) || !matchesFilter(b.node)) continue;
        const isHighlighted =
          hoveredIdx === edge.fromIdx ||
          hoveredIdx === edge.toIdx ||
          selectedId === a.node.id ||
          selectedId === b.node.id;
        const searchDim = kw && (!matchesSearch(a.node) && !matchesSearch(b.node));
        const baseAlpha = Math.min(a.depthAlpha, b.depthAlpha) * edge.strength;
        const alpha = searchDim ? 0.05 : isHighlighted ? 0.78 : baseAlpha * 0.28;

        ctx.strokeStyle = edge.color;
        ctx.globalAlpha = alpha;
        ctx.lineWidth = isHighlighted ? 1.8 : 0.85;
        ctx.beginPath();
        ctx.moveTo(a.sx, a.sy);
        ctx.lineTo(b.sx, b.sy);
        ctx.stroke();
      }
      ctx.globalAlpha = 1;

      // 6. 绘制活体突触脉冲光粒
      if (!prefersReduced) {
        for (const p of graphData.pulses) {
          p.t += p.speed;
          if (p.t > 1) p.t -= 1;
          const edge = graphData.edges[p.edgeIdx];
          if (!edge) continue;
          const a = projected[edge.fromIdx];
          const b = projected[edge.toIdx];
          if (!matchesFilter(a.node) || !matchesFilter(b.node)) continue;
          if (kw && !matchesSearch(a.node) && !matchesSearch(b.node)) continue;

          const u = p.reverse ? 1 - p.t : p.t;
          const px = a.sx + (b.sx - a.sx) * u;
          const py = a.sy + (b.sy - a.sy) * u;
          const fade = Math.sin(u * Math.PI);
          ctx.globalAlpha = Math.min(a.depthAlpha, b.depthAlpha) * fade * 0.92;
          ctx.fillStyle = edge.color;
          ctx.shadowColor = edge.color;
          ctx.shadowBlur = 10;
          ctx.beginPath();
          ctx.arc(px, py, p.size, 0, Math.PI * 2);
          ctx.fill();
        }
        ctx.shadowBlur = 0;
        ctx.globalAlpha = 1;
      }

      // 7. 按 z 深度由远及近绘制所有神经元节点
      const sorted = [...projected].sort((a, b) => b.rz - a.rz);
      for (const pn of sorted) {
        const { node } = pn;
        if (!matchesFilter(node)) continue;

        const isHovered = pn.idx === hoveredIdx;
        const isSelected = selectedId === node.id;
        const searchHit = !kw || matchesSearch(node);
        const dimAlpha = searchHit ? 1 : 0.14;
        const r = Math.max(2.6, node.radius * pn.scale * (isHovered || isSelected ? 1.24 : 1));

        ctx.save();
        ctx.globalAlpha = pn.depthAlpha * dimAlpha;

        if (node.kind === 'core') {
          // 中央 AI 进化核心 Living Orb
          const pulse = prefersReduced ? 1 : 1 + 0.08 * Math.sin(time * 0.045);
          const outerGlow = ctx.createRadialGradient(pn.sx, pn.sy, r * 0.2, pn.sx, pn.sy, r * 2.5 * pulse);
          outerGlow.addColorStop(0, 'rgba(34, 211, 238, 0.52)');
          outerGlow.addColorStop(0.45, 'rgba(99, 102, 241, 0.26)');
          outerGlow.addColorStop(1, 'rgba(139, 92, 246, 0)');
          ctx.fillStyle = outerGlow;
          ctx.beginPath();
          ctx.arc(pn.sx, pn.sy, r * 2.5 * pulse, 0, Math.PI * 2);
          ctx.fill();

          // 动态旋转双环
          ctx.save();
          ctx.translate(pn.sx, pn.sy);
          ctx.rotate(prefersReduced ? 0.4 : time * 0.012);
          ctx.strokeStyle = 'rgba(34, 211, 238, 0.65)';
          ctx.lineWidth = 1.4;
          ctx.beginPath();
          ctx.ellipse(0, 0, r * 1.42, r * 0.58, 0, 0, Math.PI * 2);
          ctx.stroke();
          ctx.rotate(1.1);
          ctx.strokeStyle = 'rgba(192, 132, 252, 0.55)';
          ctx.beginPath();
          ctx.ellipse(0, 0, r * 1.56, r * 0.52, 0, 0, Math.PI * 2);
          ctx.stroke();
          ctx.restore();

          // 球体核心渐变
          const orbGrad = ctx.createRadialGradient(pn.sx - r * 0.3, pn.sy - r * 0.35, r * 0.1, pn.sx, pn.sy, r);
          orbGrad.addColorStop(0, '#E0F2FE');
          orbGrad.addColorStop(0.35, '#22D3EE');
          orbGrad.addColorStop(0.75, '#4F46E5');
          orbGrad.addColorStop(1, '#312E81');
          ctx.fillStyle = orbGrad;
          ctx.shadowColor = '#22D3EE';
          ctx.shadowBlur = 24;
          ctx.beginPath();
          ctx.arc(pn.sx, pn.sy, r, 0, Math.PI * 2);
          ctx.fill();
          ctx.shadowBlur = 0;

          ctx.fillStyle = '#F8FAFC';
          ctx.font = `700 ${Math.round(Math.max(12, r * 0.42))}px "Space Grotesk", sans-serif`;
          ctx.textAlign = 'center';
          ctx.textBaseline = 'middle';
          ctx.fillText(node.label, pn.sx, pn.sy - 2);
          ctx.fillStyle = 'rgba(224, 242, 254, 0.85)';
          ctx.font = `500 ${Math.round(Math.max(9, r * 0.24))}px "Noto Sans SC", sans-serif`;
          ctx.fillText('AI 核心', pn.sx, pn.sy + Math.max(11, r * 0.36));
        } else {
          // 节点辉光
          const halo = ctx.createRadialGradient(pn.sx, pn.sy, r * 0.1, pn.sx, pn.sy, r * (isHovered || isSelected ? 3.2 : 2.3));
          halo.addColorStop(0, node.color);
          halo.addColorStop(1, 'rgba(0,0,0,0)');
          ctx.fillStyle = halo;
          ctx.globalAlpha = pn.depthAlpha * dimAlpha * (isHovered || isSelected ? 0.65 : 0.32);
          ctx.beginPath();
          ctx.arc(pn.sx, pn.sy, r * (isHovered || isSelected ? 3.2 : 2.3), 0, Math.PI * 2);
          ctx.fill();

          ctx.globalAlpha = pn.depthAlpha * dimAlpha;
          ctx.fillStyle = node.color;
          ctx.beginPath();
          ctx.arc(pn.sx, pn.sy, r, 0, Math.PI * 2);
          ctx.fill();

          // 亮白内核反光点
          ctx.fillStyle = 'rgba(255, 255, 255, 0.82)';
          ctx.beginPath();
          ctx.arc(pn.sx - r * 0.24, pn.sy - r * 0.24, r * 0.28, 0, Math.PI * 2);
          ctx.fill();

          if (node.hasGoldRing || isSelected || isHovered) {
            ctx.strokeStyle = isSelected ? '#F8FAFC' : node.hasGoldRing ? 'rgba(251, 191, 36, 0.82)' : node.color;
            ctx.lineWidth = isSelected ? 2 : 1.3;
            ctx.beginPath();
            ctx.arc(pn.sx, pn.sy, r + (isHovered || isSelected ? 5 : 3.5), 0, Math.PI * 2);
            ctx.stroke();
          }

          // 为章节星团与较近的实战脉冲星绘制清晰中文标签
          const shouldLabel =
            node.kind === 'section' ||
            (node.kind === 'decision' && (pn.rz < 120 || isHovered || isSelected || (kw && searchHit))) ||
            (node.kind === 'rule' && (isHovered || isSelected || (kw && searchHit)));

          if (shouldLabel) {
            const fontSize = node.kind === 'section' ? 12.5 : 11;
            ctx.font = `${node.kind === 'section' ? 600 : 500} ${fontSize}px "Noto Sans SC", "Space Grotesk", sans-serif`;
            ctx.textAlign = 'center';
            ctx.textBaseline = 'top';
            ctx.fillStyle = 'rgba(4, 6, 14, 0.72)';
            const ty = pn.sy + r + 7;
            ctx.fillText(node.label, pn.sx + 0.8, ty + 0.8);
            ctx.fillStyle = isSelected || isHovered ? '#FFFFFF' : node.kind === 'section' ? '#E2E8F0' : 'rgba(226, 232, 240, 0.9)';
            ctx.fillText(node.label, pn.sx, ty);
          }
        }

        ctx.restore();
      }

      rafId = window.requestAnimationFrame(drawFrame);
    };

    /**
     * 原生非 passive 滚轮/捏合缩放处理器：阻止 Chromium/Safari 放大整个页面，仅缩放 3D 神经星云。
     */
    const onNativeWheel = (e: WheelEvent): void => {
      e.preventDefault();
      // Mac 触控板双指捏合会带 ctrlKey: true，deltaY 较小，用更细腻的系数；普通滚轮做单次限幅
      const rawDelta = e.ctrlKey ? -e.deltaY * 0.008 : -e.deltaY * 0.0018;
      const clampedDelta = Math.max(-0.22, Math.min(0.22, rawDelta));
      camRef.current.targetZoom = Math.max(0.55, Math.min(2.1, camRef.current.targetZoom + clampedDelta));
    };

    /**
     * 阻止 Safari/WebKit 在触控板双指捏合时触发整页 gesture 缩放。
     */
    const onPreventGesture = (e: Event): void => {
      e.preventDefault();
    };

    canvas.addEventListener('wheel', onNativeWheel, { passive: false });
    canvas.addEventListener('gesturestart', onPreventGesture, { passive: false });
    canvas.addEventListener('gesturechange', onPreventGesture, { passive: false });

    rafId = window.requestAnimationFrame(drawFrame);
    return () => {
      window.cancelAnimationFrame(rafId);
      canvas.removeEventListener('wheel', onNativeWheel);
      canvas.removeEventListener('gesturestart', onPreventGesture);
      canvas.removeEventListener('gesturechange', onPreventGesture);
      ro.disconnect();
    };
  }, [graphData, layerFilter, searchQuery, selectedId]);

  const handlePointerDown = (e: React.PointerEvent<HTMLCanvasElement>): void => {
    const cam = camRef.current;
    cam.isDragging = true;
    cam.dragMoved = false;
    cam.lastX = e.clientX;
    cam.lastY = e.clientY;
    cam.targetYaw = null;
    cam.targetPitch = null;
    e.currentTarget.setPointerCapture(e.pointerId);
  };

  const handlePointerMove = (e: React.PointerEvent<HTMLCanvasElement>): void => {
    const rect = e.currentTarget.getBoundingClientRect();
    const cam = camRef.current;
    cam.mouseX = e.clientX - rect.left;
    cam.mouseY = e.clientY - rect.top;

    if (cam.isDragging) {
      const dx = e.clientX - cam.lastX;
      const dy = e.clientY - cam.lastY;
      if (Math.abs(dx) + Math.abs(dy) > 3) {
        cam.dragMoved = true;
      }
      cam.velYaw = dx * 0.0055;
      cam.velPitch = dy * 0.0045;
      cam.yaw += cam.velYaw;
      cam.pitch = Math.max(-1.05, Math.min(1.05, cam.pitch + cam.velPitch));
      cam.lastX = e.clientX;
      cam.lastY = e.clientY;
    }
  };

  const handlePointerUp = (e: React.PointerEvent<HTMLCanvasElement>): void => {
    const cam = camRef.current;
    cam.isDragging = false;
    if (e.currentTarget.hasPointerCapture(e.pointerId)) {
      e.currentTarget.releasePointerCapture(e.pointerId);
    }

    if (!cam.dragMoved && cam.hoveredIdx >= 0) {
      const target = cam.projected[cam.hoveredIdx];
      if (target) {
        // 平滑旋转将所选节点朝向观察者
        if (target.node.kind !== 'core') {
          const desiredYaw = Math.atan2(target.node.x, target.node.z);
          cam.targetYaw = desiredYaw;
          const horiz = Math.hypot(target.node.x, target.node.z) || 1;
          cam.targetPitch = Math.max(-0.7, Math.min(0.7, -Math.atan2(target.node.y, horiz) * 0.65));
        }
        onSelect(target.node.payload, target.node.id);
      }
    }
  };

  const handlePointerLeave = (): void => {
    camRef.current.mouseX = -9999;
    camRef.current.mouseY = -9999;
    setHoveredTip(null);
  };

  return (
    <div ref={wrapRef} className="evo-neural-wrap">
      <canvas
        ref={canvasRef}
        className="evo-neural-canvas"
        style={{ cursor: hoveredTip ? 'pointer' : 'grab' }}
        onPointerDown={handlePointerDown}
        onPointerMove={handlePointerMove}
        onPointerUp={handlePointerUp}
        onPointerCancel={handlePointerUp}
        onPointerLeave={handlePointerLeave}
        role="img"
        aria-label="可拖拽旋转的 3D AI 神经记忆星云"
      />
      {hoveredTip ? (
        <div
          className="evo-neural-tooltip"
          style={{
            left: Math.min(Math.max(hoveredTip.x + 16, 16), (wrapRef.current?.clientWidth ?? 1000) - 240),
            top: Math.max(hoveredTip.y - 48, 72),
          }}
        >
          <div className="evo-neural-tip-title">
            <span className="evo-tip-dot" style={{ backgroundColor: hoveredTip.color }} />
            {hoveredTip.title}
          </div>
          <div className="evo-neural-tip-sub">{hoveredTip.sub}</div>
        </div>
      ) : null}
    </div>
  );
}
