"""
주식 시세 및 상장종목 수집기 (일별 시세, run_daily)
1차 출처: Yahoo Finance (.KS/.KQ 티커)
- 2026-09-03: GitHub Actions 러너 -> data.go.kr 구간이 그날 사실상 전면 차단
  상태였음(제3자 네트워크에서는 0.3초 만에 정상 응답하는데 러너에서만
  ConnectTimeout 100%). 웹 검색으로 확인한 바로는 공공데이터포털 일부 API가
  보안상 해외 클라우드 IP를 차단하고 국내 IP만 허용하는 정책이 있어, GitHub
  Actions 공용 IP 대역이 여기 걸렸을 가능성이 높음(우리 쪽 키/코드 문제 아님,
  data.go.kr 자체 장애도 아님 - 승인 상태도 정상 확인됨). 사용자 판단으로
  data.go.kr을 후선으로 내리고 Yahoo Finance를 1차로 승격함.
- Yahoo는 "전종목 스캔"이 안 되므로, 직전 성공 스냅샷(최초엔 data.go.kr이
  쌓아둔 것, 이후엔 자기 자신이 갱신한 것)에서 시가총액 상위 종목 코드를
  가져와 그 종목들만 개별 조회한다(시가총액 자체는 스냅샷 값을 그대로 이월,
  종가/등락률/거래량만 최신화 - data.go.kr이 장기간 안 돌면 순위/시가총액
  숫자가 서서히 낡아갈 수 있음, 알고 감수하기로 함).
- 백필 실행: python fetchers/stock_prices.py backfill [일수] (RSI용 과거
  시세)은 여전히 data.go.kr 전용(전종목 범위조회가 필요해 Yahoo로 대체 불가).

2차(폴백) 출처: 공공데이터포털 금융위원회 (오픈API_활용자가이드_금융위원회_주식시세정보
검증 완료). Yahoo가 실패했을 때만 시도. beginBasDt 범위조회(최근 10일)로 전 종목 수집
(basDt 정확일치는 발행 시차로 대부분 0건이라 범위조회 사용). 페이지당 짧은
타임아웃 + 재시도로 간헐적 ConnectTimeout에 대응.
"""
import logging, os, sys, time
from datetime import datetime, timedelta
import pytz
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from utils.common import supabase_upsert, supabase_select, now_kst, data_go_kr_get
import yfinance as yf

logger = logging.getLogger(__name__)
API_KEY = os.environ.get('DATA_GO_KR_API_KEY', '')
KST = pytz.timezone('Asia/Seoul')
BASE_URL = "https://apis.data.go.kr/1160100/service"
PAGE_SIZE = 5000  # numOfRows 항목크기 4자리(최대 9999)
MAX_RETRIES = 3
RETRY_TIMEOUT = 20


def get_recent_date(days_back: int = 10) -> str:
    now = datetime.now(KST)
    return (now - timedelta(days=days_back)).strftime('%Y%m%d')


def fetch_page_with_retry(url: str, params: dict, market: str, page: int):
    """ConnectTimeout은 페이로드 크기가 아니라 네트워크 경로 문제라 매 시도마다
    새 커넥션을 짧은 타임아웃으로 재시도하는 편이 긴 타임아웃 1회보다 안정적."""
    last_err = None
    for attempt in range(1, MAX_RETRIES + 1):
        try:
            res = data_go_kr_get(url, API_KEY, params, timeout=RETRY_TIMEOUT)
            res.raise_for_status()
            return res
        except Exception as e:
            last_err = e
            logger.warning(f"{market} page {page} 시도 {attempt}/{MAX_RETRIES} 실패: {type(e).__name__}")
            if attempt < MAX_RETRIES:
                time.sleep(3)
    logger.error(f"{market} 시세 수집 오류 (page {page}): {type(last_err).__name__} - {MAX_RETRIES}회 재시도 모두 실패")
    return None


def fetch_price_pages(market: str, date_params: dict) -> list:
    """getStockPriceInfo 페이징 조회 (전 종목 커버)"""
    url = "https://apis.data.go.kr/1160100/GetStockSecuritiesInfoService_V2/getStockPriceInfo_V2"  # V1(/service/…/getStockPriceInfo)은 2026-12 폐기(코드 12)
    all_items, page = [], 1
    while True:
        params = {'resultType': 'json', 'numOfRows': PAGE_SIZE, 'pageNo': page,
                  'mrktCls': market, **date_params}
        res = fetch_page_with_retry(url, params, market, page)
        if res is None:
            break
        body = res.json().get('response', {}).get('body', {})
        total = int(body.get('totalCount', 0) or 0)
        items = body.get('items', {}).get('item', [])
        if isinstance(items, dict): items = [items]
        all_items.extend(items)
        if not items or page * PAGE_SIZE >= total:
            break
        page += 1
    return all_items


def process_stock_prices(items: list, market: str) -> list:
    """basDt는 응답 항목에서 직접 읽음 (백필 시 다중 날짜 대응)"""
    results = []
    for item in items:
        try:
            bd = str(item.get('basDt', ''))
            if len(bd) != 8: continue
            results.append({
                'stock_code':   item.get('srtnCd', ''),
                'stock_name':   item.get('itmsNm', ''),
                'base_date':    f"{bd[:4]}-{bd[4:6]}-{bd[6:8]}",
                'close_price':  float(item.get('clpr', 0) or 0),
                'open_price':   float(item.get('mkp', 0) or 0),
                'high_price':   float(item.get('hipr', 0) or 0),
                'low_price':    float(item.get('lopr', 0) or 0),
                'vs':           float(item.get('vs', 0) or 0),
                'flt_rt':       float(item.get('fltRt', 0) or 0),
                'volume':       int(item.get('trqu', 0) or 0),
                'trade_amount': int(item.get('trPrc', 0) or 0),
                'market_cap':   int(item.get('mrktTotAmt', 0) or 0),
                'shares_out':   int(item.get('lstgStCnt', 0) or 0),
                'market_type':  market,
                'fetched_at':   now_kst()
            })
        except Exception as e:
            logger.error(f"종목 처리 오류: {e}")
    return results


def dedupe(rows: list) -> list:
    """배치 내 conflict key 중복 제거 (ON CONFLICT 오류 예방)"""
    seen = {}
    for r in rows:
        seen[(r['stock_code'], r['base_date'], r['market_type'])] = r
    return list(seen.values())


def only_new_dates(rows: list, market: str) -> list:
    """폴백 범위조회(최근 10일)로 받은 행 중 이미 저장된 과거 날짜는 뺀다.
    D1 무료 쓰기 한도(계정 전체 하루 10만 행)는 행마다 인덱스 포함 3행씩 잡혀, 10일치를 매번 다시
    upsert하면 시장 하나당 ~3만 행, 두 시장이면 하루 한도 대부분이 이 폴백 한 번에 사라진다.
    저장된 마지막 날짜 이후(같은 날짜는 갱신)만 쓰면 빠진 날짜는 그대로 메워진다."""
    latest = supabase_select('stock_prices', {
        'select': 'base_date', 'market_type': f'eq.{market}', 'order': 'base_date.desc', 'limit': '1'
    })
    if not latest:
        return rows
    cutoff = latest[0]['base_date']
    return [r for r in rows if r['base_date'] >= cutoff]


def skip_complete_dates(rows: list, market: str) -> list:
    """이미 그 날짜의 종목이 (받은 수 이상) 저장돼 있으면 다시 쓰지 않는다. data.go.kr은 반영이 늦어
    최신 날짜가 며칠씩 그대로라, only_new_dates만으로는 같은 날짜를 매일 재기록(약 2800행x3쓰기)한다.
    Yahoo 상위 100종목만 들어간 날짜는 저장 수가 모자라 그대로 전종목으로 채워진다."""
    by_date = {}
    for r in rows:
        by_date.setdefault(r['base_date'], []).append(r)
    out = []
    for d, group in by_date.items():
        stored = supabase_select('stock_prices', {
            'select': 'stock_code', 'market_type': f'eq.{market}', 'base_date': f'eq.{d}'
        })
        if len(stored) < len(group):
            out.extend(group)
    return out


def upsert_batched(rows: list, batch: int = 1000):
    for i in range(0, len(rows), batch):
        supabase_upsert('stock_prices', rows[i:i + batch])


def fetch_krx_stocks() -> list:
    url = "https://apis.data.go.kr/1160100/GetKrxListedInfoService_V2/getItemInfo_V2"
    results = []
    for market in ['KOSPI', 'KOSDAQ']:
        params = {'resultType': 'json', 'numOfRows': 2000, 'pageNo': 1, 'mrktCtg': market}
        try:
            res = data_go_kr_get(url, API_KEY, params, timeout=20)
            res.raise_for_status()
            body = res.json().get('response', {}).get('body', {})
            items = body.get('items', {}).get('item', [])
            if isinstance(items, dict): items = [items]
            for item in items:
                sc = item.get('srtnCd', '')
                if not sc: continue
                results.append({'isin_code': item.get('isinCd', ''), 'stock_code': sc, 'stock_name': item.get('itmsNm', ''), 'market_type': market, 'corp_name': item.get('corpNm', item.get('itmsNm', '')), 'listed_date': item.get('lstgDt', None), 'fetched_at': now_kst()})
            logger.info(f"{market} 상장종목 {len(items)}건")
        except Exception as e:
            logger.error(f"{market} 종목 수집 오류: {type(e).__name__}")
    # stocks 테이블 conflict 컬럼(stock_code) 기준 중복 제거
    # (KOSPI/KOSDAQ 응답 사이 이전상장 종목 등 겹칠 때 ON CONFLICT 배치 오류 예방)
    seen = {}
    for r in results:
        seen[r['stock_code']] = r
    return list(seen.values())


def fetch_market_yfinance(market: str, top_n: int = 100) -> list:
    """직전 성공 스냅샷의 상위 top_n 종목만 Yahoo Finance로 갱신 (1차)."""
    ref_rows = supabase_select('stock_prices', {
        'select': 'stock_code,stock_name,market_cap,shares_out',
        'market_type': f'eq.{market}',
        'order': 'base_date.desc,market_cap.desc',
        'limit': str(top_n * 3)  # 종목당 여러 날짜 섞여 나올 수 있어 여유있게 조회 후 dedupe
    })
    seen, refs = set(), []
    for r in ref_rows:
        code = r.get('stock_code')
        if not code or code in seen:
            continue
        seen.add(code)
        refs.append(r)
        if len(refs) >= top_n:
            break
    if not refs:
        logger.warning(f"{market} 폴백: 참조할 직전 스냅샷 없음 (최초 실행이거나 데이터 없음)")
        return []

    suffix = '.KS' if market == 'KOSPI' else '.KQ'
    results = []
    for r in refs:
        code = r['stock_code']
        try:
            hist = yf.Ticker(f"{code}{suffix}").history(period='5d')
            # 당일 장중이면 마지막 행의 종가가 아직 NaN인 채로 올 수 있어(거래량만
            # 부분 채워짐) - 종가가 확정된 가장 최근 행만 쓴다 (실측으로 발견,
            # 2026-09-03: NaN * volume을 int()하다 ValueError로 전종목 폴백 실패했음).
            hist = hist.dropna(subset=['Close'])
            if hist.empty:
                continue
            close = float(hist['Close'].iloc[-1])
            prev = float(hist['Close'].iloc[-2]) if len(hist) >= 2 else close
            vs = round(close - prev, 2)
            flt_rt = round(vs / prev * 100, 2) if prev else 0
            base_date = hist.index[-1].strftime('%Y-%m-%d')
            results.append({
                'stock_code': code,
                'stock_name': r.get('stock_name', ''),
                'base_date': base_date,
                'close_price': close,
                'open_price': float(hist['Open'].iloc[-1]),
                'high_price': float(hist['High'].iloc[-1]),
                'low_price': float(hist['Low'].iloc[-1]),
                'vs': vs,
                'flt_rt': flt_rt,
                'volume': int(hist['Volume'].iloc[-1]),
                'trade_amount': int(hist['Volume'].iloc[-1] * close),
                'market_cap': r.get('market_cap') or 0,
                'shares_out': r.get('shares_out') or 0,
                'market_type': market,
                'fetched_at': now_kst()
            })
        except Exception as e:
            logger.warning(f"{market} Yahoo Finance {code} 실패: {type(e).__name__}")
    return results


def run_daily():
    """1차 Yahoo Finance, 실패 시에만 2차로 data.go.kr 범위조회(최근 10일) 시도.
    data.go.kr 정확일치(basDt)는 발행 시차로 대부분 0건이 되므로 범위조회 사용,
    upsert로 자연 dedupe(기존일 재작성은 무해)."""
    all_prices = []
    for market in ['KOSPI', 'KOSDAQ']:
        rows = fetch_market_yfinance(market)
        if rows:
            all_prices.extend(rows)
            logger.info(f"✅ {market}: {len(rows)}건 (Yahoo Finance)")
        else:
            logger.warning(f"❌ {market}: Yahoo Finance 실패 -> data.go.kr 폴백 시도")
            begin_date = get_recent_date(10)
            items = fetch_price_pages(market, {'beginBasDt': begin_date})
            if items:
                all_prices.extend(only_new_dates(process_stock_prices(items, market), market))
                logger.info(f"✅ {market} 폴백: {len(items)}건 (data.go.kr)")
            else:
                logger.error(f"❌ {market}: 1차/2차 모두 실패")
    if all_prices:
        upsert_batched(dedupe(all_prices))
    stocks = fetch_krx_stocks()
    if stocks:
        supabase_upsert('stocks', stocks)
        logger.info(f"✅ 상장종목 {len(stocks)}건")


def run_backfill(days: int = 35, only_new: bool = False):
    """RSI 계산용 과거 시세 백필. endBasDt는 '검색값보다 작은' 조건이므로 내일 날짜 사용.
    only_new=True(로컬 일일 갱신용): data.go.kr 최신 날짜 하루치만, 그 날짜 저장 종목 수가 모자랄 때만 쓴다.
    전종목 10일치를 매번 upsert하면 D1 계정 공용 쓰기 한도(10만 행/일)를 한 번에 소진한다."""
    now = datetime.now(KST)
    begin = (now - timedelta(days=days)).strftime('%Y%m%d')
    end = (now + timedelta(days=1)).strftime('%Y%m%d')
    logger.info(f"백필 범위: {begin} ~ {end} (미만)")
    for market in ['KOSPI', 'KOSDAQ']:
        items = fetch_price_pages(market, {'beginBasDt': begin, 'endBasDt': end})
        if not items:
            logger.warning(f"❌ {market}: 백필 데이터 없음")
            continue
        rows = process_stock_prices(items, market)
        rows = dedupe(rows)
        if only_new and rows:
            # 가장 최근 날짜 하루치만, 그 날짜의 저장 종목 수가 모자랄 때만 쓴다.
            # (이전엔 '저장된 마지막 날짜 이후'만 썼는데, Yahoo 상위 100종목이 항상 하루 이틀 앞서 저장돼
            #  data.go.kr 전종목이 전부 걸러졌다 - 2026-09-23 이후 비상위 종목 시세가 11월 말에 멈춰 있었음.)
            last = max(r['base_date'] for r in rows)
            rows = skip_complete_dates([r for r in rows if r['base_date'] == last], market)
        upsert_batched(rows)
        logger.info(f"✅ {market} 백필: {len(rows)}건")


def main():
    logger.info("=== 주식 시세 수집 시작 ===")
    if len(sys.argv) > 1 and sys.argv[1] == 'backfill':
        days = int(sys.argv[2]) if len(sys.argv) > 2 else 35
        run_backfill(days)
    else:
        run_daily()
    logger.info("=== 주식 시세 수집 완료 ===")


if __name__ == '__main__': main()
