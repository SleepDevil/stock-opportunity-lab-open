import { useEffect, useMemo } from 'react';
import { DatePickerInput, type DatePickerInputProps } from '@mantine/dates';
import { useQuery } from '@tanstack/react-query';
import { CalendarDays } from 'lucide-react';
import dayjs from 'dayjs';

import { fetchTradingCalendar } from '../lib/api';
import { previousTradingDate, validTradingDates } from '../lib/tradingDates';

export function useTradingCalendar() {
  return useQuery({ queryKey: ['trading-calendar'], queryFn: fetchTradingCalendar, staleTime: 60 * 60_000, retry: false });
}

export function TradingDatePicker({ value, onChange, ...props }: Omit<DatePickerInputProps, 'value' | 'onChange'> & {
  value: string | null;
  onChange: (value: string | null) => void;
}) {
  const calendar = useTradingCalendar();
  const dates = useMemo(() => validTradingDates(calendar.data?.dates ?? [], calendar.data?.today ?? ''), [calendar.data]);
  const allowed = useMemo(() => new Set(dates), [dates]);
  const selected = value && allowed.has(value) ? value : null;
  useEffect(() => {
    if (dates.length && value && !dates.includes(value)) onChange(previousTradingDate(value, dates));
  }, [dates, value, onChange]);

  return <DatePickerInput {...props} value={selected} onChange={onChange} valueFormat="YYYY-MM-DD"
    locale="zh-cn" firstDayOfWeek={1} weekdayFormat="ddd" dropdownType="popover" allowDeselect={false}
    minDate={dates.at(-1)} maxDate={dates[0] ?? calendar.data?.today}
    excludeDate={(date) => !allowed.has(date) || Boolean(props.excludeDate?.(date))}
    getDayAriaLabel={(date) => dayjs(date).format('YYYY-MM-DD dddd')}
    inputWrapperOrder={['label', 'input', 'description', 'error']}
    leftSection={props.leftSection ?? <CalendarDays size={14} />}
    disabled={props.disabled || calendar.isPending || !dates.length}
    placeholder={calendar.isPending ? '正在读取交易日历...' : props.placeholder ?? '选择交易日'}
    error={calendar.isError ? '交易日历加载失败，请刷新页面重试。' : props.error} />;
}
