import { useMemo, useState } from 'react';
import { Alert, Badge, Button, Drawer, Group, Paper, SegmentedControl, Skeleton, Stack, Switch, Text, TextInput } from '@mantine/core';
import { DatePickerInput } from '@mantine/dates';
import { useQuery } from '@tanstack/react-query';
import { Activity, CalendarDays, ExternalLink, Info, RefreshCw, Search, ShieldAlert } from 'lucide-react';
import { RibbonCell } from '../../components/common';
import { fetchRegulatoryAlerts } from '../../lib/api';
import { displayTradeDate, formatNumber, formatPct, todayInputValue, toTradeDate } from '../../lib/format';
import type { RegulatoryDisclosure, RegulatorySignal, RegulatoryStock } from '../../types/api';
import { isRegulatorySignalVisible, regulatoryTriggerGap } from './regulatoryAlertModel';
import './regulatoryAlerts.css';

const indexNames: Record<string, string> = { sh000002: '上证A股', sz399107: '深证A股', sz399102: '创业板综', sh000688: '科创50', bj899050: '北证50' };
const ruleNames: Record<RegulatorySignal['rule'], string> = { ordinary: '普通价格异动', severe_10: '10日严重异动', severe_30: '30日严重异动', repeated: '10日同向多次异动', turnover: '换手异常' };
const kindNames = { ordinary: '普通异动', severe: '严重异动', turnover: '换手异常', suspension: '停牌公开记录' };

function clock(value?: string) {
  return value ? value.replace('T', ' ').slice(0, 19) : '未核验';
}

function Signal({ signal, stock }: { signal: RegulatorySignal; stock: Pick<RegulatoryStock, 'price' | 'pct_change'> }) {
  const gap = regulatoryTriggerGap(signal, stock.price);
  const triggered = signal.status === 'triggered';
  return (
    <div className={`regulatory-signal ${triggered ? 'regulatory-triggered' : ''}`}>
      <Group gap={8} className="regulatory-signal-header"><Badge variant="light" color={triggered ? 'red' : 'orange'}>{triggered ? '测算触线' : '异动预警'}</Badge><Text size="xs" c="dimmed">{ruleNames[signal.rule]}</Text></Group>
      {gap != null ? <>
        <div className="regulatory-metrics">
          <div className="regulatory-metric"><div className="regulatory-caption">当前价格</div><div className={`regulatory-value ${(stock.pct_change || 0) >= 0 ? 'regulatory-rise' : 'regulatory-fall'}`}>{formatNumber(stock.price)}<small>元</small></div><div className="regulatory-secondary">今日涨跌幅 <strong>{formatPct(stock.pct_change)}</strong></div></div>
          <div className="regulatory-metric"><div className="regulatory-caption">触发异动价</div><div className="regulatory-value regulatory-target">{formatNumber(signal.trigger_price)}<small>元</small></div><div className="regulatory-secondary">当日所需{signal.direction === 'down' ? '跌幅' : '涨幅'} <strong>{formatPct(signal.required_today_pct)}</strong></div></div>
          <div className="regulatory-metric"><div className="regulatory-caption">{triggered ? (gap < 0 ? '已越过触发价' : '已达到触发价') : '距异动还差'}</div><div className="regulatory-value regulatory-distance">{formatNumber(Math.abs(gap))}<small>元</small></div><div className="regulatory-secondary">{signal.space_today_pct != null ? <>{triggered ? '越线幅度' : signal.direction === 'down' ? '当日跌幅空间' : '当日涨幅空间'} <strong>{formatNumber(Math.abs(signal.space_today_pct))}%</strong></> : '涨幅空间待核验'}</div></div>
        </div>
        <div className="regulatory-rule-line">{signal.window}日累计偏离 <strong>{formatNumber(signal.deviation, 4)}%</strong> <span>/</span>触线阈值 <strong>{formatNumber(signal.threshold, 0)}%</strong></div>
      </> : <>
        {typeof stock.price === 'number' && Number.isFinite(stock.price) && stock.price > 0 && <Text size="sm">当前价 <strong>{formatNumber(stock.price)}元</strong> · 今日涨跌幅 {formatPct(stock.pct_change)}</Text>}
        <Text size="sm" c="dimmed" mt={6}>{signal.rule === 'repeated' ? `${signal.count}次 / 阈值${signal.threshold}次` : signal.rule === 'turnover' ? `${formatNumber(signal.ratio)}倍 · 3日换手${formatNumber(signal.total_turnover)}%` : `${signal.window}交易日偏离 ${formatPct(signal.deviation)} / 阈值 ${formatPct(signal.threshold)}`}</Text>
      </>}
    </div>
  );
}

export function RegulatoryAlertsPanel({ userEmail }: { userEmail?: string }) {
  const [date, setDate] = useState(todayInputValue());
  const [view, setView] = useState('severe');
  const [search, setSearch] = useState('');
  const [watchOnly, setWatchOnly] = useState(false);
  const [selected, setSelected] = useState<RegulatoryStock | null>(null);
  const [showRules, setShowRules] = useState(false);
  const [visibleCount, setVisibleCount] = useState(30);
  const [refreshVersion, setRefreshVersion] = useState(0);
  const query = useQuery({
    queryKey: ['regulatory-alerts', date, userEmail, refreshVersion],
    queryFn: () => fetchRegulatoryAlerts({ date: toTradeDate(date), user_email: userEmail || undefined, refresh: refreshVersion > 0 }),
    staleTime: 60_000,
    retry: 1,
    enabled: Boolean(date)
  });
  const report = query.data;
  const matches = (row: { code: string; name: string }) => `${row.code} ${row.name}`.toLowerCase().includes(search.trim().toLowerCase());
  const stocks = useMemo(() => (report?.items || []).filter((row) => matches(row) && (!watchOnly || row.is_watchlist)), [report, search, watchOnly]);
  const watchCodes = new Set((report?.items || []).filter((row) => row.is_watchlist).map((row) => row.code));
  const disclosures = (report?.disclosures || []).filter((row) => matches(row) && (!watchOnly || watchCodes.has(row.code)));
  const rows = stocks.filter((row) => row.signals.some((signal) => isRegulatorySignalVisible(signal, view)));
  const seriousDisclosures = disclosures.filter((row) => row.kind === 'severe');
  const missingStocks = stocks.filter((row) => row.data_status === 'insufficient' || row.data_status === 'unsupported' || row.data_status === 'excluded');
  const count = view === 'disclosures' ? disclosures.length : rows.length;
  function showStock(row: RegulatoryStock) { setSelected(row); }
  function renderDisclosure(row: RegulatoryDisclosure, index: number) {
    return (
      <div className="regulatory-disclosure" key={`${row.code}-${row.trade_date}-${index}`}>
        <div><Text fw={650}>{row.name}</Text><Text size="xs" c="dimmed">{row.code} · {row.asset_type === 'convertible_bond' ? '可转债' : row.asset_type === 'stock' ? '股票' : '其他资产'}</Text></div>
        <div><Badge color={row.kind === 'severe' ? 'red' : 'blue'} variant="light">{kindNames[row.kind]}</Badge><Text size="xs" c="dimmed" mt={4}>异动结束日 {displayTradeDate(row.trade_date)}</Text></div>
        <Text size="sm">{row.reason}</Text>
        <Button component="a" href={row.source_url} target="_blank" rel="noreferrer" variant="subtle" size="xs" rightSection={<ExternalLink size={13} />}>查看收录来源</Button>
      </div>
    );
  }
  return (
    <Paper withBorder className="opportunity-board regulatory-panel">
      <Group justify="space-between" align="flex-start" mb="md">
        <div><Group gap={8}><Activity size={20} /><Text size="lg" fw={650}>异动提醒</Text><Badge color="teal" variant="light">14:30 盘中播报</Badge></Group><Text size="sm" c="dimmed" mt={5}>看清当前价、触发异动价与剩余空间，核对规则和公开记录。</Text></div>
        <Group gap={8}><Button variant="subtle" size="sm" leftSection={<Info size={16} />} onClick={() => setShowRules(true)}>规则与数据口径</Button><Button size="sm" variant="light" leftSection={<RefreshCw size={15} />} loading={query.isFetching} onClick={() => setRefreshVersion((v) => v + 1)}>刷新</Button></Group>
      </Group>
      <div className="market-ribbon regulatory-ribbon">
        <RibbonCell label="观察交易日" value={displayTradeDate(toTradeDate(date))} detail={report?.phase === 'closing' ? '收盘阶段报价' : report?.phase === 'historical' ? '历史公开记录' : '盘中异动测算'} />
        <RibbonCell label="价格测算覆盖" value={report ? `${report.evaluated_count} / ${report.candidate_count} 只` : '读取中'} detail="近期公开异动股票与自选" />
        <RibbonCell label="公开收录记录" value={report ? `${report.disclosures.length} 条` : '读取中'} detail={report?.disclosures_complete ? '东财已收录记录已同步' : '收录数据待更新'} />
        <RibbonCell label="数据状态" value={query.isFetching ? '更新中' : report?.data_status === 'complete' ? '测算完成' : report?.data_status === 'partial' ? '部分可核验' : '待核验'} detail={report ? `${report.failed_count} 只数据不足` : '等待有效行情'} tone={report?.data_status === 'complete' ? 'good' : undefined} />
      </div>
      <Group justify="space-between" mt="md" mb="md" className="regulatory-controls">
        <SegmentedControl value={view} onChange={(v) => { setView(v); setVisibleCount(30); }} data={[{ value: 'severe', label: '严重异动' }, { value: 'warning', label: '偏离值预警' }, { value: 'disclosures', label: '公开披露与停牌' }]} />
        <Group gap={8}><DatePickerInput value={date} onChange={(v) => { if (v) { setDate(v); setVisibleCount(30); } }} minDate="2026-07-06" maxDate={todayInputValue()} valueFormat="YYYY-MM-DD" leftSection={<CalendarDays size={15} />} aria-label="观察交易日" size="sm" /><TextInput value={search} onChange={(event) => setSearch(event.currentTarget.value)} placeholder="代码 / 名称" leftSection={<Search size={15} />} aria-label="搜索异动股票" size="sm" /><Switch checked={watchOnly} disabled={!userEmail} onChange={(event) => setWatchOnly(event.currentTarget.checked)} label="只看自选" /></Group>
      </Group>
      {query.isPending && <Stack gap="sm"><Skeleton h={74} /><Skeleton h={74} /><Skeleton h={74} /></Stack>}
      {query.isError && <Alert color="red" title="异动数据读取失败" icon={<ShieldAlert size={17} />}>{query.error instanceof Error ? query.error.message : '请稍后刷新'}。数据未核验时不会显示为零异动。</Alert>}
      {report && <>
        <Text size="xs" c="dimmed" mb="sm">{report.quote_source} · 收录来源：{report.disclosure_source} · 获取时间 {clock(report.generated_at)}</Text>
        {view === 'disclosures' ? disclosures.slice(0, visibleCount).map(renderDisclosure) : rows.slice(0, visibleCount).map((row) => (
          <div className="regulatory-stock" key={row.code}>
            <div className="regulatory-stock-name"><Group gap={6}><Text component="a" href={`/stock?symbol=${row.code}`} fw={650}>{row.name}</Text>{row.is_watchlist && <Badge color="teal" size="xs" variant="light">自选</Badge>}</Group><Text size="xs" c="dimmed" mt={6}>{row.code} · {row.policy?.board}</Text><Button variant="subtle" size="compact-xs" mt={10} onClick={() => showStock(row)}>核对证据</Button></div>
            <div className="regulatory-stock-signals">{row.signals.filter((signal) => isRegulatorySignalVisible(signal, view)).map((signal) => <Signal key={`${signal.rule}-${signal.direction}`} signal={signal} stock={row} />)}</div>
          </div>
        ))}
        {count > visibleCount && <Button variant="subtle" fullWidth mt="sm" onClick={() => setVisibleCount((v) => v + 30)}>继续查看 · 共 {count} 条</Button>}
        {count === 0 && <div className="regulatory-empty"><Text fw={600}>{report.data_status === 'unavailable' ? '有效数据尚未就绪' : view === 'disclosures' ? '当前筛选下暂无已收录记录' : '已核验范围内暂无符合当前筛选的测算信号'}</Text><Text size="sm" c="dimmed" mt={4}>缺失行情、未知重置日期和未披露信息均保留为待核验状态。</Text></div>}
        {view === 'severe' && seriousDisclosures.length > 0 && <><Text fw={600} size="sm" mt="lg" mb="sm">近期严重异动公开记录 · 与测算结果分别展示</Text>{seriousDisclosures.slice(0, 8).map(renderDisclosure)}</>}
        {missingStocks.length > 0 && <Paper className="regulatory-missing" mt="md" p="sm"><Text size="sm" fw={600}>待核验标的 {missingStocks.length} 只</Text><Group gap={6} mt={7}>{missingStocks.slice(0, 12).map((row) => <Button size="compact-xs" variant="subtle" color="gray" key={row.code} onClick={() => showStock(row)}>{row.name} · {row.code}</Button>)}</Group><Text size="xs" c="dimmed" mt={5}>点击查看缺失原因；未用旧行情或替代指数补齐。</Text></Paper>}
        <Stack gap={4} mt="md">{report.notices.map((notice) => <Text key={notice} size="xs" c="dimmed">{notice}</Text>)}</Stack>
      </>}
      <Drawer opened={Boolean(selected)} onClose={() => setSelected(null)} title={`${selected?.name || ''} · 异动证据`} position="right" size="md">
        {selected && <Stack>
          <Badge variant="light" color={selected.data_status === 'complete' ? 'teal' : 'orange'}>{selected.data_status === 'complete' ? '价格资料已核验' : '存在待核验资料'}</Badge>
          {selected.message && <Alert color="orange">{selected.message}</Alert>}
          <Text size="sm">{selected.code} · {selected.policy?.board} · {selected.policy ? indexNames[selected.policy.index] : '规则不适用'}</Text>
          <Text size="sm">个股行情时间：{clock(selected.updated_at)}</Text>
          <Text size="sm">基准行情时间：{clock(selected.benchmark_updated_at)}</Text>
          <Text size="sm">普通指标公布日：{selected.ordinary_reset_date ? displayTradeDate(selected.ordinary_reset_date) : '未有已验证的公布日期'}</Text>
          <Text size="sm">严重指标公布日：{selected.severe_reset_date ? displayTradeDate(selected.severe_reset_date) : '未有已验证的公布日期'}</Text>
          {selected.signals.map((signal) => <Signal key={`${signal.rule}-${signal.direction}`} signal={signal} stock={selected} />)}
          {selected.policy && <Button component="a" href={selected.policy.source_url} target="_blank" rel="noreferrer" variant="light" rightSection={<ExternalLink size={14} />}>查阅适用交易所规则</Button>}
          <Text size="xs" c="dimmed">触发价按基准指数当前点位测算，并按一分钱取整、核对涨跌停范围。累计偏离为复权个股区间收益减同日期基准区间收益；缺失公布日时不猜测重置。</Text>
        </Stack>}
      </Drawer>
      <Drawer opened={showRules} onClose={() => setShowRules(false)} title="异动提醒 · 规则与数据口径" position="right" size="lg">
        <Stack><Alert color="teal" icon={<Info size={16} />}>当前规则自2026年7月6日起适用。严重异动测算、交易所公开记录、重点监控和停牌是不同状态。</Alert><Text size="sm">普通价格异动：沪深主板3日±20%，创业板与科创板3日±30%，北交所3日±40%。主板 ST 股票按现行规则适用±20%。</Text><Text size="sm">严重价格异动：沪深股票10日+100%/-50%、30日+200%/-70%；北交所10日+150%/-60%、30日+300%/-75%。主板10日4次同向普通价格异动，创业板、科创板和北交所为3次。</Text><Text size="sm">累计偏离值使用区间收益差，避免每天简单相加。股票与其对应基准使用相同交易日；股票价格调整、原始行情时间及收盘阶段均需核验。</Text><Text size="sm">主板换手异常还有3日日均换手对比此前5日日均≥30倍且3日累计≥20%的规则；当前展示已收录换手异常，缺少完整逐日换手时不推算。</Text><Text size="sm">页面完整读取东财已收录的全市场公开异动，价格测算覆盖近期公开异动股票及自选，并显示实际覆盖数。源表完整不代表当日交易所披露已全部完成。</Text><Text size="sm">截图中的可转债有独立规则和基准，仅展示其公开记录。新股无涨跌幅限制期、退市整理、缺失交易日或重置依据不足时停止相关价格测算。</Text><Text size="sm">14:30 盘中单独发送异动预警卡片（收盘前 30 分钟便于决策），仅展示当日严重价格异动、多次同向形成的严重异动，以及触发价处于当日涨跌停范围内的未触发预警；不受个人自选限制。单次普通价格及换手异动只在详情展示。重点监控和停牌须有公开公告确认，不能由价格测算推断。</Text><Group><Button component="a" href="https://www.sse.com.cn/disclosure/diclosure/public/" target="_blank" rel="noreferrer" variant="light">上交所公开信息</Button><Button component="a" href="https://www.szse.cn/disclosure/deal/public/" target="_blank" rel="noreferrer" variant="light">深交所公开信息</Button><Button component="a" href="https://www.bse.cn/jygl_list/200028217.html" target="_blank" rel="noreferrer" variant="light">北交所规则</Button></Group></Stack>
      </Drawer>
    </Paper>
  );
}
