"""Use actual public filing release time rather than the displayed announcement date."""
from datetime import datetime, timedelta
import re


def release_time(item):
    times = []
    for key in ('display_time', 'eiTime'):
        value = str(item.get(key) or '')
        value = re.sub(r'(\d{2}:\d{2}:\d{2}):(\d+)$', r'\1.\2', value)
        try:
            times.append(datetime.fromisoformat(value))
        except ValueError:
            pass
    if times:
        return max(times), 'provider_release_timestamp'
    try:
        day = datetime.strptime(str(item.get('notice_date') or '')[:10], '%Y-%m-%d')
        return day + timedelta(days=1), 'date_only_available_next_day'
    except ValueError:
        return None, 'unknown'


def events_as_of(items, decision_day):
    cutoff = datetime.strptime(decision_day, '%Y%m%d').replace(hour=15)
    result = []
    for item in items:
        released, basis = release_time(item)
        if released is None or released > cutoff or released < cutoff - timedelta(days=7):
            continue
        title = str(item.get('title') or '')
        manager = any(word in title for word in ('实际控制人', '控股股东', '董事', '高管', '高级管理'))
        increase_plan = ('增持' in title and '计划' in title and manager
                         and not any(word in title for word in ('延期', '终止', '完成', '取消')))
        regulatory_risk = any(word in title for word in ('立案', '行政处罚', '司法冻结', '监管警示'))
        result.append({'title': title, 'released_at': released.isoformat(), 'availability_basis': basis,
                       'manager_increase_plan': increase_plan, 'regulatory_risk_notice': regulatory_risk})
    return result
