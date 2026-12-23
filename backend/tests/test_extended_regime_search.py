import argparse
import hashlib
import importlib.util
import json
from pathlib import Path

import pytest


@pytest.fixture
def extended(monkeypatch):
    scripts = Path(__file__).resolve().parents[2] / 'scripts'
    monkeypatch.syspath_prepend(str(scripts))
    spec = importlib.util.spec_from_file_location('extended_regimes', scripts / 'search_extended_regimes.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def inputs(tmp_path):
    universe = tmp_path / 'universe_20250418.csv'
    universe.write_text('代码,名称\n600000,旧名称\n')
    history = tmp_path / 'history'
    history.mkdir()
    manifest = tmp_path / 'manifest.json'
    manifest.write_text(json.dumps({'universe_sha256': hashlib.sha256(universe.read_bytes()).hexdigest(), 'results': []}))
    return argparse.Namespace(universe=universe, history_dir=history, history_manifest=manifest,
                              fundamentals=tmp_path, industry_archives=tmp_path, output_dir=tmp_path / 'run')


def test_extended_input_checksum_is_checked_before_replay(extended, tmp_path, monkeypatch):
    args = inputs(tmp_path)
    path = args.history_dir / '600000_20250101_20261106_none.csv'
    path.write_text('changed data')
    manifest = json.loads(args.history_manifest.read_text())
    manifest['results'] = [{'code': '600000', 'status': 'ok', 'sha256': '0' * 64}]
    args.history_manifest.write_text(json.dumps(manifest))
    monkeypatch.setattr(extended.argparse.ArgumentParser, 'parse_args', lambda *unused: args)
    with pytest.raises(ValueError, match='input changed'):
        extended.main()
    assert not args.output_dir.exists()


def test_extended_run_saves_protocol_before_outcomes_and_preserves_holdout(extended, tmp_path, monkeypatch):
    args = inputs(tmp_path)
    sample = {'id': '20260604:600000', 'report_date': '20260604', 'symbol': '600000', 'name': '旧名称',
              'features': {'events': {}, 'liquid': True}, 'raw': {}}
    monkeypatch.setattr(extended.argparse.ArgumentParser, 'parse_args', lambda *unused: args)
    monkeypatch.setattr(extended.research, 'WINDOWS', dict(extended.research.WINDOWS))
    original_holdout = extended.research.WINDOWS['holdout']
    monkeypatch.setattr(extended.events, 'build_market_dataset', lambda *unused: ([sample], {}, {}, [], {}))
    monkeypatch.setattr(extended.quality, 'financial_records', lambda *unused: {})
    monkeypatch.setattr(extended.phases, 'build_phase_samples', lambda *unused: [])
    monkeypatch.setattr(extended.sentiment, 'daily_speculation', lambda *unused: {})
    archives = {'20250418': {'600000': {'名称': '当时名称', '分类公告日期': '20250418'}},
                '20260930': {'600000': {'名称': '*ST未来名称', '分类公告日期': '20260930'}}}
    monkeypatch.setattr(extended.industry, 'load_classification_archives', lambda *unused: archives)
    def replay(dataset, output):
        protocol = json.loads((output / 'extended_protocol_pre_evaluation.json').read_text())
        assert protocol['windows']['holdout'] == list(original_holdout)
        assert protocol['windows']['train'][0] == '20250421'
        assert dataset[0][0]['name'] == '当时名称'
        assert dataset[0][0]['features']['liquid'] is True
        return {'status': 'continue_research', 'experiment_count': 0,
                'selection_passed_count': 0, 'holdout_opened': False}
    monkeypatch.setattr(extended.adaptive, 'run', replay)
    extended.main()
    assert (args.output_dir / 'dataset_extended.joblib').exists()
