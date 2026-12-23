import { Alert, Button, Group, Paper, SimpleGrid, Stack, Text, TextInput } from '@mantine/core';
import { useQuery } from '@tanstack/react-query';
import { useMemo } from 'react';

import { TradingDatePicker, useTradingCalendar } from '../../components/TradingDatePicker';
import { StatusTile } from '../../components/common';
import { fetchRecommendationPerformance, fetchScreenReports } from '../../lib/api';
import { displayTradeDate, formatPct, toTradeDate } from '../../lib/format';
import { CohortPerformance } from './RecommendationPerformancePanel';

export function AutomaticValidationPanel({ reportDate, onReportDateChange, excludedBoards = [] }: { reportDate: string; onReportDateChange: (date: string) => void; excludedBoards?: string[] }) {
  const calendar = useTradingCalendar();
  const reports = useQuery({ queryKey: ['screen-reports'], queryFn: fetchScreenReports });
  const reportDates = useMemo(() => (reports.data?.dates ?? []).map(displayTradeDate), [reports.data]);
  const available = reportDates.includes(reportDate) && Boolean(calendar.data?.dates.includes(reportDate));
  const replay = useQuery({
    queryKey: ['recommendation-performance', 'report', toTradeDate(reportDate), excludedBoards],
    queryFn: () => fetchRecommendationPerformance({ report_date: toTradeDate(reportDate), exclude_boards: excludedBoards }),
    enabled: available,
    staleTime: 5 * 60_000,
    retry: false
  });
  const result = replay.data;
  const cohort = result?.cohorts.find((item) => item.report_date === toTradeDate(reportDate));
  const metrics = cohort?.is_backfill ? result?.backfill_outcome_metrics : result?.outcome_metrics;
  const closed = metrics?.closed_count ?? 0;

  return <Stack gap="md">
    <SimpleGrid cols={{ base: 1, lg: 2 }} spacing="md" className="control-grid">
      <Paper className="operation-card" withBorder>
        <Text fw={600}>历史推荐策略验证</Text>
        <Text size="xs" c="dimmed" mb="md">选择选股报告，系统自动回放买入、持有和退出，跟踪到最新可用行情。</Text>
        <SimpleGrid cols={{ base: 1, sm: 2 }} spacing="sm">
          <TradingDatePicker label="选股报告日期" value={reportDate}
            description="读取这一天的候选和买入计划。"
            onChange={(date) => date && onReportDateChange(date)} />
          <TextInput label="卖出时间" value="按策略自动生成" readOnly
            inputWrapperOrder={['label', 'input', 'description', 'error']}
            description="逐只按止盈、止损和最长持有期决定。" />
        </SimpleGrid>
        <Text size="xs" c="dimmed" mt="sm">次一交易日尝试买入，T+1 后检查退出条件；尚未退出的股票继续显示持有中。</Text>
        <Group mt="md" justify="space-between">
          <Text size="xs" c="dimmed">卖出日期与原因在下方逐只展示。</Text>
          <Button variant="default" size="xs" disabled={!available} loading={replay.isFetching} onClick={() => replay.refetch()}>刷新验证结果</Button>
        </Group>
      </Paper>
      <Paper className="operation-card" withBorder>
        <Text fw={600}>验证摘要</Text>
        <Text size="xs" c="dimmed" mb="md">胜率只统计已平仓交易；持有中和未成交不计入。</Text>
        {cohort?.is_backfill ? <Text size="xs" c="orange" mb="sm">历史补扫结果，按当前规则重建，单独统计。</Text> : null}
        <SimpleGrid cols={2} spacing="sm">
          <StatusTile label="候选样本" value={`${cohort?.candidate_count ?? 0} 只`} />
          <StatusTile label="已成交" value={`${metrics?.filled_count ?? 0} 只`} />
          <StatusTile label="已平仓" value={`${closed} 只`} />
          <StatusTile label="已实现胜率" value={result ? (closed > 0 ? formatPct(metrics?.realized_win_rate_pct) : '暂不统计') : '-'} />
        </SimpleGrid>
      </Paper>
    </SimpleGrid>
    {reports.isError || replay.isError ? <Alert color="red" title="验证数据加载失败">{String((reports.error ?? replay.error)?.message)}</Alert> : null}
    {!reports.isPending && !reportDates.length ? <Alert color="blue" title="暂无选股报告">先生成盘后扫描报告，随后即可自动查看策略验证结果。</Alert> : null}
    {reports.data && reportDates.length > 0 && !reportDates.includes(reportDate) ? <Alert color="blue" title="这一天还没有选股报告">{reportDate} 是交易日，但尚未生成对应报告。请先完成这一天的盘后扫描，或选择已有报告的日期。</Alert> : null}
    {replay.isFetching && !result ? <Paper className="operation-card" withBorder><Text c="dimmed">正在读取逐日买入和自动退出结果...</Text></Paper> : null}
    {cohort && result ? <CohortPerformance cohort={cohort} valuationBasis={result.data_quality.valuation_basis} /> : null}
  </Stack>;
}
