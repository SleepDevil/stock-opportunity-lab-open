"""Extract stock and industry identities from a dated CAPCO classification archive."""
from __future__ import annotations

import argparse
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re

import pandas as pd


def classification_rows(text):
    records, current = [], None
    for line in text.splitlines():
        line = line.strip()
        if (not line or line.isdigit() or line in ('代码', '简称') or line.startswith(('上市公司', '门类代码'))
                or '行业分类结果' in line):
            continue
        match = re.match(r'^(\d{6})\s+(.+?)\s+([A-S]\s+.+)$', line)
        if match:
            if current is not None:
                records.append(current)
            current = {'代码': match[1], '名称': re.sub(r'\s+', '', match[2]), 'classification': match[3]}
        elif re.match(r'^\d{6}\s', line):
            raise ValueError(f'Invalid historical industry row: {line[:6]}')
        elif current is not None:
            current['classification'] += ' ' + line
    if current is not None:
        records.append(current)
    codes = [r['代码'] for r in records]
    if len(codes) != len(set(codes)):
        raise ValueError('Duplicate stock codes in historical classification')
    for record in records:
        matches = list(re.finditer(r'\b(\d{2})\b', record['classification']))
        if not matches or not re.match(r'^[A-Z]\s', record['classification']):
            raise ValueError(f'Invalid historical industry row: {record["代码"]}')
        industry = matches[-1]
        record['行业代码'] = record['classification'][0] + industry[1]
        record['行业'] = re.sub(r'\s+', '', record['classification'][industry.end():])
        if not record['行业']:
            raise ValueError(f'Missing historical industry name: {record["代码"]}')
    return records


def load_classification_archives(directory):
    archives = {}
    for path in sorted(Path(directory).glob('classification_*.csv')):
        frame = pd.read_csv(path, dtype={'代码': str, '分类公告日期': str})
        dates = set(frame['分类公告日期'])
        if len(dates) != 1 or not frame['代码'].is_unique:
            raise ValueError(f'Invalid dated classification archive: {path}')
        day = dates.pop()
        datetime.strptime(day, '%Y%m%d')
        archives[day] = {row['代码']: row for row in frame.to_dict('records')}
    return archives


def classification_as_of(archives, day):
    dates = [date for date in archives if date < day]
    return archives[max(dates)] if dates else {}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--text', type=Path, required=True)
    parser.add_argument('--pdf', type=Path, required=True)
    parser.add_argument('--published-date', required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    datetime.strptime(args.published_date, '%Y%m%d')
    if args.output.exists():
        raise ValueError('Do not overwrite a historical universe artifact')
    records = classification_rows(args.text.read_text())
    if len(records) < 4000:
        raise ValueError('Classification archive is incomplete')
    frame = pd.DataFrame(records)
    frame['分类公告日期'] = args.published_date
    frame.to_csv(args.output, index=False)
    audit = {'source_pdf': str(args.pdf), 'pdf_sha256': hashlib.sha256(args.pdf.read_bytes()).hexdigest(),
             'parser_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
             'text_sha256': hashlib.sha256(args.text.read_bytes()).hexdigest(),
             'published_date': args.published_date, 'rows': len(frame), 'industries': int(frame['行业代码'].nunique()),
             'a_share_non_st_initial_members': int((frame['代码'].str.match(r'^(?:00|30|60|68)') &
                                                       ~frame['名称'].str.contains(r'ST|退|^[NC]')).sum()),
             'limitations': ['Classification publication establishes the initial dated pool; later delistings and name/ST changes require audit',
                             'Historical Beijing code changes remain excluded from the first mainland-only long-history experiment']}
    args.output.with_suffix('.json').write_text(json.dumps(audit, ensure_ascii=False, indent=2) + '\n')
    print(json.dumps(audit, ensure_ascii=False))


if __name__ == '__main__':
    main()
