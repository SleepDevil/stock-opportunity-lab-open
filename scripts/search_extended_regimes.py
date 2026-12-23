"""Give causal strategy routing a longer warmup using a published historical universe."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re

import joblib
import pandas as pd

import search_strategy_goal as research
import search_market_events as events
import search_adaptive_strategy as adaptive
import search_market_sentiment as sentiment
import search_rebound_phases as phases
import quality_rebound_features as quality
import parse_industry_archive as industry
from app.services import recommendation_trade_execution as execution


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--universe', type=Path, required=True)
    parser.add_argument('--history-dir', type=Path, required=True)
    parser.add_argument('--history-manifest', type=Path, required=True)
    parser.add_argument('--fundamentals', type=Path, required=True)
    parser.add_argument('--industry-archives', type=Path, required=True)
    parser.add_argument('--output-dir', type=Path, required=True)
    args = parser.parse_args()
    if args.output_dir.exists():
        raise ValueError('A fresh output directory is required')
    manifest = json.loads(args.history_manifest.read_text())
    if manifest['universe_sha256'] != hashlib.sha256(args.universe.read_bytes()).hexdigest():
        raise ValueError('History was fetched for a different historical universe')
    for record in manifest['results']:
        if record['status'] != 'ok':
            continue
        paths = list(args.history_dir.glob(f'{record["code"]}_*.csv')) if record['code'] != 'INDEX' else list(args.history_dir.glob('index_*.csv'))
        if len(paths) != 1 or hashlib.sha256(paths[0].read_bytes()).hexdigest() != record['sha256']:
            raise ValueError(f'Historical input changed after retrieval: {record["code"]}')
    research.WINDOWS = {**research.WINDOWS, 'train': ('20250421', '20260731', '20260731')}
    args.output_dir.mkdir(parents=True)
    modules = (research, events, adaptive, sentiment, phases, quality, industry, execution)
    sources = (Path(__file__), *[Path(module.__file__) for module in modules])
    inputs = (args.universe, args.history_manifest,
              *sorted(args.fundamentals.glob('*_vintage_members.csv')),
              *sorted(args.industry_archives.glob('classification_*.csv')))
    protocol = {'windows': research.WINDOWS, 'initial_universe_publication': '2025-04-18',
                'families': adaptive.FAMILIES, 'state_families': adaptive.STATE_FAMILIES,
                'expert_levels': adaptive.EXPERT_LEVELS, 'purge_sessions': research.MATURITY,
                'selection_validation': 'Previously observed selection dates; longer training only, original final holdout unopened',
                'source_hashes': {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in sources},
                'input_hashes': {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in inputs},
                'truncated_histories': [r for r in manifest['results'] if r.get('last', '') < '2026-11-06'],
                'limitations': ['Initial dated pool excludes subsequent IPOs and Beijing code changes; keeps later truncated histories',
                               'Name/ST/delisting changes between archived classification publications still require selected-trade audit',
                               'Financial features have no earlier value when the older statement vintage is unavailable',
                               'Historical dated names and price-derived themes are not a historical news archive']}
    (args.output_dir / 'extended_protocol_pre_evaluation.json').write_text(json.dumps(protocol, ensure_ascii=False, indent=2) + '\n')
    for source in sources:
        (args.output_dir / source.name).write_text(source.read_text())
    print('Building longer historical event data', flush=True)
    dataset = list(events.build_market_dataset(args.universe, args.history_dir))
    print(json.dumps(dataset[-1], ensure_ascii=False), flush=True)
    universe = pd.read_csv(args.universe, dtype={'代码': str})
    additions = phases.build_phase_samples(dataset, quality.financial_records(args.fundamentals), universe,
                                          industry.load_classification_archives(args.industry_archives))
    dataset[0] = adaptive.merge_samples(dataset[0], additions)
    sentiment.attach_sentiment(dataset[0], sentiment.daily_speculation(dataset[2], dict(zip(universe['代码'], universe['名称']))))
    # Classification dates permit only names and statuses already publicly archived.
    archives = industry.load_classification_archives(args.industry_archives)
    for sample in dataset[0]:
        snapshot = industry.classification_as_of(archives, sample['report_date'])
        record = snapshot.get(sample['symbol'])
        if record:
            sample['name'] = record['名称']
            sample['raw']['classification_publication'] = record['分类公告日期']
            if re.search(r'ST|退|^[NC]', record['名称']):
                sample['features']['liquid'] = False
                sample['raw']['entry_excluded'] = 'Archived name/status excluded at the signal date'
        else:
            sample['features']['liquid'] = False
            sample['raw']['entry_excluded'] = 'Absent from the latest already-published industry archive'
    dataset[-1] = {**dataset[-1], 'quality_phase_candidates': len(additions), 'samples_with_quality': len(dataset[0])}
    cache_sources = {str(Path(m.__file__)): hashlib.sha256(Path(m.__file__).read_bytes()).hexdigest() for m in modules}
    joblib.dump({'dataset': tuple(dataset), 'sources': cache_sources}, args.output_dir / 'dataset_extended.joblib', compress=3)
    print('Dataset saved; evaluating chronological strategy routes', flush=True)
    result = adaptive.run(tuple(dataset), args.output_dir)
    print(json.dumps({key: result[key] for key in ('status', 'experiment_count', 'selection_passed_count', 'holdout_opened')}), flush=True)


if __name__ == '__main__':
    main()
