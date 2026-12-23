import { useEffect, useMemo, useState } from 'react';
import { Badge, Button, Group, Popover, SimpleGrid, Text } from '@mantine/core';
import { TradingDatePicker, useTradingCalendar } from './TradingDatePicker';
import { previousTradingDate, validTradingDates } from '../lib/tradingDates';
import { CalendarDays } from 'lucide-react';

import {
  completeInputDateRange,
  formatInputDateRange,
  makeSingleInputDateRange,
  makeStockAnalysisDateRangePresets,
  normalizeInputDateRange,
  type InputDateRange,
  type InputDateRangePreset
} from '../lib/dateRange';
import { todayInputValue } from '../lib/format';

function sameRange(a: InputDateRange, b: InputDateRange): boolean {
  const [aStart, aEnd] = normalizeInputDateRange(a);
  const [bStart, bEnd] = normalizeInputDateRange(b);
  return aStart === bStart && aEnd === bEnd;
}

export function DayRangePicker({
  label = '日期区间',
  value,
  onChange,
  today = todayInputValue(),
  presets,
  className
}: {
  label?: string;
  value: InputDateRange;
  onChange: (value: InputDateRange) => void;
  today?: string;
  presets?: InputDateRangePreset[];
  className?: string;
}) {
  const normalizedValue = useMemo(
    () => normalizeInputDateRange(value),
    [value[0], value[1]]
  );
  const presetOptions = useMemo(() => presets ?? makeStockAnalysisDateRangePresets(today), [presets, today]);
  const [opened, setOpened] = useState(false);
  const [draftRange, setDraftRange] = useState<InputDateRange>(normalizedValue);
  const calendar = useTradingCalendar();
  const tradeDates = useMemo(() => validTradingDates(calendar.data?.dates ?? [], calendar.data?.today ?? today), [calendar.data, today]);

  useEffect(() => {
    if (!tradeDates.length || opened) return;
    const completed = completeInputDateRange(normalizedValue, today);
    const next: InputDateRange = [previousTradingDate(completed[0] ?? today, tradeDates), previousTradingDate(completed[1] ?? today, tradeDates)];
    if (!sameRange(next, normalizedValue)) onChange(next);
  }, [tradeDates, normalizedValue, opened, today, onChange]);

  useEffect(() => {
    if (!opened) {
      setDraftRange(normalizedValue);
    }
  }, [normalizedValue, opened, today]);

  function updateDraft(next: InputDateRange) {
    const normalizedNext = normalizeInputDateRange(next);
    setDraftRange(normalizedNext);
  }

  function applyRange(next: InputDateRange) {
    const complete = completeInputDateRange(next, today);
    const completed: InputDateRange = [previousTradingDate(complete[0] ?? today, tradeDates), previousTradingDate(complete[1] ?? today, tradeDates)];
    onChange(completed);
    setDraftRange(completed);
    setOpened(false);
  }

  function resetDraftAndClose() {
    setDraftRange(normalizedValue);
    setOpened(false);
  }

  const activeLabel = formatInputDateRange(normalizedValue);
  const draftLabel = formatInputDateRange(completeInputDateRange(draftRange, today));

  return (
    <Popover
      opened={opened}
      onChange={setOpened}
      position="bottom-start"
      width={820}
      radius="md"
      shadow="xl"
      offset={8}
      withinPortal
      trapFocus
    >
      <Popover.Target>
        <button
          type="button"
          className={`day-range-trigger ${className ?? ''}`}
          disabled={!tradeDates.length}
          aria-label={`${label}: ${activeLabel}`}
          onClick={() => setOpened((current) => !current)}
        >
          <span className="day-range-trigger-label">{label}</span>
          <span className="day-range-trigger-value">
            <CalendarDays size={15} />
            {activeLabel}
          </span>
        </button>
      </Popover.Target>
      <Popover.Dropdown className="day-range-popover">
        <div className="day-range-panel">
          <div className="day-range-presets">
            {presetOptions.map((preset) => (
              <button
                key={preset.label}
                type="button"
                className={sameRange(draftRange, preset.range) ? 'active' : ''}
                onClick={() => updateDraft(preset.range)}
              >
                <span>{preset.label}</span>
                {preset.recommended ? <em>推荐</em> : null}
              </button>
            ))}
          </div>
          <div className="day-range-calendar-shell">
            <Group justify="space-between" mb="xs" align="center">
              <div>
                <Text size="sm" fw={650}>天级范围</Text>
                <Text size="xs" c="dimmed">{draftLabel}</Text>
              </div>
              <Badge variant="light" color="blue">天级</Badge>
            </Group>
            <SimpleGrid cols={2} spacing="sm">
              <TradingDatePicker label="开始交易日" value={draftRange[0]}
                onChange={(date) => updateDraft([date, draftRange[1]])} />
              <TradingDatePicker label="结束交易日" value={draftRange[1]}
                onChange={(date) => updateDraft([draftRange[0], date])} />
            </SimpleGrid>
            <Group justify="space-between" mt="md">
              <Button variant="subtle" color="blue" onClick={() => updateDraft(makeSingleInputDateRange(today))}>
                最近交易日
              </Button>
              <Group gap="xs">
                <Button variant="default" onClick={resetDraftAndClose}>
                  取消
                </Button>
                <Button disabled={!tradeDates.length} onClick={() => applyRange(draftRange)}>
                  确定
                </Button>
              </Group>
            </Group>
          </div>
        </div>
      </Popover.Dropdown>
    </Popover>
  );
}
