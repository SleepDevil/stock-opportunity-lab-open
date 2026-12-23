export function validTradingDates(dates: string[], today: string): string[] {
  return [...new Set(dates)].filter((value) => {
    if (!/^\d{4}-\d{2}-\d{2}$/.test(value) || value > today) return false;
    const day = new Date(`${value}T12:00:00Z`).getUTCDay();
    return day >= 1 && day <= 5;
  }).sort().reverse();
}

export function previousTradingDate(value: string, dates: string[]): string | null {
  return dates.find((date) => date <= value) ?? dates[0] ?? null;
}
