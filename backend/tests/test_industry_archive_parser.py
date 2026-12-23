import importlib.util
from pathlib import Path

import pytest


@pytest.fixture
def archive(monkeypatch):
    scripts = Path(__file__).resolve().parents[2] / 'scripts'
    monkeypatch.syspath_prepend(str(scripts))
    spec = importlib.util.spec_from_file_location('industry_archive', scripts / 'parse_industry_archive.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_classification_keeps_dated_stock_name_and_wrapped_industry(archive):
    text = '''2024年下半年上市公司行业分类结果
上市公司代码 上市公司简称 门类代码 门类简称 次类代码 次类简称 大类代码 大类简称
000001 平安银行 J 金融业 66 货币金融服务
000004 国华网安 I 信息传输、软件和信息技
术服务业 65 软件和信息技术服务业
1
上市公司代码 上市公司简称 门类代码 门类简称 次类代码 次类简称 大类代码 大类简称
000040 *ST旭蓝 D 电力、热力、燃气及水生
产和供应业 44 电力、热力生产和供应业
'''
    rows = archive.classification_rows(text)
    assert rows[1]['代码'] == '000004' and rows[1]['行业代码'] == 'I65'
    assert rows[1]['行业'] == '软件和信息技术服务业'
    assert rows[2]['名称'] == '*ST旭蓝'
    assert len(rows) == 3


def test_invalid_or_duplicate_classification_fails_instead_of_silently_dropping(archive):
    with pytest.raises(ValueError, match='Duplicate'):
        archive.classification_rows('000001 银行 J 金融业 66 金融\n000001 银行 J 金融业 66 金融')
    with pytest.raises(ValueError, match='Invalid'):
        archive.classification_rows('000001 银行 无行业代码')


def test_padded_stock_names_and_split_page_headers_do_not_pollute_the_industry(archive):
    text = '''000012 南 玻A C 制造业 CF 金属、非金属 30 非金属矿物制品业
上市公司
代码
上市公司
简称
门类代码 门类简称 次类代码 次类简称 大类代码 大类简称
000016 深康佳A C 制造业 CH 电气、电子及通讯 39 计算机、通信和其他电子设备
制造业
'''
    rows = archive.classification_rows(text)
    assert rows[0]['名称'] == '南玻A' and rows[0]['行业'] == '非金属矿物制品业'
    assert rows[1]['行业'] == '计算机、通信和其他电子设备制造业'


def test_archive_selection_never_uses_future_classification_or_fills_missing_members(archive):
    early = {'600001': {'行业代码': 'C38'}}
    later = {'600002': {'行业代码': 'C39'}}
    archives = {'20250418': early, '20260930': later}
    assert archive.classification_as_of(archives, '20250418') == {}
    assert archive.classification_as_of(archives, '20260604') == early
    assert archive.classification_as_of(archives, '20260930') == early
    assert archive.classification_as_of(archives, '20261001') == later
    assert '600001' not in archive.classification_as_of(archives, '20261001')
