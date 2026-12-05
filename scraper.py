import os
import json
import re
from datetime import datetime
import requests
from bs4 import BeautifulSoup
import gspread
from google.oauth2.service_account import Credentials

# 1. 구글 시트 연결
SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]
creds_dict = json.loads(os.environ["GOOGLE_CREDENTIALS_JSON"])
creds = Credentials.from_service_account_info(creds_dict, scopes=SCOPES)
gc = gspread.authorize(creds)

SHEET_URL = os.environ["SHEET_URL"]
ws = gc.open_by_url(SHEET_URL).worksheet("전체 공고")

# 기존 공고 중복 체크용 (공고명 + 법인명 기준)
existing_rows = ws.get_all_values()[1:]
existing_keys = {(r[3].strip(), r[4].strip()) for r in existing_rows if len(r) >= 5}

HEADERS = {"User-Agent": "Mozilla/5.0"}
TODAY = datetime.now().strftime("%Y-%m-%d")


def classify_type(title: str) -> str:
    lower = title.lower()
    if any(k in lower for k in ["파트", "part", "단기", "기말감사"]):
        return "파트타임"
    if any(k in lower for k in ["인턴", "intern", "체험형", "조회서"]):
        return "인턴"
    return "기타"


def scrape_kicpa():
    """한국공인회계사회(KICPA) 구인게시판 (로컬 + 빅4 파트타임/수습 포함)"""
    url = "https://www.kicpa.or.kr/home/jobOffrSrchNewGnrl/list.face?listCnt=30&ijEmpSep=all&"
    res = requests.get(url, headers=HEADERS, timeout=15)
    soup = BeautifulSoup(res.text, "html.parser")
    results = []

    for tr in soup.select("table tbody tr"):
        tds = tr.select("td")
        if len(tds) < 4:
            continue
        title_el = tr.select_one("a")
        if not title_el:
            continue
        title = title_el.get_text(strip=True)
        job_type = classify_type(title)
        if job_type == "기타":
            continue  # 정규직만 뽑는 공고는 제외

        # 법인명 추출 (대괄호 안 텍스트 우선)
        m = re.search(r"\[(.*?)\]", title)
        firm = m.group(1).strip() if m else tds[2].get_text(strip=True)
        link = "https://www.kicpa.or.kr/home/jobOffrSrchNewGnrl/list.face?listCnt=30&ijEmpSep=all&"

        results.append({
            "type": job_type,
            "firm": firm,
            "title": title,
            "deadline": "공고 확인 (KICPA)",
            "period": "공고 확인 필요",
            "source": "한국공인회계사회(KICPA)",
            "link": link,
        })
    return results


def scrape_saramin():
    """사람인 회계법인 인턴 / 파트타임 검색"""
    queries = ["회계법인 인턴", "회계법인 파트타임", "회계법인 조회서"]
    results = []
    seen = set()

    for q in queries:
        url = f"https://www.saramin.co.kr/zf_user/search/recruit?searchword={q}&recruitSort=reg_dt"
        res = requests.get(url, headers=HEADERS, timeout=15)
        soup = BeautifulSoup(res.text, "html.parser")

        for item in soup.select(".item_recruit"):
            title_el = item.select_one(".job_tit a")
            corp_el = item.select_one(".corp_name a")
            date_el = item.select_one(".job_date .date")
            if not (title_el and corp_el):
                continue

            firm = corp_el.get_text(strip=True)
            if "회계법인" not in firm and "회계" not in firm:
                continue

            title = title_el.get_text(strip=True)
            job_type = classify_type(title)
            if job_type == "기타":
                continue

            key = (firm, title)
            if key in seen:
                continue
            seen.add(key)

            href = title_el.get("href", "")
            link = f"https://www.saramin.co.kr{href}" if href.startswith("/") else href
            deadline = date_el.get_text(strip=True) if date_el else "채용시 마감"

            results.append({
                "type": job_type,
                "firm": firm,
                "title": title,
                "deadline": deadline,
                "period": "공고 상세 확인",
                "source": "사람인",
                "link": link,
            })
    return results


def main():
    all_jobs = scrape_kicpa() + scrape_saramin()
    new_rows = []

    for job in all_jobs:
        key = (job["firm"], job["title"])
        if key in existing_keys:
            continue
        existing_keys.add(key)
        # A열(지원 완료), B열(지원 제외)는 FALSE로 추가 -> 자동으로 파란색 표시
        new_rows.append([
            False,
            False,
            job["type"],
            job["firm"],
            job["title"],
            job["deadline"],
            job["period"],
            job["source"],
            job["link"],
            TODAY,
        ])

    if new_rows:
        # 현재 데이터가 채워진 마지막 행 다음 줄에 삽입 (체크박스 서식 유지)
        next_row = len(existing_rows) + 2
        ws.update(f"A{next_row}", new_rows, value_input_option="USER_ENTERED")
        print(f"신규 공고 {len(new_rows)}건 추가 완료")
    else:
        print("신규 공고 없음")


if __name__ == "__main__":
    main()
