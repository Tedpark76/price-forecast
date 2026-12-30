# price-forecast

구글 시트 "금 시세 전망 주요지표"를 GitHub Actions 로 갱신합니다. JSON 키는 쓰지 않습니다.

## 설정 (한 번만)
1. `setup_gcloud.sh` 내용을 Google Cloud Shell 에 붙여 넣어 실행합니다.
2. 저장소 Settings → Secrets and variables → Actions → **Variables** 탭에 `WIF_PROVIDER` 를 만들고, 스크립트가 마지막에 출력한 값을 넣습니다.
3. 구글 시트 [공유]에서 `price-forecast@project-0e073c66-9c7f-4147-80a.iam.gserviceaccount.com` 을 편집자로 추가합니다.
4. Actions 탭 → gold-sheet → Run workflow (daily) 로 시험합니다.

선택: Secrets 에 `FRED_API_KEY` (없으면 공개 CSV 사용).
선택: Variables 에 `USE_EXGOLD` = `1` (한국금거래소의 이용 승낙을 받은 뒤에만. 이용약관 제15조 3항은 사전 승낙 없는 복사를 금지).

## 정시 실행 (cron-job.org, 시간대 Asia/Seoul)
- 주소(POST): `https://api.github.com/repos/Tedpark76/price-forecast/actions/workflows/update.yml/dispatches`
- 헤더: `Authorization: Bearer <토큰>`, `Accept: application/vnd.github+json`
- 토큰: 이 저장소만, Actions 읽기·쓰기 권한의 fine-grained token

| 작업 | 일정 | 본문 |
|---|---|---|
| 일간 | 매일 08:00 | `{"ref":"main","inputs":{"mode":"daily"}}` |
| 주간 | 금요일 12:00 | `{"ref":"main","inputs":{"mode":"weekly"}}` |
| 월간 | 28~31일 12:00 | `{"ref":"main","inputs":{"mode":"monthly"}}` |

## 자동/수동 구분
- 자동: 1, 1-1, 1-2-1~4, 1-3, 1-3-3, 1-4-1, 1-4-3, 1-5-1, 2, 2-1-1, 2-2-1~3, 2-3, 4-2, 4-3-1, 4-3-2
- 수동(직전 값 유지): 1-2 연준 전망, PMI, 1-4-2 차입계획, 미시간대, 2-1-2 일본은행, ETF(3번대), 4-1 거래량, 중앙은행(5번대)
- 금 시세: USE_EXGOLD=1 일 때만 자동

## 신호 규칙 (1 유리, 0.5 중립, 0 불리)
- 10년물·BEI: 10거래일 전 대비 (±0.03%p 이내 0.5)
- 물가: 전년비가 전월보다 둔화하면 1
- 고용: 직전 3개월 평균보다 적으면 1 (±2만 명 0.5)
- 환율: 20영업일 전 대비 (±0.3% 이내 0.5)
- 선물: 전주 대비 증가하면 1
- 응찰률: 10년·30년이 6회 평균 상회하면 1, 하나면 0.5
