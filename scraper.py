import os
import json
import re
from datetime import datetime, timedelta
from playwright.sync_api import sync_playwright
import gspread
from google.oauth2.service_account import Credentials

# 1. 구글 시트 연결
SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]
creds_dict = json.loads(os.environ["GOOGLE_CREDENTIALS_JSON"])
creds = Credentials.from_service_account_info(creds_dict, scopes=SCOPES)
gc = gspread.authorize(creds)

SHEET_URL = os.environ["SHEET_URL"]
ws = gc.open_by_url(SHEET_URL).worksheet("전체 공고")

# 기존 공고 중복 체크 (법인명 + 공고명 기준)
existing_rows = ws.get_all_values()[1:]
existing_keys = {(r[3].strip(), r[4].strip()) for r in existing_rows if len(r) >= 5}

TODAY_DT = datetime.now()
TODAY = TODAY_DT.strftime("%Y-%m-%d")


def dday_to_date(dday_str: str) -> str:
    """D-5 같은 표기를 실제 마감 날짜(YYYY-MM-DD (D-5))로 변환"""
    m = re.search(r"D-(\d+)", dday_str)
    if m:
        days = int(m.group(1))
        target = (TODAY_DT + timedelta(days=days)).strftime("%Y-%m-%d")
        return f"{target} ({dday_str})"
    return dday_str


def scrape_hbmons():
    """회법몬(hbmons.com)에서 진행 중인 인턴 및 파트타임 공고 전체 수집"""
    results = []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page(locale="ko-KR")
        page.goto("https://hbmons.com/", wait_until="networkidle", timeout=60000)
        page.wait_for_timeout(3000)

        # 메인 공고 리스트 카드 추출 (MM-DD|법인명|D-숫자 또는 상설 패턴)
        items = page.evaluate("""
            () => {
                const metaRegex = /\\d{2}-\\d{2}\\s*\\|\\s*[^|]+\\s*\\|\\s*(D-\\d+|상설|상시)/;
                const candidates = Array.from(document.querySelectorAll('a, div, li, article'));
                const matched = [];

                for (const el of candidates) {
                    const text = (el.innerText || '').trim();
                    if (!text || text.length > 350) continue;
                    if (!metaRegex.test(text)) continue;

                    // 하위 요소 중에 같은 패턴을 가진 더 작은 카드가 있으면 부모는 건너뜀
                    const hasSmallerChild = Array.from(el.querySelectorAll('a, div, li, article')).some(child => {
                        const ct = (child.innerText || '').trim();
                        return ct.length > 0 && ct.length < text.length && metaRegex.test(ct);
                    });
                    if (hasSmallerChild) continue;

                    // 링크 추출
                    let href = '';
                    if (el.tagName === 'A' && el.href) {
                        href = el.href;
                    } else {
                        const a = el.querySelector('a[href^="http"]') || el.closest('a[href^="http"]');
                        if (a) href = a.href;
                    }

                    matched.push({ text, href });
                }
                return matched;
            }
        """)
        browser.close()

    seen = set()
    for item in items:
        lines = [line.strip() for line in item["text"].splitlines() if line.strip()]
        if len(lines) < 2:
            continue

        # 메타 줄 (예: 12-03|삼정KPMG|D-8) 찾기
        meta_idx = -1
        for i, line in enumerate(lines):
            if "|" in line and re.search(r"\d{2}-\d{2}\s*\|", line):
                meta_idx = i
                break
        if meta_idx == -1:
            continue

        meta_parts = [p.strip() for p in lines[meta_idx].split("|")]
        if len(meta_parts) < 3:
            continue

        firm = meta_parts[1]
        dday = meta_parts[2]

        # 태그/구분 판별 (메타 줄 이전의 앞부분 텍스트 기준)
        head_text = " ".join(lines[:meta_idx])
        if "파트" in head_text or "part" in head_text.lower():
            job_type = "파트타임"
        elif "인턴" in head_text or "intern" in head_text.lower():
            job_type = "인턴"
        else:
            continue  # 정규직, 일반 계약직 제외

        # 공고명 추출 (메타 줄 바로 윗줄 또는 가장 긴 줄)
        title_candidates = [l for l in lines[:meta_idx] if len(l) >= 5]
        title = title_candidates[-1] if title_candidates else lines[0]

        # 공고명 안에 기간(예: 2026.12.21~'27.2.12)이 적혀 있으면 추출
        period_m = re.search(r"(\d{2,4}[./-]\d{1,2}[./-]\d{1,2}\s*[~-]\s*['’]?\d{2,4}[./-]\d{1,2}[./-]\d{1,2}|\d+개월)", title)
        period = period_m.group(1) if period_m else "공고 상세 확인"

        key = (firm, title)
        if key in seen:
            continue
        seen.add(key)

        link = item["href"] if item["href"] and item["href"].startswith("http") else "https://hbmons.com/"
        safe_link = link.replace('"', '""')

        results.append({
            "type": job_type,
            "firm": firm,
            "title": title,
            "deadline": dday_to_date(dday),
            "period": period,
            "source": "회법몬",
            "link_formula": f'=HYPERLINK("{safe_link}", "{safe_link}")',
        })

    return results


def main():
    all_jobs = scrape_hbmons()
    new_rows = []

    for job in all_jobs:
        key = (job["firm"], job["title"])
        if key in existing_keys:
            continue
        existing_keys.add(key)
        new_rows.append([
            False,
            False,
            job["type"],
            job["firm"],
            job["title"],
            job["deadline"],
            job["period"],
            job["source"],
            job["link_formula"],
            TODAY,
        ])

    if new_rows:
        next_row = len(existing_rows) + 2
        ws.update(
            range_name=f"A{next_row}",
            values=new_rows,
            value_input_option="USER_ENTERED",
        )
        print(f"회법몬 신규 공고 {len(new_rows)}건 추가 완료")
    else:
        print("신규 공고 없음 (수집된 총 공고 수:", len(all_jobs), ")")


if __name__ == "__main__":
    main()
