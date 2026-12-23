import { Badge, Group, Paper, Tabs, Text } from '@mantine/core';
import { useQuery } from '@tanstack/react-query';
import { useNavigate, useSearch } from '@tanstack/react-router';
import { Activity, BarChart3, DatabaseZap, Target, Workflow } from 'lucide-react';

import { ReportsPanel } from '../../components/ReportsPanel';
import { fetchLearningSummary } from '../../lib/api';
import type { BacktestResponse, ScreenResponse } from '../../types/api';
import { LearningPanel } from './LearningPanel';
import { AutomaticValidationPanel } from './AutomaticValidationPanel';
import { RecommendationPerformancePanel } from './RecommendationPerformancePanel';
import { QuantExperimentPanel } from '../quant/QuantExperimentPanel';

export type BacktestPageState = {
  screenDate: string;
  setScreenDate: (value: string) => void;
  actualDate: string;
  setActualDate: (value: string) => void;
  refresh: boolean;
  screen?: ScreenResponse;
  backtest?: BacktestResponse;
  backtestLoading: boolean;
  evolutionLoading: boolean;
  screenLoading: boolean;
  handleBacktest: () => void;
  handleEvolutionCycle: () => void;
  taskError: string;
  effectiveExcludedBoards?: string[];
};

export function BacktestPage({ state }: { state: BacktestPageState }) {
  const {
    screenDate,
    setScreenDate,
    actualDate,
    refresh,
    screen,
    backtest,
    evolutionLoading,
    handleEvolutionCycle,
    effectiveExcludedBoards = [],
  } = state;
  const learningQuery = useQuery({
    queryKey: ['learning-summary'],
    queryFn: fetchLearningSummary
  });
  const learning = learningQuery.data ?? backtest?.learning_summary;
  const { workspace } = useSearch({ from: '/backtest' });
  const navigate = useNavigate();
  const workspaceDescription = workspace === 'performance'
    ? '逐日核对历史推荐，分别追踪策略净收益与买入持有表现，并与上证指数比较。'
    : workspace === 'quant'
    ? '检验多日策略和参数组合，比较收益、回撤、胜率与基准。'
    : workspace === 'learning'
      ? '复盘已验证样本，查看策略变化建议和历史学习记录。'
      : workspace === 'reports'
        ? '查看已经落盘的选股与回测报告，核对数据来源。'
        : '选择历史选股报告，自动跟踪买入、止盈止损退出和已实现盈亏。';

  return (
    <Tabs value={workspace} onChange={(value) => navigate({ to: '/backtest', search: { workspace: value ?? 'performance' } })} className="backtest-workspace" keepMounted={false}>
      <Paper className="backtest-mode-bar" withBorder>
        <Group justify="space-between" align="flex-start" mb="sm">
          <div>
            <Text fw={650}>选择研究任务</Text>
            <Text size="sm" c="dimmed">{workspaceDescription}</Text>
          </div>
          <Badge color={workspace === 'performance' || workspace === 'quant' ? 'teal' : 'blue'} variant="light">
            {workspace === 'performance' ? '推荐实绩' : workspace === 'quant' ? '多日策略' : workspace === 'validation' ? '策略验证' : '研究记录'}
          </Badge>
        </Group>
        <Tabs.List grow>
          <Tabs.Tab value="performance" leftSection={<Activity size={16} />}>推荐兑现</Tabs.Tab>
          <Tabs.Tab value="validation" leftSection={<Target size={16} />}>策略验证</Tabs.Tab>
          <Tabs.Tab value="quant" leftSection={<BarChart3 size={16} />}>量化策略</Tabs.Tab>
          <Tabs.Tab value="learning" leftSection={<Workflow size={16} />}>策略复盘</Tabs.Tab>
          <Tabs.Tab value="reports" leftSection={<DatabaseZap size={16} />}>本地记录</Tabs.Tab>
        </Tabs.List>
      </Paper>

      <Tabs.Panel value="performance" pt="md">
        <RecommendationPerformancePanel excludedBoards={effectiveExcludedBoards} />
      </Tabs.Panel>

      <Tabs.Panel value="validation" pt="md">
        <AutomaticValidationPanel reportDate={screenDate} onReportDateChange={setScreenDate} excludedBoards={effectiveExcludedBoards} />
      </Tabs.Panel>

      <Tabs.Panel value="quant" pt="md">
        <QuantExperimentPanel screenDate={screenDate} refresh={refresh} excludedBoards={effectiveExcludedBoards} />
      </Tabs.Panel>

      <Tabs.Panel value="learning" pt="md">
          <LearningPanel
            actualDate={actualDate}
            backtest={backtest}
            learning={learning}
            loading={learningQuery.isPending}
            evolutionLoading={evolutionLoading}
            onRunEvolution={handleEvolutionCycle}
            excludedBoards={effectiveExcludedBoards}
          />
      </Tabs.Panel>

      <Tabs.Panel value="reports" pt="md">
        <ReportsPanel screen={screen} backtest={backtest} />
      </Tabs.Panel>
    </Tabs>
  );
}
