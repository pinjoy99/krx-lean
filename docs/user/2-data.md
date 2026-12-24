# 2. Keys and data

krx-lean doesn't ship data. You download it from the official sources with your own free keys
(approval can take a day, so start here early). **A KRX key is required** for real data:
without one there are no prices and no KOSPI 200 index, which every template uses as its
benchmark. While you wait, you can try everything on [synthetic demo data](demo.md).

## KRX Open API key (required: prices and indices)

1. Sign up at <https://openapi.krx.co.kr/> (**회원가입**) and log in.
2. **마이페이지 → API 인증키 신청**: request a key (40 letters and digits).
3. Under **서비스 이용**, open each service below, click **API 이용신청**, and choose **12M**:

   | Category | Service | Gives |
   |---|---|---|
   | 주식 | 유가증권 일별매매정보 | KOSPI daily prices |
   | 증권상품 | ETF 일별매매정보 | ETF daily prices |
   | 지수 | KOSPI 시리즈 일별시세정보 | KOSPI, KOSPI 200 and the rest of the family |
   | 주식 | 유가증권 종목기본정보 | ISIN, listing date, share class (optional) |
   | 주식 | 코스닥 일별매매정보 | KOSDAQ daily prices (only if you want KOSDAQ) |
   | 지수 | KOSDAQ 시리즈 일별시세정보 | KOSDAQ, KOSDAQ 150 and the rest of the family (with KOSDAQ) |
   | 주식 | 코스닥 종목기본정보 | KOSDAQ ISIN, listing date, share class (optional) |

   KOSDAQ is optional: without its services everything works for KOSPI and ETFs, and
   `krx-lean all` says `KOSDAQ … skipped`. Approve them later and run `klean update data` again to
   add KOSDAQ.

4. Approval usually takes up to a day (**마이페이지 → 이용현황**).
   `401 Unauthorized Key` = the key is wrong; `401 Unauthorized API Call` = that service isn't
   approved yet.

## data.go.kr key (recommended: dividends)

Without it prices are adjusted for splits and rights issues but **not for dividends**.

1. Sign up at <https://www.data.go.kr/> and log in.
2. Apply (**활용신청**, usually approved at once) for:
   - 금융위원회_주식배당정보 — <https://www.data.go.kr/data/15043284/openapi.do>
   - 금융위원회_주식권리일정정보 (optional, corporate-action dates) — <https://www.data.go.kr/data/15059609/openapi.do>
3. **마이페이지 → 데이터활용 → Open API → 활용신청 현황**: copy the **일반 인증키 (Decoding)**.
   A new key can take about an hour to start working.

## Index members (KOSPI 200 / KOSPI 100)

The KRX Open API has index levels but not which stocks are in an index. KRX's data site
(data.krx.co.kr) has the **KOSPI 200 and KOSPI 100 members for every trading day since
2014-05-02**. With them a strategy can trade "the KOSPI 100 as it was that day" instead of
approximating it by market cap.

**No key or login is needed from 2026-12-25**: KRX's notice says its statistics screens are open
to everyone again from that day (and it deletes the member accounts of people who never bought a
data product). From December 2025 until then the site answered only logged-in users; for those
days klean logs in with a free member account if `KRX_ID` and `KRX_PW` are in the key file
below (a KRX ID and password: the Naver / Kakao simple logins give klean nothing to log in with).
klean always asks without a login first, so the two lines can stay or go.

The data belongs to KRX: keep it for your own research. KRX put the site behind a login because
bots overloaded it, so klean asks slowly (one request a second) and only for days it doesn't have.

## Store the keys

Keys are read from environment variables only. Keep them in a file only you can read, outside
the repository and the workspace:

```bash
mkdir -p ~/.config && touch ~/.config/krx-lean.env && chmod 600 ~/.config/krx-lean.env
nano ~/.config/krx-lean.env
```

```bash
KRX_API_KEY=your-krx-key
DATA_GO_KR_KEY=your-data-go-kr-decoding-key
KRX_ID=your-data-krx-co-kr-id            # only before 2026-12-25: index members
KRX_PW=your-data-krx-co-kr-password
```

(Later, only if you paper-trade on a Korea Investment or a Kiwoom 모의투자 account, its keys go in
the same file: `KIS_PAPER_APP_KEY`, `KIS_PAPER_APP_SECRET`, `KIS_PAPER_ACCOUNT`, or
`KIWOOM_PAPER_APP_KEY`, `KIWOOM_PAPER_SECRET_KEY`; see
[5. Tools](5-tools.md#kis-paper-a-korea-investment-모의투자-paper-account).)

Load them into a shell before downloading:

```bash
set -a; . ~/.config/krx-lean.env; set +a
```

Never put keys in code, notebooks or commits. If a key is exposed, reissue it on the site.

## First download and build

```bash
krx-lean --root ~/krx-data all
```

This downloads KOSPI and ETF daily prices and the KOSPI index family from 2010-01-04, the same
for KOSDAQ if your key has its services, the dividend table (if `DATA_GO_KR_KEY` is set), and
builds everything LEAN needs under `~/krx-data/lean/`. The first run makes about 13,000 calls
and takes **1.5–2 hours** (about 22,000 calls and 3 hours with KOSDAQ); later runs
fetch only new days. It's resumable: if it stops (a quota, or `network error, stopping (re-run
the same command to resume)`), run the same command again.

Optional extras:

```bash
krx-lean --root ~/krx-data krx-info     # security master: ISIN, share class, par value
krx-lean --root ~/krx-data rights       # corporate-action dates (15–25 min)
krx-lean --root ~/krx-data krx-members  # KOSPI 200 / 100 members since 2014 (about 2 hours)
krx-lean --root ~/krx-data build        # rebuild after the extras
```

## Before KRX's Open API ends (2027-01-29)

`klean update archive` can keep a copy of KRX data that klean doesn't use yet: futures, index options,
derivatives indices (with the volatility index), KRX-series and bond indices, government bonds and
gold for 2010–2019, and a security master (listing date, share class, par value) for each month.

```bash
klean update archive --check                    # which services your key has (saves nothing)
klean update archive                            # what would be downloaded (downloads nothing)
klean update archive --krx-allows-later-use     # download; run it again the next day to go on
```

KRX's [terms](https://openapi.krx.co.kr/contents/OPP/INFO/OPPINFO002.jsp), article 11(3), say its
data can't be used once the agreement has ended. Ask KRX (`krxdata@krx.co.kr`) first, and use the
last form only if it confirms that you may. Each service needs its own approval on the KRX site.
About 17,000 requests in all, at most 9,000 a day (KRX allows 10,000), so two days. The files go to
`raw/krx_archive/` in the data root; no backtest uses them yet.

## Check the data

```bash
column -s, -t < ~/krx-data/securities.csv | head        # securities with their first/last dates
grep -E '^(20180503|20180504)' ~/krx-data/ohlcv/005930.csv   # Samsung 50:1 split: 2,650,000 → 51,900
ls ~/krx-data/lean/index/krx/daily/                           # kospi.zip, kospi200.zip (benchmarks)
```

(The Samsung check needs the full download from 2010.)

In a klean workspace, `klean update members` does the members download, rebuilds and installs.
The first run takes about two hours (two indices × about 3,100 trading days, one request a
second); stop it with Ctrl-C any time and run it again to continue. After that, every `klean
update data` fetches the last month's members too.

The data folder (`~/krx-data`):

| Folder / file | Content |
|---|---|
| `raw/` | the downloads, exactly as received (everything else is rebuilt from it) |
| `lean/` | LEAN's format: `equity/krx/{daily, factor_files, map_files, universe}`, `index/krx/daily` |
| `ohlcv/`, `index/` | plain CSVs per security / index, for your own research |
| `securities.csv` | code → market (KOSPI / KOSDAQ / ETF), listing span |
| `dividends.csv`, `factor_events.csv` | dividends used, and every price adjustment (audit trail) |

Next: [3. Workspace and first backtest](3-first-backtest.md).
