#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
data_XXX.js  ->  data_bin/XXX/  (모바일에서 빠르게 열리도록 잘게 나눈 이진 데이터)

사용법 (C:\\gmh_insar 에서):
    python 05_export_bin.py data_PUS_v3.js
    python 05_export_bin.py data_PUS_v3.js --out data_bin --ref-note "청사 A+B 기준"

만드는 것 (모두 gzip 압축):
    data_bin/PUS/meta.json              날짜, 격자 크기, 기간 목록, 구역(타일) 표 등
    data_bin/PUS/cells.bin.gz           lat(Int32 x1e6) lon(Int32 x1e6) v(Int16 x10) tc(Uint8)
    data_bin/PUS/vel_p5.bin.gz ...      기간별 속도(Int16 x10)  최근 5/3/2/1년
    data_bin/PUS/ts/t0.bin.gz ...       구역(약 1km)별 누적변위 시계열(Int16 mm, 결측 -32768)

기존 data_XXX.js 는 수정하지 않는다. git 명령은 실행하지 않는다.
"""
import argparse, datetime, gzip, json, math, os, re, sys
import numpy as np

MISSING = -32768
TILE_DEG = 0.01          # 약 1.1km 구역


def load_js(path):
    txt = open(path, encoding='utf-8').read()
    m = re.search(r"KAC_DATA\[['\"][^'\"]+['\"]\]\s*=\s*", txt)
    if not m:
        raise SystemExit('KAC_DATA[...] = {...} 형식이 아닙니다: ' + path)
    obj, _ = json.JSONDecoder().raw_decode(txt, m.end())
    return obj


def date_to_years(d):
    """웹페이지의 dateToYears 와 같은 계산 (일 단위, 일 정보 없으면 15일)."""
    p = str(d).split('.')
    y = int(p[0]); mo = int(p[1]) if len(p) > 1 and p[1] else 1; dd = int(p[2]) if len(p) > 2 and p[2] else 15
    days = (datetime.date(y, mo, dd) - datetime.date(y, 1, 1)).days
    return y + days / 365.25


def gz_write(path, arr_or_bytes):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    b = arr_or_bytes if isinstance(arr_or_bytes, (bytes, bytearray)) else arr_or_bytes.tobytes()
    with open(path, 'wb') as f:
        f.write(gzip.compress(b, 9, mtime=0))
    return len(b), os.path.getsize(path)


def slopes(TS, xy, si, ei):
    """각 셀의 직선 회귀 기울기(mm/yr). 결측(NaN)은 건너뜀. 점이 2개 미만이면 0."""
    Y = TS[:, si:ei + 1]
    x = xy[si:ei + 1].astype(np.float64)
    ok = ~np.isnan(Y)
    cnt = ok.sum(1).astype(np.float64)
    Yz = np.where(ok, Y, 0.0).astype(np.float64)
    sx = ok @ x
    sx2 = ok @ (x * x)
    sy = Yz.sum(1)
    sxy = Yz @ x
    den = cnt * sx2 - sx * sx
    with np.errstate(divide='ignore', invalid='ignore'):
        v = (cnt * sxy - sx * sy) / den
    v[(cnt < 2) | (den == 0)] = 0.0
    return v


def q10(a):
    """mm/yr -> Int16 (0.1 mm/yr 단위)"""
    return np.clip(np.rint(np.asarray(a, dtype=np.float64) * 10), -32767, 32767).astype('<i2')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('src', help='입력 data_XXX.js')
    ap.add_argument('--out', default='data_bin', help='출력 폴더 (기본 data_bin)')
    ap.add_argument('--code', default=None, help='공항 코드 (기본: 파일 안의 code)')
    ap.add_argument('--ref-note', default='', help='기준점 설명 (meta.json 에 기록)')
    args = ap.parse_args()

    d = load_js(args.src)
    code = args.code or d.get('code') or re.search(r'data_([A-Za-z0-9]+)', os.path.basename(args.src)).group(1)
    dates = d['dates']; nd = len(dates)
    cells = d['cells']; n = len(cells)
    print(f'{code}: 셀 {n:,}개, 날짜 {nd}개')

    lat = np.fromiter((c['lat'] for c in cells), np.float64, n)
    lon = np.fromiter((c['lon'] for c in cells), np.float64, n)
    v = np.fromiter((c['v'] for c in cells), np.float64, n)
    tc = np.fromiter((c.get('tc', 100) if c.get('tc') is not None else 100 for c in cells), np.float64, n)
    TS = np.full((n, nd), np.nan, np.float32)
    for i, c in enumerate(cells):
        t = c.get('ts')
        if t:
            TS[i, :len(t)] = [np.nan if x is None else x for x in t]
    del cells, d['cells']

    # 구역(타일) 순서로 정렬 → 구역별 시계열 파일이 연속 구간이 된다
    lat0 = math.floor(lat.min() / TILE_DEG) * TILE_DEG
    lon0 = math.floor(lon.min() / TILE_DEG) * TILE_DEG
    ti = np.floor((lat - lat0) / TILE_DEG + 1e-9).astype(np.int64)
    tj = np.floor((lon - lon0) / TILE_DEG + 1e-9).astype(np.int64)
    key = ti * 100000 + tj
    order = np.lexsort((lon, lat, key))
    lat, lon, v, tc, TS, key = lat[order], lon[order], v[order], tc[order], TS[order], key[order]

    outdir = os.path.join(args.out, code)
    total_gz = {}

    # cells.bin : lat, lon, v, tc
    lat_i = np.rint(lat * 1e6).astype('<i4'); lon_i = np.rint(lon * 1e6).astype('<i4')
    v_i = q10(v); tc_i = np.clip(np.rint(tc), 0, 255).astype('u1')
    buf = lat_i.tobytes() + lon_i.tobytes() + v_i.tobytes() + tc_i.tobytes()
    raw, gz = gz_write(os.path.join(outdir, 'cells.bin.gz'), buf)
    total_gz['cells'] = gz
    print(f'cells.bin.gz  {raw/1e6:.2f}MB -> {gz/1e6:.2f}MB')

    # 기간별 속도
    xy = np.array([date_to_years(x) for x in dates]); xy -= xy[0]
    last = date_to_years(dates[-1])
    periods = []
    for years, pid, label in ((5, 'p5', '최근 5년'), (3, 'p3', '최근 3년'), (2, 'p2', '최근 2년'), (1, 'p1', '최근 1년')):
        target = last - years
        si = next((i for i, x in enumerate(dates) if date_to_years(x) >= target - 1e-9), 0)
        ei = nd - 1
        if si == 0 or ei - si + 1 < 3:
            continue                       # 전체 기간과 같거나 너무 짧으면 만들지 않음
        sl = slopes(TS, xy, si, ei)
        raw, gz = gz_write(os.path.join(outdir, f'vel_{pid}.bin.gz'), q10(sl))
        total_gz[pid] = gz
        periods.append({'id': pid, 'label': label, 'si': si, 'ei': ei, 'file': f'vel_{pid}.bin.gz'})
        print(f'vel_{pid}.bin.gz  {dates[si]}~{dates[ei]}  {raw/1e6:.2f}MB -> {gz/1e6:.2f}MB')

    # 구역별 시계열
    TSq = np.where(np.isnan(TS), MISSING, np.clip(np.rint(TS), -32767, 32767)).astype('<i2')
    tiles = []
    starts = np.flatnonzero(np.r_[True, key[1:] != key[:-1]])
    ends = np.r_[starts[1:], n]
    ts_gz = 0
    for k, (a, b) in enumerate(zip(starts, ends)):
        raw, gz = gz_write(os.path.join(outdir, 'ts', f't{k}.bin.gz'), TSq[a:b])
        ts_gz += gz
        tiles.append([int(a), int(b - a)])
    total_gz['ts'] = ts_gz
    print(f'ts/ 구역 {len(tiles)}개, 합계 {ts_gz/1e6:.2f}MB (압축 후)')

    meta = {
        'format': 2, 'code': code, 'generated': d.get('generated', ''), 'n': int(n), 'nd': nd,
        'dates': dates, 'cell_m': d.get('cell_m'), 'airport_buf': d.get('airport_buf'),
        'airports': d.get('airports'), 'tc_pct': d.get('tc_pct'),
        'ref': args.ref_note, 'tile': {'deg': TILE_DEG, 'lat0': lat0, 'lon0': lon0},
        'tiles': tiles, 'periods': periods,
        'sizes': {k: int(v_) for k, v_ in total_gz.items()},
    }
    with open(os.path.join(outdir, 'meta.json'), 'w', encoding='utf-8') as f:
        json.dump(meta, f, ensure_ascii=False, separators=(',', ':'))
    first = os.path.getsize(os.path.join(outdir, 'meta.json')) + total_gz['cells']
    print(f'\n처음 화면에 필요한 용량: {first/1e6:.2f}MB  (기간 버튼 1개당 약 {np.mean([total_gz[p["id"]] for p in periods])/1e6:.2f}MB, 전체 시계열 {ts_gz/1e6:.1f}MB)')
    print('완료:', os.path.abspath(outdir))


if __name__ == '__main__':
    main()
