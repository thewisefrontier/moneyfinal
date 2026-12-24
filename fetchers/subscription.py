"""청약 공고 수집기 — 한국부동산원 청약홈 + LH (data.go.kr 공식 API, 이용허락 제한 없음) -> data/subscription/kr.json

청약홈: APT 분양·공공지원 민간임대 공고, 주택형별 특별공급 세대수, APT 특별공급 신청현황.
LH: 분양주택·임대주택·주거복지(매입임대)·신혼희망타운 공고, 접수 일정, 공급 물량. LH는 특공 '유형별 접수일'은 주지만 유형별 세대수는 주지 않는다.
키와 요청 URL은 로그에 남기지 않는다(공개 저장소의 Actions 로그).
"""
import json
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import requests

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, 'data', 'subscription', 'kr.json')
ODC = 'https://api.odcloud.kr/api/'
LH = 'https://apis.data.go.kr/B552555/'
NOW = datetime.now(timezone(timedelta(hours=9)))
TODAY = NOW.strftime('%Y-%m-%d')
KEEP = (NOW - timedelta(days=30)).strftime('%Y-%m-%d')    # 접수 마감 후 30일까지 남긴다
SINCE = (NOW - timedelta(days=150)).strftime('%Y-%m-%d')  # 공고게시일 조회 시작


def key():
    k = os.environ.get('DATA_GO_KR_API_KEY')
    env = os.path.join(ROOT, '.env')
    if not k and os.path.exists(env):
        for ln in open(env, encoding='utf-8'):
            if ln.startswith('DATA_GO_KR_API_KEY='):
                k = ln.strip().partition('=')[2].strip('"\'')
    return k


KEY = None
POOL = ThreadPoolExecutor(6)  # 상세 조회는 공고마다 2~3회라 순차로는 10분을 넘는다


def get(url, params):
    name, err = url.rsplit('/', 1)[-1], ''
    for i in range(4):
        try:
            r = requests.get(url, params={'serviceKey': KEY, **params}, timeout=30)
            if r.status_code == 200:
                return r.json()
            err = f'HTTP {r.status_code}'
        except Exception as e:  # noqa: BLE001  예외 메시지에는 키가 든 URL이 있을 수 있어 종류만 쓴다
            err = type(e).__name__
        time.sleep(3 * (i + 1))
    raise RuntimeError(f'{name}: {err}')


def odc(path, **cond):
    out, page = [], 1
    while True:
        r = get(ODC + path, {'page': page, 'perPage': 500, **{f'cond[{k.replace("__", "::")}]': v for k, v in cond.items()}})
        out += r.get('data') or []
        if len(r.get('data') or []) < 500:  # matchCount가 없어도 다음 장을 놓치지 않게 장 크기로 판단
            return out
        page += 1


def lh_sets(path, params):
    """LH 응답 [{dsSch}, {dsList..}] -> {이름: 행 목록}"""
    body = get(LH + path, params)
    if not isinstance(body, list):
        raise RuntimeError(f'{path.rsplit("/", 1)[-1]}: 예상과 다른 응답')
    return {k: v for part in body for k, v in part.items()}


def day(s):
    """'2026.12.28 10:00' / '20270114' / '2027-01-04' -> '2027-01-04' (없으면 None)"""
    m = re.search(r'(20\d\d)[.\-]?(\d\d)[.\-]?(\d\d)', s or '')
    return '-'.join(m.groups()) if m else None


def span(starts, ends):
    a, b = [x for x in starts if x], [x for x in ends if x]
    return [min(a or b), max(b or a)] if a or b else None


def num(v):
    s = re.sub(r'[^\d.]', '', str(v if v is not None else ''))
    return float(s) if s else 0


def https(u):
    u = (u or '').strip()
    return u if u.startswith('https://') else ('https://' + u[7:] if u.startswith('http://') else '')


def lh_type(name):
    for word, label in (('신혼', '신혼부부'), ('생애', '생애최초'), ('다자녀', '다자녀'), ('신생아', '신생아'), ('노부모', '노부모'),
                        ('청년', '청년'), ('기관', '기관추천'), ('고령', '고령자')):
        if word in name:
            return label
    return '기타'


REGION = {'충청북도': '충북', '충청남도': '충남', '전라북도': '전북', '경상북도': '경북', '경상남도': '경남'}


def region(s):
    s = (s or '').strip()
    if s.startswith(('광주', '전남', '전라남')):
        return '전남광주'
    return REGION.get(s, s[:2] if re.match(r'(서울|부산|대구|인천|광주|대전|울산|세종|경기|강원|제주|전북)', s) else s)


def sums(rows, fields):
    """주택형별 행 -> {유형: 합계} (0은 뺀다)"""
    out = {label: int(sum(num(r.get(f)) for r in rows)) for f, label in fields}
    return {k: v for k, v in out.items() if v}


APT_SP = [('NWWDS_HSHLDCO', '신혼부부'), ('LFE_FRST_HSHLDCO', '생애최초'), ('MNYCH_HSHLDCO', '다자녀'), ('NWBB_HSHLDCO', '신생아'),
          ('OLD_PARNTS_SUPORT_HSHLDCO', '노부모'), ('YGMN_HSHLDCO', '청년'), ('INSTT_RECOMEND_HSHLDCO', '기관추천'),
          ('TRANSR_INSTT_ENFSN_HSHLDCO', '이전기관'), ('ETC_HSHLDCO', '기타')]
RENT_SP = [('SPSPLY_NEW_MRRG_HSHLDCO', '신혼부부'), ('SPSPLY_YGMN_HSHLDCO', '청년'), ('SPSPLY_AGED_HSHLDCO', '고령자')]
APPLY = {'신혼부부': 'NWWDS_NMTW', '생애최초': 'LFE_FRST', '다자녀': 'MNYCH', '신생아': 'NWBB_NWBBSHR', '노부모': 'OPS', '청년': 'YGMN'}


def applicants(rows):
    """특별공급 신청현황(해당·기타 지역 합) -> {유형: 접수 건수}"""
    out = {t: int(sum(num(r.get(f'{a}_{p}_CNT')) for r in rows for a in ('CRSPAREA', 'CTPRVN', 'ETC_AREA'))) for t, p in APPLY.items()}
    out['기관추천'] = int(sum(num(r.get('INSTT_RECOMEND_DCSN_CNT')) + num(r.get('INSTT_RECOMEND_PREPAR_CNT')) for r in rows))
    out['이전기관'] = int(sum(num(r.get('TRANSR_INSTT_ENFSN_CNT')) for r in rows))
    return out


def home(rent):
    kind = 'PblPvtRent' if rent else 'APT'
    a, b = ('SUBSCRPT_RCEPT_BGNDE', 'SUBSCRPT_RCEPT_ENDDE') if rent else ('RCEPT_BGNDE', 'RCEPT_ENDDE')
    notices = odc(f'ApplyhomeInfoDetailSvc/v1/get{kind}LttotPblancDetail', RCRIT_PBLANC_DE__GTE=SINCE)
    def one(n):
        hm = n['HOUSE_MANAGE_NO']
        types = odc(f'ApplyhomeInfoDetailSvc/v1/get{kind}LttotPblancMdl', HOUSE_MANAGE_NO__EQ=hm)
        special = None if rent else span([day(n.get('SPSPLY_RCEPT_BGNDE'))], [day(n.get('SPSPLY_RCEPT_ENDDE'))])
        su = sums(types, RENT_SP if rent else APT_SP)
        it = {'src': '청약홈', 'cat': '임대' if rent else '분양', 'id': f'ah-{hm}-{n.get("PBLANC_NO")}', 'name': n['HOUSE_NM'].strip(),
              'region': region(n.get('SUBSCRPT_AREA_CODE_NM')), 'addr': n.get('HSSPLY_ADRES') or '',
              'kind': '공공지원 민간임대' if rent else ' · '.join(x for x in (n.get('HOUSE_DTL_SECD_NM'), n.get('RENT_SECD_NM')) if x),
              'url': https(n.get('PBLANC_URL')), 'notice': day(n.get('RCRIT_PBLANC_DE')), 'special': special,
              'general': span([day(n.get(a))], [day(n.get(b))]), 'result': day(n.get('PRZWNER_PRESNATN_DE')),
              'move_in': n.get('MVN_PREARNGE_YM'), 'units': int(num(n.get('TOT_SUPLY_HSHLDCO'))), 'special_units': su}
        if not rent:
            top = [num(t.get('LTTOT_TOP_AMOUNT')) for t in types]
            it['price'] = [int(min(x for x in top if x)), int(max(top))] if any(top) else None  # 만원
            if special and special[1] <= TODAY and su:
                st = odc('ApplyhomeInfoCmpetRtSvc/v1/getAPTSpsplyReqstStus', HOUSE_MANAGE_NO__EQ=hm)
                if st:
                    it['applicants'] = applicants(st)
        return it

    out = list(POOL.map(one, [n for n in notices if (day(n.get(b)) or TODAY) >= KEEP]))
    print(f'  청약홈 {"민간임대" if rent else "APT 분양"}: 조회 {len(notices)}건 → 유지 {len(out)}건', flush=True)
    return out


def lh_detail(n, it):
    q = {k: n.get(k) for k in ('SPL_INF_TP_CD', 'CCR_CNNT_SYS_DS_CD', 'PAN_ID', 'UPP_AIS_TP_CD', 'AIS_TP_CD')}
    d = lh_sets('lhLeaseNoticeDtlInfo1/getLeaseNoticeDtlInfo1', q)
    sp, gen, results, types = [], [], [], {}
    for r in d.get('dsSplScdl') or []:
        parts = str(r.get('ACP_DTTM') or '').split('~')
        a = day(parts[0]) or day(r.get('SBSC_ACP_ST_DT'))
        b = day(parts[-1]) or day(r.get('SBSC_ACP_CLSG_DT')) or a
        results.append(day(r.get('PZWR_ANC_DT')))
        name = r.get('HS_SBSC_ACP_TRG_CD_NM') or ''
        if a and ('특별' in name or '기관추천' in name):
            sp.append((a, b))
            types[lh_type(name)] = [a, b]
        elif a:
            gen.append((a, b))
    if sp:
        it['special'] = span([x[0] for x in sp], [x[1] for x in sp])
        it['special_days'] = types
    if gen or sp:
        it['general'] = span([x[0] for x in gen], [x[1] for x in gen])
    it['result'] = min([x for x in results if x], default=None)
    sbd = (d.get('dsSbd') or [{}])[0]
    it['addr'] = ' '.join(x for x in (sbd.get('LGDN_ADR') or sbd.get('LCT_ARA_ADR'), sbd.get('LGDN_DTL_ADR') or sbd.get('LCT_ARA_DTL_ADR')) if x)
    it['move_in'] = re.sub(r'\D', '', str(sbd.get('MVIN_XPC_YM') or ''))[:6] or None
    s = lh_sets('lhLeaseNoticeSplInfo1/getLeaseNoticeSplInfo1', q)
    rows = [r for k, v in s.items() if re.fullmatch(r'dsList\d\d', k) for r in v or []]
    it['units'] = int(sum(num(r.get('SIL_HSH_CNT') or r.get('NOW_HSH_CNT') or r.get('LTR_SPL_RMNO')) for r in rows))
    won = [num(r.get('SIL_AMT')) for r in rows if num(r.get('SIL_AMT'))]
    it['price'] = [int(min(won) / 10000), int(max(won) / 10000)] if won else None  # 만원


def latest(rows):
    """정정공고가 나오면 LH 목록에 원공고도 남는다 -> 같은 지역·같은 제목이면 최신 것만"""
    base = lambda n: (n.get('CNP_CD_NM'), re.sub(r'\s+|[\[(][^\])]*정정[^\])]*[\])]', '', n.get('PAN_NM') or ''))
    fixed = {}
    for n in sorted(rows, key=lambda n: (n.get('PAN_NT_ST_DT') or '', n.get('PAN_ID') or '')):
        if '정정' in (n.get('PAN_NM') or ''):
            fixed[base(n)] = n
    return [n for n in rows if fixed.get(base(n), n) is n]


def keep_old(it, prev):
    """상세 조회가 끝내 실패하면 지난번에 받은 값을 유지한다"""
    for k in ('special', 'special_days', 'general', 'result', 'addr', 'move_in', 'units', 'price'):
        if not it.get(k) and prev.get(k):
            it[k] = prev[k]


def lh(prev):
    out, jobs = [], []
    for tp in ('05', '39', '06', '13'):
        rows = lh_sets('lhLeaseNoticeInfo1/lhLeaseNoticeInfo1', {
            'PG_SZ': 1000, 'PAGE': 1, 'UPP_AIS_TP_CD': tp, 'PAN_NT_ST_DT': SINCE.replace('-', '.'),
            'CLSG_DT': (NOW + timedelta(days=365)).strftime('%Y.%m.%d')}).get('dsList') or []
        kept = [n for n in rows if (n.get('PAN_SS') != '접수마감' or (day(n.get('CLSG_DT')) or '') >= KEEP) and n.get('AIS_TP_CD_NM') != '가정어린이집']
        kept = latest(kept)
        print(f'  LH 유형 {tp}: 조회 {len(rows)}건 → 유지 {len(kept)}건', flush=True)
        for n in kept:
            kind = n.get('AIS_TP_CD_NM') or ''
            it = {'src': 'LH', 'cat': '분양' if tp == '05' or '분양주택' in kind or '공공분양' in kind else '임대', 'id': f'lh-{n["PAN_ID"]}',
                  'name': (n.get('PAN_NM') or '').strip(), 'region': region(n.get('CNP_CD_NM')), 'addr': '', 'kind': kind,
                  'url': https(n.get('DTL_URL')), 'notice': day(n.get('PAN_NT_ST_DT')), 'special': None,
                  'general': None, 'close': day(n.get('CLSG_DT')), 'result': None, 'move_in': None, 'units': 0, 'special_units': {}, 'price': None}
            out.append(it)
            jobs.append((n, it))

    def one(job):
        try:
            lh_detail(*job)
        except RuntimeError as e:
            return job, str(e)

    failed = [f for f in POOL.map(one, jobs) if f]
    left = 0
    for job, _ in failed:  # GitHub 러너 -> apis.data.go.kr 연결이 간헐적으로 끊겨, 실패분은 한 건씩 다시 받는다
        again = one(job)
        if again:
            left += 1
            keep_old(job[1], prev.get(job[1]['id'], {}))
            print(f'    상세 실패 {job[1]["id"]}: {again[1]}', flush=True)
    if failed:
        print(f'  LH 상세: 1차 실패 {len(failed)}건, 재시도 후 {left}건(지난 값 유지)', flush=True)
    return out


def main():
    global KEY
    KEY = key()
    if not KEY:
        sys.exit('DATA_GO_KR_API_KEY 없음')
    try:
        old = json.load(open(OUT, encoding='utf-8'))['items']
    except (OSError, ValueError, KeyError):
        old = []
    items, errors, stale = [], [], []
    # 한 출처가 실패하면 그 출처만 이전 데이터를 유지한다(빈 목록으로 덮어쓰지 않는다)
    for src, cat, fn in (('청약홈', '분양', lambda: home(False)), ('청약홈', '임대', lambda: home(True)), ('LH', None, lambda: lh({x['id']: x for x in old}))):
        prev = [x for x in old if x['src'] == src and cat in (None, x['cat'])]
        try:
            got = fn()
            if not got and prev:
                raise RuntimeError('0건 (이전 데이터 유지)')
        except (RuntimeError, KeyError) as e:
            errors.append(f'{src} {cat or ""}: {e}')
            got = prev
            stale.append(f'{src} {cat}' if cat else src)
        items += got
    if not items:
        sys.exit('수집 0건: ' + ' / '.join(errors))
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, 'w', encoding='utf-8', newline='\n') as f:
        json.dump({'updated_at': NOW.strftime('%Y-%m-%d %H:%M'), 'stale': stale, 'items': items}, f, ensure_ascii=False, separators=(',', ':'))
    print(f'✅ {OUT}: {len(items)}건')
    if errors:
        sys.exit('일부 실패: ' + ' / '.join(errors))


def selftest():
    assert day('2026.12.28 10:00') == '2026-12-28' and day('20270114') == '2027-01-14' and day('~') is None
    assert span(['2027-01-05', None], [None, '2027-01-07']) == ['2027-01-05', '2027-01-07']
    assert region('서울특별시') == '서울' and region('충청북도') == '충북' and region('경기도') == '경기' and region('전남광주통합특별시') == '전남광주'
    assert lh_type('다자녀특별(85㎡이하)') == '다자녀' and lh_type('노부모부양특별') == '노부모'
    assert sums([{'NWWDS_HSHLDCO': 3}, {'NWWDS_HSHLDCO': 2}], APT_SP) == {'신혼부부': 5}
    assert https('http://a.kr') == 'https://a.kr' and https('javascript:alert(1)') == ''
    a, b = {'PAN_NM': 'A 모집', 'PAN_NT_ST_DT': '2026.01.01'}, {'PAN_NM': '[정정공고]A 모집', 'PAN_NT_ST_DT': '2026.01.02'}
    assert latest([a, b]) == [b] and latest([a, dict(a)]) == [a, a]
    x = {'units': 0, 'general': None, 'addr': 'new'}
    keep_old(x, {'units': 5, 'general': ['a', 'a'], 'addr': 'old'})
    assert x == {'units': 5, 'general': ['a', 'a'], 'addr': 'new'}
    print('selftest ok')


if __name__ == '__main__':
    selftest() if '--test' in sys.argv else main()
