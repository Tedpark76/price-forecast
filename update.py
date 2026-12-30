"""금 시세 전망 시트 자동 갱신 (daily / weekly / monthly)."""
import argparse, csv, io, os, re, sys
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import requests

KST = ZoneInfo("Asia/Seoul")
NOW = datetime.now(KST)
TODAY = NOW.date()
OUNCE = 31.1034768
MARKUP = 1.07
BASE = "https://sheets.googleapis.com/v4/spreadsheets/"
RED = {"red": 0.8, "green": 0, "blue": 0}
BLUE = {"red": 0, "green": 0.2, "blue": 0.8}
BLACK = {"red": 0, "green": 0, "blue": 0}


# ---------------------------------------------------------------- Google Sheets
def api(method, path="", **kw):
    url = BASE + os.environ["SHEET_ID"] + path
    head = {"Authorization": "Bearer " + os.environ["GOOGLE_ACCESS_TOKEN"]}
    r = requests.request(method, url, headers=head, timeout=60, **kw)
    if not r.ok:
        raise RuntimeError(f"Sheets API {r.status_code}: {r.text[:500]}")
    return r.json()


def tabs():
    meta = api("GET", "", params={"fields": "sheets.properties"})
    return {s["properties"]["title"]: s["properties"] for s in meta["sheets"]}


def read(title):
    return api("GET", f"/values/'{title}'!A1:W200").get("values", [])


def cell(rows, r, c):
    return rows[r][c] if r < len(rows) and c < len(rows[r]) else ""


def day_tabs(all_tabs):
    out = {}
    for t in all_tabs:
        m = re.fullmatch(r"Day_(\d{8})", t)
        if m:
            out[datetime.strptime(m.group(1), "%Y%m%d").date()] = t
    return dict(sorted(out.items()))


def find_rows(rows):
    """지표 번호(A/B/C열)와 시세 구분(F열)으로 행을 찾는다."""
    head = " ".join(cell(rows, r, c) for r in (3, 4) for c in range(23))
    if "최근 지표 데이터" not in cell(rows, 3, 9) or "현재 신호" not in head:
        raise SystemExit("시트의 열 구성이 바뀌었습니다. update.py 의 열 위치를 확인하세요.")
    found = {}
    for i in range(5, len(rows)):
        if cell(rows, i, 0) == "가중치 합계":
            break
        code = (cell(rows, i, 0) or cell(rows, i, 1) or cell(rows, i, 2)).strip()
        unit = cell(rows, i, 5).strip()
        if unit.startswith("t.oz"):
            found["intl"] = i
        elif unit == "돈":
            found["don"] = i
        elif unit == "g":
            found["gram"] = i
        elif code and code != "0":
            found[code] = i
    return found


# ---------------------------------------------------------------- 데이터 출처
def get_json(url, **params):
    r = requests.get(url, params=params, timeout=60)
    r.raise_for_status()
    return r.json()


def fred(series):
    """[(날짜, 값)] 오래된 순. 키가 있으면 공식 API, 없으면 공개 CSV."""
    start = (TODAY - timedelta(days=800)).isoformat()
    key = os.environ.get("FRED_API_KEY")
    if key:
        data = get_json("https://api.stlouisfed.org/fred/series/observations",
                        series_id=series, api_key=key, file_type="json", observation_start=start)
        pairs = [(o["date"], o["value"]) for o in data["observations"]]
    else:
        r = requests.get("https://fred.stlouisfed.org/graph/fredgraph.csv",
                         params={"id": series, "cosd": start}, timeout=60)
        r.raise_for_status()
        pairs = [tuple(x[:2]) for x in list(csv.reader(io.StringIO(r.text)))[1:]]
    out = [(date.fromisoformat(d), float(v)) for d, v in pairs if v not in (".", "")]
    if not out:
        raise RuntimeError(series + " 값 없음")
    return out


class Stale(Exception):
    """출처 반영이 늦는 경우. 실패로 세지 않고 시트 값을 그대로 둔다."""


def md(d):
    return f"{d.month}/{d.day}"


def score(diff, good_when, flat):
    """good_when: -1 이면 하락이 금에 유리, +1 이면 상승이 유리."""
    if abs(diff) <= flat:
        return 0.5
    return 1 if diff * good_when > 0 else 0


def item(d, value, signal=None, reason=""):
    return {"date": md(d), "value": value, "signal": signal, "reason": reason}


def daily_rate(series, good_when, unit="%"):
    s = fred(series)
    (d, v), (d0, v0) = s[-1], s[-11]
    return item(d, f"{v:.2f}{unit}", score(v - v0, good_when, 0.03),
                f"{md(d0)} {v0:.2f}{unit} → {md(d)} {v:.2f}{unit} [자동 FRED {series}]")


def yoy(series, back=0):
    """전년비. 발표가 빠진 달(예: 2025년 10월 CPI)은 건너뛴다."""
    values = dict(fred(series))
    out = [(d, (v / values[d.replace(year=d.year - 1)] - 1) * 100)
           for d, v in sorted(values.items()) if d.replace(year=d.year - 1) in values]
    if len(out) <= back:
        raise RuntimeError(series + " 전년 값 없음")
    return out[-1 - back]


def inflation(head_id, core_id=None):
    d, h = yoy(head_id)
    d0, h0 = yoy(head_id, 1)
    scores = [score(h - h0, -1, 0.05)]
    value = f"전년비 {h:.1f}%"
    reason = f"{d0.month}월 대비 전체 {h0:.1f}→{h:.1f}%"
    if core_id:
        c, c0 = yoy(core_id)[1], yoy(core_id, 1)[1]
        scores.append(score(c - c0, -1, 0.05))
        value += f" (근원 {c:.1f}%)"
        reason += f", 근원 {c0:.1f}→{c:.1f}%"
    avg = sum(scores) / len(scores)
    signal = 1 if avg == 1 else 0 if avg == 0 else 0.5
    return {"date": f"{d.month}월분", "value": value, "signal": signal,
            "reason": reason + " [자동 FRED]"}


def payrolls():
    s = fred("PAYEMS")
    chg = [s[i][1] - s[i - 1][1] for i in range(-4, 0)]
    last, base = chg[-1], sum(chg[:-1]) / 3
    rate = fred("UNRATE")[-1][1]
    return {"date": f"{s[-1][0].month}월분", "value": f"{last:+,.0f}천 명, 실업률 {rate:.1f}%",
            "signal": score(last - base, -1, 20),
            "reason": f"직전 3개월 평균 {base:+,.0f}천 명 대비 [자동 FRED]"}


def retail():
    s = fred("RSAFS")
    m = (s[-1][1] / s[-2][1] - 1) * 100
    signal = 1 if m <= 0 else 0.5 if m < 0.3 else 0
    return {"date": f"{s[-1][0].month}월분", "value": f"전월 대비 {m:+.1f}%", "signal": signal,
            "reason": "0% 이하 1, 0.3% 미만 0.5 [자동 FRED]"}


def deficit():
    s = fred("MTSDS133FMS")  # 월별 수지(백만 달러), 음수 = 적자
    d = s[-1][0]
    fy = date(d.year if d.month >= 10 else d.year - 1, 10, 1)
    now = -sum(v for x, v in s if fy <= x <= d)
    old = -sum(v for x, v in s if fy.replace(year=fy.year - 1) <= x <= d.replace(year=d.year - 1))
    return {"date": f"{d.month}월분", "value": f"회계연도 누적 {now / 100:,.0f}억 달러",
            "signal": score(now - old, 1, old * 0.01),
            "reason": f"전년 동기 {old / 100:,.0f}억 달러 [자동 FRED]"}


def auctions():
    url = "https://api.fiscaldata.treasury.gov/services/api/fiscal_service/v1/accounting/od/auctions_query"
    parts, wins, dates = [], [], []
    for term, kind in (("10-Year", "Note"), ("30-Year", "Bond")):
        data = get_json(url, **{
            "filter": f"original_security_term:eq:{term},security_type:eq:{kind},inflation_index_security:eq:No",
            "sort": "-auction_date", "page[size]": "12"})["data"]
        got = [(date.fromisoformat(x["auction_date"]), float(x["bid_to_cover_ratio"]))
               for x in data if x["bid_to_cover_ratio"] not in ("null", "", None)]
        d, v = got[0]
        if (TODAY - d).days > 45:
            raise Stale(f"{term} 최신 입찰 자료가 {d}까지만 있음")
        avg = sum(x for _, x in got[1:7]) / len(got[1:7])
        parts.append(f"{term} {v:.2f}배(6회 평균 {avg:.2f})")
        wins.append(1 if v > avg else 0)
        dates.append(d)
    return item(max(dates), ", ".join(parts), sum(wins) / 2, "평균 상회 여부 [자동 미 재무부]")


def cftc(dataset):
    return get_json(f"https://publicreporting.cftc.gov/resource/{dataset}.json",
                    **{"cftc_contract_market_code": "088691",
                       "$order": "report_date_as_yyyy_mm_dd DESC", "$limit": "2"})


def cot(dataset, long_key, short_key):
    rows = cftc(dataset)
    net = [int(r[long_key]) - int(r[short_key]) for r in rows]
    d = date.fromisoformat(rows[0]["report_date_as_yyyy_mm_dd"][:10])
    diff = net[0] - net[1]
    return item(d, f"{net[0]:,}계약 ({diff:+,})", score(diff, 1, 0),
                f"전주 대비 {diff:+,}계약 [자동 CFTC]")


def open_interest():
    rows = cftc("6dca-aqww")
    a, b = int(rows[0]["open_interest_all"]), int(rows[1]["open_interest_all"])
    d = date.fromisoformat(rows[0]["report_date_as_yyyy_mm_dd"][:10])
    return item(d, f"{a:,}계약", score(a - b, 1, b * 0.005),
                f"전주 {b:,} 대비 {a - b:+,}계약 [자동 CFTC]")


def ecb_rate():
    s = fred("ECBDFR")
    d, v = s[-1]
    old = next((x for _, x in reversed(s) if x != v), v)
    return item(d, f"{v:.2f}%", score(v - old, 1, 0), f"직전 변경 {old:.2f}→{v:.2f}% [자동 FRED]")


def fx():
    data = get_json("https://api.frankfurter.dev/v1/" + (TODAY - timedelta(days=45)).isoformat() + "..",
                    base="USD", symbols="EUR,JPY,GBP,CAD,SEK,CHF,KRW")["rates"]
    days = sorted(data)
    now, old = data[days[-1]], data[days[-21]]
    d, d0 = date.fromisoformat(days[-1]), date.fromisoformat(days[-21])

    def one(a, b, good_when, fmt):
        return item(d, fmt.format(a), score((a / b - 1) * 100, good_when, 0.3),
                    f"{md(d0)} {fmt.format(b)} → {md(d)} {fmt.format(a)} [자동 ECB 기준환율]")

    def dxy(r):
        return (50.14348112 * (1 / r["EUR"]) ** -0.576 * r["JPY"] ** 0.136 * (1 / r["GBP"]) ** -0.119
                * r["CAD"] ** 0.091 * r["SEK"] ** 0.042 * r["CHF"] ** 0.036)

    return {
        "2": item(d, f"DXY {dxy(now):.2f} (근사)"),
        "2-2-1": one(1 / now["EUR"], 1 / old["EUR"], 1, "{:.4f}"),
        "2-2-2": one(now["JPY"], old["JPY"], -1, "{:.2f}"),
        "2-2-3": one(1 / now["GBP"], 1 / old["GBP"], 1, "{:.4f}"),
        "2-3": one(now["KRW"], old["KRW"], 1, "{:,.2f}원"),
    }


def tips():
    d, v = fred("DFII10")[-1]
    return item(d, f"{v:.2f}%")


def gdpnow():
    d, v = fred("GDPNOW")[-1]
    return item(d, f"GDPNow {d.year}년 {(d.month + 2) // 3}분기 {v:.1f}%")


SOURCES = {
    "1": tips,
    "1-1": lambda: daily_rate("DGS10", -1),
    "1-2-1": lambda: inflation("CPIAUCNS", "CPILFENS"),
    "1-2-2": lambda: inflation("PCEPI", "PCEPILFE"),
    "1-2-3": lambda: inflation("PPIFIS"),
    "1-2-4": payrolls,
    "1-3": gdpnow,
    "1-3-3": retail,
    "1-4-1": deficit,
    "1-4-3": auctions,
    "1-5-1": lambda: daily_rate("T10YIE", 1),
    "2-1-1": ecb_rate,
    "4-2": open_interest,
    "4-3-1": lambda: cot("72hh-3qpy", "m_money_positions_long_all", "m_money_positions_short_all"),
    "4-3-2": lambda: cot("6dca-aqww", "noncomm_positions_long_all", "noncomm_positions_short_all"),
}


def parse_international(text, today):
    """국제시세 화면에서 현재 Bid·환율과 직전일 Bid·환율을 읽는다."""
    num = lambda x: float(x.replace(",", ""))
    bid = re.search(r"Bid\s*([\d,]+\.\d+)", text)
    fx_now = re.search(r"환율\(USD/₩\)\s*([\d,]+\.\d+)", text)
    rows = re.findall(r"(\d{4}-\d{2}-\d{2})\s+([\d,]+\.\d+)\s+[\d,]+\.\d+\s+[\d,]+\.\d+\s+([\d,]+\.\d+)", text)
    prev = sorted((r for r in rows if r[0] < today), reverse=True)
    if not (bid and fx_now and prev) or num(bid.group(1)) <= 0:
        return None
    return {"bid": num(bid.group(1)), "fx": num(fx_now.group(1)),
            "prev_bid": num(prev[0][1]), "prev_fx": num(prev[0][2])}


def domestic_price(bid, fx_rate, grams):
    """국내시세 = 국제 Bid(USD/t.oz)를 원화로 환산한 값의 107%."""
    return round(bid / OUNCE * fx_rate * MARKUP * grams)


def exgold():
    """한국금거래소 화면에서 시세를 읽는다. 이용 승낙을 받은 경우에만 USE_EXGOLD=1."""
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(locale="ko-KR", timezone_id="Asia/Seoul",
                                viewport={"width": 1700, "height": 1000})
        page.goto("https://www.exgold.co.kr/price/inquiry/international",
                  wait_until="networkidle", timeout=90000)
        for _ in range(30):
            got = parse_international(page.inner_text("body"), TODAY.isoformat())
            if got:
                break
            page.wait_for_timeout(1000)
        browser.close()
    if not got:
        raise RuntimeError("국제시세 Bid 를 찾지 못함")
    return got


def price_text(now, chg, decimals=0):
    prev = now - chg
    pct = chg / prev * 100 if prev else 0
    return f"{now:,.{decimals}f} ({chg:+,.{decimals}f}, {pct:+.2f}%)"


def first_number(text):
    m = re.match(r"\s*([\d,]+(?:\.\d+)?)", str(text))
    return float(m.group(1).replace(",", "")) if m else None


def notify(text):
    """텔레그램 알림. 설정이 없으면 건너뛰고, 전송에 실패해도 갱신 결과는 유지한다."""
    token, chat = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if not (token and chat):
        print("[알림] 텔레그램 설정이 없어 건너뜁니다.")
        return
    link = "https://docs.google.com/spreadsheets/d/" + os.environ["SHEET_ID"]
    try:
        r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage", timeout=30,
                          json={"chat_id": chat, "text": text + "\n" + link})
        print("[알림] 전송 완료" if r.ok else f"[알림] 전송 실패: HTTP {r.status_code}")
    except requests.RequestException as e:  # 메시지에 토큰이 섞일 수 있어 종류만 출력
        print("[알림] 전송 실패:", type(e).__name__)


# ---------------------------------------------------------------- 일간
def prepare_today():
    all_tabs = tabs()
    title = f"Day_{TODAY:%Y%m%d}"
    days = day_tabs(all_tabs)
    previous = [t for d, t in days.items() if d < TODAY]
    if title not in all_tabs:
        if not previous:
            raise SystemExit("복사할 Day_ 시트가 없습니다.")
        src = all_tabs[previous[-1]]
        api("POST", ":batchUpdate", json={"requests": [{"duplicateSheet": {
            "sourceSheetId": src["sheetId"], "newSheetName": title, "insertSheetIndex": 0}}]})
        trim(title)
    return title, previous[-1] if previous else None


def trim(title):
    """빈 행·열을 지워 셀 한도(1,000만)를 아낀다. 새로 만든 복사본에만 적용."""
    prop = tabs()[title]
    grid, sid = prop["gridProperties"], prop["sheetId"]
    keep_rows = len(read(title)) + 3
    reqs = []
    for dim, keep, total in (("ROWS", keep_rows, grid["rowCount"]), ("COLUMNS", 23, grid["columnCount"])):
        if total > keep:
            reqs.append({"deleteDimension": {"range": {
                "sheetId": sid, "dimension": dim, "startIndex": keep, "endIndex": total}}})
    if reqs:
        api("POST", ":batchUpdate", json={"requests": reqs})


def daily():
    title, prev_title = prepare_today()
    rows = read(title)
    at = find_rows(rows)
    updates, colors, failed, held = [], [], [], []

    def put(a1, value):
        updates.append({"range": f"'{title}'!{a1}", "values": [[value]]})

    results = {}
    for code, func in SOURCES.items():
        try:
            results[code] = func()
        except Stale as e:
            held.append(code)
            print(f"[보류] {code}: {e}")
        except Exception as e:  # 실패한 항목은 직전 값을 그대로 둔다
            failed.append(code)
            print(f"[실패] {code}: {e}")
    try:
        results.update(fx())
    except Exception as e:
        failed.append("환율")
        print("[실패] 환율:", e)

    for code, data in results.items():
        if code not in at:
            continue
        n = at[code] + 1
        put(f"J{n}", data["date"])
        put(f"K{n}", data["value"])
        if data["signal"] is not None:
            put(f"T{n}", data["signal"])
            put(f"W{n}", data["reason"])

    if os.environ.get("USE_EXGOLD") == "1":
        try:
            p = exgold()
            values = {"intl": (p["bid"], p["bid"] - p["prev_bid"], 2)}
            for key, grams in (("don", 3.75), ("gram", 1)):
                now = domestic_price(p["bid"], p["fx"], grams)
                values[key] = (now, now - domestic_price(p["prev_bid"], p["prev_fx"], grams), 0)
            for key, (now, chg, dec) in values.items():
                n = at[key] + 1
                put(f"J{n}", md(TODAY))
                put(f"K{n}", price_text(now, chg, dec))
                colors.append((at[key], RED if chg > 0 else BLUE if chg < 0 else BLACK))
        except Exception as e:
            failed.append("금 시세")
            print("[실패] 금 시세:", e)

    note = f"업데이트: {NOW:%Y-%m-%d %H:%M} (KST)"
    if failed:
        note += " / 실패(직전 값 유지): " + ", ".join(failed)
    if held:
        note += " / 보류(자료 지연): " + ", ".join(held)
    put("F2", note)
    api("POST", "/values:batchUpdate", json={"valueInputOption": "RAW", "data": updates})

    if colors:
        sid = tabs()[title]["sheetId"]
        api("POST", ":batchUpdate", json={"requests": [{"repeatCell": {
            "range": {"sheetId": sid, "startRowIndex": r, "endRowIndex": r + 1,
                      "startColumnIndex": 10, "endColumnIndex": 11},
            "cell": {"userEnteredFormat": {"textFormat": {"foregroundColor": c}}},
            "fields": "userEnteredFormat.textFormat.foregroundColor"}} for r, c in colors]})
    print(f"{title}: {len(results)}개 항목 갱신, 실패 {len(failed)}건")
    if len(results) < 5:
        sys.exit(1)
    after = read(title)
    lines = [f"{'⚠️' if failed else '✅'} 금 시세 전망 일간 업데이트 ({NOW:%m/%d %H:%M})",
             f"전망: {cell(after, 0, 21)} / 지수 {cell(after, 1, 21)}",
             f"갱신 {len(results)}개 항목"]
    if failed:
        lines.append("실패(직전 값 유지): " + ", ".join(failed))
    if held:
        lines.append("보류(자료 지연): " + ", ".join(held))
    notify("\n".join(lines))


# ---------------------------------------------------------------- 주간·월간
def summary(prefix, start):
    days = {d: t for d, t in day_tabs(tabs()).items() if start <= d <= TODAY}
    if not days:
        raise SystemExit("기간 안에 Day_ 시트가 없습니다.")
    data = {d: read(t) for d, t in days.items()}
    at = {d: find_rows(r) for d, r in data.items()}
    first, last = min(data), max(data)

    out = [[f"{prefix} 종합 ({first} ~ {last})"], [],
           ["금 시세", "시작", "끝", "증감", "증감률", "평균", "최고", "최저"]]
    for key, label in (("intl", "국제 (USD/t.oz)"), ("don", "국내 (원/돈)"), ("gram", "국내 (원/g)")):
        v = [first_number(cell(data[d], at[d][key], 10)) for d in data]
        v = [x for x in v if x is not None]
        if v:
            out.append([label, v[0], v[-1], round(v[-1] - v[0], 2),
                        f"{(v[-1] / v[0] - 1) * 100:+.2f}%", round(sum(v) / len(v), 2), max(v), min(v)])

    out += [[], ["날짜", "전망", "전망 지수", "국제시세", "국내시세(돈)"]]
    for d, r in data.items():
        out.append([d.isoformat(), cell(r, 0, 21), cell(r, 1, 21),
                    cell(r, at[d]["intl"], 10), cell(r, at[d]["don"], 10)])

    out += [[], ["번호", "지표", "시작 값", "끝 값", "시작 신호", "끝 신호", "판정 근거"]]
    for code, i in at[last].items():
        if code in ("intl", "don", "gram") or code not in at[first]:
            continue
        j = at[first][code]
        s0, s1 = cell(data[first], j, 19), cell(data[last], i, 19)
        v0, v1 = cell(data[first], j, 10), cell(data[last], i, 10)
        if s0 != s1 or v0 != v1:
            name = next((cell(data[last], i, c) for c in (5, 4, 3) if cell(data[last], i, c)), "")
            out.append([code, name, v0, v1, s0, s1, cell(data[last], i, 22)])

    title = f"{prefix}_{TODAY:%Y%m%d}"
    if title not in tabs():
        api("POST", ":batchUpdate", json={"requests": [{"addSheet": {"properties": {
            "title": title, "index": 0,
            "gridProperties": {"rowCount": len(out) + 10, "columnCount": 8}}}}]})
    api("POST", f"/values/'{title}'!A1:H{len(out) + 10}:clear", json={})
    api("PUT", f"/values/'{title}'!A1", params={"valueInputOption": "RAW"}, json={"values": out})
    print(f"{title} 작성: {len(data)}일치")
    notify(f"✅ {title} 종합 시트 작성 완료 ({len(data)}일치)")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["daily", "weekly", "monthly"], default="daily")
    ap.add_argument("--force", action="store_true", help="말일이 아니어도 월간 실행")
    args = ap.parse_args()
    if args.mode == "daily":
        daily()
    elif args.mode == "weekly":
        summary("Week", TODAY - timedelta(days=TODAY.weekday()))
    elif (TODAY + timedelta(days=1)).day == 1 or args.force:
        summary("Month", TODAY.replace(day=1))
    else:
        print("말일이 아니므로 건너뜁니다.")


if __name__ == "__main__":
    main()
