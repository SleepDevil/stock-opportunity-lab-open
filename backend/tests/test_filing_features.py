import importlib
from pathlib import Path


def test_filing_release_timestamp_precedes_displayed_date_and_excludes_after_close(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / 'scripts'))
    module = importlib.import_module('filing_features')
    item = {'notice_date': '2026-07-24 00:00:00', 'display_time': '2026-07-23 20:48:10:724',
            'eiTime': '2026-07-23 20:48:46:000', 'title': '关于实际控制人增持股份计划的公告'}
    assert not module.events_as_of([item], '20260723')
    known = module.events_as_of([item], '20260724')
    assert known[0]['released_at'].startswith('2026-07-23T20:48:46')
    assert known[0]['manager_increase_plan']


def test_date_only_and_unknown_publications_are_conservative(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / 'scripts'))
    module = importlib.import_module('filing_features')
    item = {'notice_date': '2026-07-23', 'title': '董事增持计划终止公告'}
    assert not module.events_as_of([item, {'title': '没有日期的消息'}], '20260723')
    known = module.events_as_of([item], '20260724')
    assert not known[0]['manager_increase_plan']
    assert known[0]['availability_basis'] == 'date_only_available_next_day'


def test_historical_screen_does_not_use_news_published_after_close():
    from app.services.news_theme import sources_as_of
    items = [{'published_at': '2026-07-23 14:00:00', 'title': '已知消息'},
             {'published_at': '2026-07-23 20:00:00', 'title': '后来的消息'}]
    known = sources_as_of(items, '20260723', before_time='15:00')
    assert [r['title'] for r in known] == ['已知消息']
