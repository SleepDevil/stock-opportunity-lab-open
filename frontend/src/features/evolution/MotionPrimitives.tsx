import type { MouseEvent, ReactNode } from 'react';
import { useEffect, useRef } from 'react';
import { animate, motion, useInView, useMotionValue, useTransform } from 'framer-motion';

type SpotlightCardProps = {
  children: ReactNode;
  className?: string;
  beam?: boolean;
  onClick?: () => void;
};

/**
 * 鼠标跟随径向聚光灯液态玻璃容器，可选启用旋转流光描边（Border Beam）。
 */
export function SpotlightCard({ children, className, beam = false, onClick }: SpotlightCardProps) {
  const cardRef = useRef<HTMLDivElement | null>(null);

  const handleMouseMove = (event: MouseEvent<HTMLDivElement>): void => {
    const el = cardRef.current;
    if (!el) return;
    const rect = el.getBoundingClientRect();
    const x = event.clientX - rect.left;
    const y = event.clientY - rect.top;
    el.style.setProperty('--mx', `${x.toFixed(1)}px`);
    el.style.setProperty('--my', `${y.toFixed(1)}px`);
  };

  const classes = ['evo-glass-card', beam ? 'evo-border-beam' : '', onClick ? 'evo-card-clickable' : '', className ?? '']
    .filter(Boolean)
    .join(' ');

  return (
    <div
      ref={cardRef}
      className={classes}
      onMouseMove={handleMouseMove}
      onClick={onClick}
      role={onClick ? 'button' : undefined}
      tabIndex={onClick ? 0 : undefined}
      onKeyDown={
        onClick
          ? (e) => {
              if (e.key === 'Enter' || e.key === ' ') {
                e.preventDefault();
                onClick();
              }
            }
          : undefined
      }
    >
      <div className="evo-spotlight-layer" aria-hidden="true" />
      <div className="evo-glass-inner">{children}</div>
    </div>
  );
}

type AnimatedCounterProps = {
  value: number;
  decimals?: number;
  suffix?: string;
  prefix?: string;
  className?: string;
};

/**
 * 平滑物理滚动计数数字组件，进入视口或数值更新时弹性递增至目标值。
 */
export function AnimatedCounter({
  value,
  decimals = 0,
  suffix = '',
  prefix = '',
  className,
}: AnimatedCounterProps) {
  const spanRef = useRef<HTMLSpanElement | null>(null);
  const inView = useInView(spanRef, { once: true, amount: 0.2 });
  const count = useMotionValue(0);
  const formatted = useTransform(count, (latest) => `${prefix}${latest.toFixed(decimals)}${suffix}`);

  useEffect(() => {
    if (!inView) return;
    const controls = animate(count, value, {
      duration: 0.9,
      ease: [0.22, 1, 0.36, 1],
    });
    return () => controls.stop();
  }, [count, value, inView]);

  return (
    <motion.span ref={spanRef} className={className ? `evo-num ${className}` : 'evo-num'}>
      {formatted}
    </motion.span>
  );
}

type HoloRingGaugeProps = {
  percent: number;
  label: string;
  sublabel?: string;
  size?: number;
};

/**
 * 青紫全息发光环形进度仪，用于展现 AI 累计进化达标率与能量状态。
 */
export function HoloRingGauge({ percent, label, sublabel, size = 156 }: HoloRingGaugeProps) {
  const clamped = Math.max(0, Math.min(100, percent));
  const stroke = 10;
  const radius = (size - stroke * 2) / 2;
  const center = size / 2;
  const circumference = 2 * Math.PI * radius;

  return (
    <div className="evo-holo-gauge" style={{ width: size, height: size }}>
      <svg width={size} height={size} viewBox={`0 0 ${size} ${size}`} aria-label={`${label} ${clamped.toFixed(1)}%`}>
        <defs>
          <linearGradient id="evoHoloRingGrad" x1="0%" y1="0%" x2="100%" y2="100%">
            <stop offset="0%" stopColor="#22D3EE" />
            <stop offset="55%" stopColor="#818CF8" />
            <stop offset="100%" stopColor="#C084FC" />
          </linearGradient>
          <filter id="evoHoloGlow" x="-30%" y="-30%" width="160%" height="160%">
            <feGaussianBlur stdDeviation="3.5" result="blur" />
            <feMerge>
              <feMergeNode in="blur" />
              <feMergeNode in="SourceGraphic" />
            </feMerge>
          </filter>
        </defs>

        <circle
          cx={center}
          cy={center}
          r={radius + 6}
          fill="none"
          stroke="rgba(167, 139, 250, 0.16)"
          strokeWidth="1"
          strokeDasharray="3 5"
        />
        <circle
          cx={center}
          cy={center}
          r={radius}
          fill="none"
          stroke="rgba(148, 163, 184, 0.14)"
          strokeWidth={stroke}
        />
        <motion.circle
          cx={center}
          cy={center}
          r={radius}
          fill="none"
          stroke="url(#evoHoloRingGrad)"
          strokeWidth={stroke}
          strokeLinecap="round"
          strokeDasharray={circumference}
          filter="url(#evoHoloGlow)"
          transform={`rotate(-90 ${center} ${center})`}
          initial={{ strokeDashoffset: circumference }}
          animate={{ strokeDashoffset: circumference * (1 - clamped / 100) }}
          transition={{ duration: 1.15, ease: [0.22, 1, 0.36, 1] }}
        />
      </svg>
      <div className="evo-holo-center">
        <AnimatedCounter value={clamped} decimals={1} suffix="%" className="evo-holo-value" />
        <span className="evo-holo-label">{label}</span>
        {sublabel ? <span className="evo-holo-sub">{sublabel}</span> : null}
      </div>
    </div>
  );
}
