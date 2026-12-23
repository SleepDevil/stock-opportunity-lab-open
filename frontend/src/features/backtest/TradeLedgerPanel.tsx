import { useEffect, useState } from 'react';
import { Accordion, Alert, Badge, Button, Drawer, Group, NumberInput, Paper, Select, SimpleGrid, Skeleton, Stack, Table, Text } from '@mantine/core';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { ChevronLeft, ChevronRight } from 'lucide-react';
import dayjs from 'dayjs';

import { StatusTile } from '../../components/common';
import { TradingDatePicker } from '../../components/TradingDatePicker';
import { StockKlineHover } from '../../components/StockKlineHover';
import { fetchRecommendationPerformance, fetchTradeLedger, fetchTradeReviews } from '../../lib/api';
import { classForSigned, displayTradeDate, formatNumber, formatPct, toTradeDate } from '../../lib/format';
import { boardOptions } from '../settings/settingsModel';
import type { CompleteTradeReview } from '../../types/api';
import { buyReason, ledgerStrategyLabel, tradePosition } from './tradeLedgerModel';

export function TradeLedgerPanel({ asOfDate, excludedBoards = [] }: { asOfDate: string; excludedBoards?: string[] }) {
  const queryClient = useQueryClient();
  const [scope, setScope] = useState('original_report');
  const [strategyKey, setStrategyKey] = useState<string | null>(null);
  const [buyDate, setBuyDate] = useState<string | null>(null);
  const [budget, setBudget] = useState<number | string>(10000);
  const [detail, setDetail] = useState<CompleteTradeReview | null>(null);
  const exclusions = excludedBoards.join(',');
  useEffect(() => { setDetail(null); setBuyDate(null); }, [exclusions]);
  const reviews = useQuery({ queryKey: ['trade-reviews', asOfDate, excludedBoards], queryFn: () => fetchTradeReviews(asOfDate, excludedBoards) });
  const groups = reviews.data?.groups.filter(group => group.scope === scope) ?? [];
  const group = groups.find(item => item.strategy_key === strategyKey) ?? groups[0];
  const ledger = useQuery({
    queryKey: ['trade-ledger', asOfDate, scope, group?.strategy_key, buyDate, excludedBoards],
    queryFn: () => fetchTradeLedger({ as_of_date: asOfDate, scope, strategy_key: group!.strategy_key, exclude_boards: excludedBoards, ...(buyDate ? { buy_date: buyDate } : {}) }),
    enabled: Boolean(group)
  });
  const replay = useMutation({
    mutationFn: () => fetchRecommendationPerformance({ end_date: asOfDate, lookback_days: 62, exclude_boards: excludedBoards }),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ['trade-reviews'] });
      void queryClient.invalidateQueries({ queryKey: ['trade-ledger'] });
    }
  });
  const data = ledger.data;
  const day = buyDate ?? data?.buy_date ?? null;
  const days = data?.days ?? [];
  const dayIndex = days.findIndex(item => item.date === day);
  const rows = data?.records ?? [];
  const amount = rows.reduce((sum, record) => sum + (tradePosition(record, Number(budget), group?.strategy).amount ?? 0), 0);
  const dayMetrics = data?.day_metrics;
  const error = reviews.error || ledger.error || replay.error;

  function selectSource(value: string | null) {
    setScope(value ?? 'original_report');
    setStrategyKey(null);
    setBuyDate(null);
    setDetail(null);
  }

  return (
    <Paper className="learning-panel trade-ledger-panel" withBorder>
      <Group justify="space-between" mb="md" align="flex-start">
        <div>
          <Text fw={650} size="lg">每日交易记录</Text>
          <Text size="sm" c="dimmed">选择买入日，查看当日买入的股票、原因和卖出计划。复盘截至 {displayTradeDate(asOfDate)}。</Text>
        </div>
        <Button variant="light" loading={replay.isPending} onClick={() => replay.mutate()}>更新近两个月记录</Button>
      </Group>
      {error ? <Alert color="red" mb="sm">{String(error)}</Alert> : null}
      {replay.data?.trade_review_status?.status === 'failed' ? <Alert color="orange" mb="sm">{replay.data.trade_review_status.message}</Alert> : null}
      <SimpleGrid cols={{ base: 1, sm: 2, xl: 4 }} spacing="sm" className="trade-ledger-controls">
        <Select label="推荐来源" value={scope} onChange={selectSource} allowDeselect={false}
          data={[{ value: 'original_report', label: '原始推荐' }, { value: 'historical_backfill', label: '历史补扫' }]} />
        <Select label="执行策略" value={group?.strategy_key ?? null} allowDeselect={false} disabled={!groups.length}
          data={groups.map(item => ({ value: item.strategy_key, label: ledgerStrategyLabel(item.strategy) }))}
          onChange={value => { setStrategyKey(value); setBuyDate(null); setDetail(null); }} />
        <TradingDatePicker label="买入日期" value={day ? displayTradeDate(day) : null} disabled={!group}
          excludeDate={date => toTradeDate(date) > asOfDate}
          onChange={value => { setBuyDate(value ? toTradeDate(value) : null); setDetail(null); }} />
        <NumberInput label="每只股票估算预算（元）" value={budget} onChange={setBudget} min={0} max={10000000} step={1000}
          thousandSeparator="," decimalScale={0} />
      </SimpleGrid>
      {excludedBoards.length ? <Text size="sm" mt="sm">已按全局设置排除：{boardOptions.filter(option => excludedBoards.includes(option.value)).map(option => option.label).join(' / ')}。交易与汇总按此范围统计。</Text> : null}
      {group ? <Text size="sm" mt="sm">次一交易日开盘买入 · {ledgerStrategyLabel(group.strategy)}</Text> : null}
      <Text size="xs" c="dimmed" mt="xs">历史回放未记录实际股数。下方按预算、成交价及整手规则估算数量，修改预算不会改变原回放胜率。</Text>
      {reviews.isPending ? <Skeleton height={120} mt="md" /> : null}
      {!reviews.isPending && !group ? <Text size="sm" c="dimmed" mt="md">当前来源和排除设置下没有交易记录。</Text> : null}
      {group ? <>
        <Group justify="space-between" mt="lg" mb="sm">
          <div>
            <Text fw={650}>{day ? `${displayTradeDate(day)} ${dayjs(displayTradeDate(day)).locale('zh-cn').format('dddd')}` : '暂无买入日'} · 买入明细</Text>
            <Text size="xs" c="dimmed">{rows.length} 只入选 · {dayMetrics?.filled_count ?? 0} 只模拟成交 · {dayMetrics?.blocked_count ?? 0} 只未成交</Text>
            {data?.board_filter?.excluded_on_day_count ? <Text size="xs" c="dimmed">该日期另有 {data.board_filter.excluded_on_day_count} 只股票被当前板块设置排除。</Text> : null}
          </div>
          <Group gap="xs">
            <Button size="xs" variant="default" leftSection={<ChevronLeft size={14} />} disabled={dayIndex < 0 || dayIndex >= days.length - 1 || ledger.isFetching}
              onClick={() => setBuyDate(days[dayIndex + 1].date)}>上一个买入日</Button>
            <Button size="xs" variant="default" rightSection={<ChevronRight size={14} />} disabled={dayIndex <= 0 || ledger.isFetching}
              onClick={() => setBuyDate(days[dayIndex - 1].date)}>下一个买入日</Button>
            <Button size="xs" variant="subtle" disabled={!days.length || day === days[0].date} onClick={() => setBuyDate(null)}>最近买入日</Button>
          </Group>
        </Group>
        {ledger.isPending ? <Skeleton height={210} /> : <>
          <Group gap="lg" mb="sm">
            <Text size="sm">当日估算买入金额（含买入佣金）：<b>{formatNumber(amount, 2)} 元</b></Text>
            <Text size="xs" c="dimmed">已平仓 {dayMetrics?.closed_count ?? 0} 笔 · 持有中 {dayMetrics?.open_count ?? 0} 笔</Text>
          </Group>
          {rows.length ? <Table.ScrollContainer minWidth={980}>
            <Table verticalSpacing="sm" highlightOnHover className="trade-ledger-table">
              <Table.Thead><Table.Tr>
                <Table.Th>股票</Table.Th><Table.Th>买入原因</Table.Th><Table.Th>成交价</Table.Th><Table.Th>买入数量</Table.Th>
                <Table.Th>买入金额</Table.Th><Table.Th>预期卖出价</Table.Th><Table.Th>止损价</Table.Th><Table.Th>实际结果</Table.Th><Table.Th>详情</Table.Th>
              </Table.Tr></Table.Thead>
              <Table.Tbody>{rows.map(record => {
                const position = tradePosition(record, Number(budget), group.strategy);
                const reason = buyReason(record);
                const target = record.outcome.take_profit_price ?? Number(record.decision_snapshot['第一止盈价']);
                const stop = record.outcome.stop_price ?? Number(record.decision_snapshot['止损参考价']);
                return <Table.Tr key={record.id}>
                  <Table.Td><StockKlineHover code={record.code} name={record.name} tradeDate={day ?? asOfDate}>
                    <Text component="span" size="sm" fw={650}>{record.name}</Text></StockKlineHover><Text size="xs" c="dimmed">{record.code}</Text></Table.Td>
                  <Table.Td style={{ minWidth: 190, maxWidth: 240 }}><Text size="sm">{reason.reason}</Text><Text size="xs" c="dimmed" mt={3}>{reason.facts.slice(0, 2).join(' · ')}</Text></Table.Td>
                  <Table.Td><Text size="sm">{formatNumber(record.outcome.entry_execution?.fill_price, 2)}</Text><Text size="xs" c="dimmed">元/股</Text></Table.Td>
                  <Table.Td><Text size="sm">{position.quantity == null ? '未记录' : `${formatNumber(position.quantity, 0)} 股`}</Text>
                    <Text size="xs" c="dimmed">{position.basis === 'estimated' ? position.quantity ? '预算估算' : '预算不足整手' : position.basis === 'unfilled' ? '未成交' : position.basis === 'recorded' ? '已记录' : '设置预算后估算'}</Text></Table.Td>
                  <Table.Td><Text size="sm">{formatNumber(position.amount, 2)}</Text><Text size="xs" c="dimmed">元{position.basis === 'estimated' ? ' · 估算' : ''}</Text></Table.Td>
                  <Table.Td><Text size="sm" fw={600}>{formatNumber(target, 2)}</Text><Text size="xs" c="dimmed">元/股 · {record.outcome.take_profit_price != null ? '止盈计划' : '盘后参考'}</Text></Table.Td>
                  <Table.Td><Text size="sm">{formatNumber(stop, 2)}</Text><Text size="xs" c="dimmed">元/股</Text></Table.Td>
                  <Table.Td><Text size="sm" className={classForSigned(record.net_return_pct)} fw={600}>{record.net_return_pct != null ? formatPct(record.net_return_pct) : record.classification_label}</Text>
                    {record.exit_date ? <Text size="xs" c="dimmed">{displayTradeDate(record.exit_date)} · {record.classification_label}</Text> : null}</Table.Td>
                  <Table.Td><Button size="compact-xs" variant="light" aria-label={`查看${record.name}交易详情`} onClick={() => setDetail(record)}>查看</Button></Table.Td>
                </Table.Tr>;
              })}</Table.Tbody>
            </Table>
          </Table.ScrollContainer> : <Alert color="gray">{day ? `${displayTradeDate(day)} 没有该策略的买入记录。可用左右按钮查看有记录的买入日。` : '该策略尚无已到买入日的交易。'}</Alert>}
        </>}
        {data?.pending_count ? <Text size="xs" c="dimmed" mt="sm">另有 {data.pending_count} 条推荐等待买入日，尚未买入，不计入当日成交。</Text> : null}
        <Accordion mt="lg" variant="separated">
          <Accordion.Item value="statistics"><Accordion.Control>查看策略整体表现与条件复盘统计</Accordion.Control>
            <Accordion.Panel>
              <SimpleGrid cols={{ base: 2, sm: 4 }}><StatusTile label="整体已平仓胜率" value={formatPct(group.metrics.realized_win_rate_pct)} />
                <StatusTile label="实际盈亏比" value={formatNumber(group.metrics.payoff_ratio, 2)} /><StatusTile label="平均净收益" value={formatPct(group.metrics.expectancy_pct)} />
                <StatusTile label="目标价成交率" value={formatPct(group.metrics.target_fill_rate_pct)} /></SimpleGrid>
              <Group gap="xs" mt="sm">{Object.entries(group.classifications).map(([label, count]) => <Badge key={label} variant="outline">{label} {count}</Badge>)}</Group>
              {group.patterns.map(pattern => <Group key={pattern.condition} justify="space-between" mt="xs"><Text size="sm">{pattern.condition}</Text>
                <Text size="xs" c="dimmed">{pattern.closed_count} 笔 · 胜率 {formatPct(pattern.realized_win_rate_pct)} · 盈亏比 {formatNumber(pattern.payoff_ratio, 2)}</Text></Group>)}
              <Text size="xs" c="dimmed" mt="sm">{reviews.data?.learning_rule} 同股重叠持仓已排除 {group.overlap_skipped} 笔。</Text>
            </Accordion.Panel>
          </Accordion.Item>
        </Accordion>
      </> : null}
      <Drawer opened={Boolean(detail)} onClose={() => setDetail(null)} size="lg" position="right" closeButtonProps={{ 'aria-label': '关闭交易详情' }} title={detail ? `${detail.name} ${detail.code} · 交易详情` : '交易详情'}>
        {detail ? <Stack gap="md">
          <Text size="sm">盘后选股：{displayTradeDate(detail.report_date)} · 买入：{displayTradeDate(detail.outcome.entry_date ?? undefined)}</Text>
          <div><Text fw={650}>为什么入选</Text><Text mt={4}>{buyReason(detail).reason}</Text>{buyReason(detail).facts.map(fact => <Text size="sm" c="dimmed" key={fact}>{fact}</Text>)}</div>
          <div><Text fw={650}>买入与预期卖出</Text>
            <Text size="sm" mt={4}>成交价 {formatNumber(detail.outcome.entry_execution?.fill_price, 2)} 元/股 · {detail.outcome.entry_execution?.reason_label || '尚未成交'}</Text>
            <Text size="sm">数量 {formatNumber(tradePosition(detail, Number(budget), group?.strategy).quantity, 0)} 股 · 买入金额 {formatNumber(tradePosition(detail, Number(budget), group?.strategy).amount, 2)} 元（{tradePosition(detail, Number(budget), group?.strategy).basis === 'estimated' ? '预算估算，含买入佣金' : '记录数量或未成交'}）</Text>
            <Text size="sm">预期止盈 {formatNumber(detail.outcome.take_profit_price ?? Number(detail.decision_snapshot['第一止盈价']), 2)} 元/股 · 止损 {formatNumber(detail.outcome.stop_price ?? Number(detail.decision_snapshot['止损参考价']), 2)} 元/股</Text>
            <Text size="sm" c="dimmed">{group ? ledgerStrategyLabel(group.strategy) : ''}。买入日不能卖出，从下一交易日起检查止盈止损。</Text>
            {detail.outcome.take_profit_price == null ? <Text size="xs" c="dimmed">尚未成交时展示盘后参考价，成交后的退出价格按买卖规则确定。</Text> : null}
          </div>
          <div><Text fw={650}>实际卖出与复盘</Text>
            <Text size="sm" mt={4}>{detail.exit_date ? `${displayTradeDate(detail.exit_date)} · ${formatNumber(detail.outcome.exit_execution?.fill_price, 2)} 元/股` : '尚未卖出'} · {detail.classification_label}</Text>
            {detail.evidence.map((item, index) => <Text size="sm" mt={6} key={index}>{item.text}{item.url ? <> <a href={item.url} target="_blank" rel="noreferrer">来源</a></> : null}</Text>)}
            <Text size="xs" c="dimmed" mt="sm">{detail.news_attribution}</Text>
          </div>
          <Accordion variant="separated"><Accordion.Item value="snapshot"><Accordion.Control>查看完整选股快照与规则版本</Accordion.Control>
            <Accordion.Panel><Text size="xs" c="dimmed">{group?.strategy.version} · {group?.strategy.config_hash}</Text>
              <Table mt="sm"><Table.Tbody>{Object.entries(detail.decision_snapshot).map(([key, value]) => <Table.Tr key={key}><Table.Td>{key}</Table.Td><Table.Td>{typeof value === 'number' ? formatNumber(value, 2) : String(value)}</Table.Td></Table.Tr>)}</Table.Tbody></Table>
            </Accordion.Panel></Accordion.Item></Accordion>
        </Stack> : null}
      </Drawer>
    </Paper>
  );
}
