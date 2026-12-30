#!/usr/bin/env python3
"""
고용노동부 · 안전보건공단(KOSHA) 산업안전 최신정보 자동 수집 스크립트
GitHub Actions에서 매일 자동 실행되어 루트 경로의 feed.json을 갱신합니다.
"""

import datetime
import email.utils
import hashlib
import html
import json
import os
import re
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

KST = datetime.timezone(datetime.timedelta(hours=9))
ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUTPUT_PATH = os.path.join(ROOT_DIR, "feed.json")

SOURCES = [
    {
        "name": "고용노동부(정책브리핑)",
        "url": "https://www.korea.kr/rss/dept_moel.xml",
        "filter_safety": True,
    },
    {
        "name": "고용노동부 뉴스",
        "url": "https://news.google.com/rss/search?q="
        + urllib.parse.quote("고용노동부 (산업안전 OR 중대재해 OR 위험성평가 OR 안전보건)")
        + "&hl=ko&gl=KR&ceid=KR:ko",
        "filter_safety": False,
    },
    {
        "name": "안전보건공단(KOSHA)",
        "url": "https://news.google.com/rss/search?q="
        + urllib.parse.quote("(안전보건공단 OR KOSHA) (산업안전 OR 중대재해 OR 재해예방 OR 안전점검)")
        + "&hl=ko&gl=KR&ceid=KR:ko",
        "filter_safety": False,
    },
]

SAFETY_KEYWORDS = [
    "안전", "재해", "산재", "위험성평가", "중대재해", "추락", "끼임", "질식",
    "화재", "폭발", "MSDS", "화학물질", "지게차", "건설현장", "제조업",
    "한파", "폭염", "온열", "한랭", "TBM", "보호구", "안전보건", "감독",
]

URGENT_KEYWORDS = [
    "경보", "긴급", "중대재해", "과태료", "사망", "질식", "폭발", "대형화재", "추락", "주의보",
]


def strip_html(text: str) -> str:
    if not text:
        return ""
    text = html.unescape(text)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def parse_pub_date(raw_date: str) -> str:
    if not raw_date:
        return datetime.datetime.now(KST).strftime("%Y-%m-%d")
    try:
        dt = email.utils.parsedate_to_datetime(raw_date)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.timezone.utc)
        return dt.astimezone(KST).strftime("%Y-%m-%d")
    except Exception:
        m = re.search(r"(\d{4})[-./](\d{1,2})[-./](\d{1,2})", raw_date)
        if m:
            return f"{int(m.group(1)):04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
        return datetime.datetime.now(KST).strftime("%Y-%m-%d")


def classify_category(title: str, summary: str) -> str:
    text = f"{title} {summary}"
    if any(k in text for k in ["동절기", "한파", "한랭", "폭염", "온열", "장마", "태풍", "호우", "결빙", "갈탄", "열풍기"]):
        return "계절안전"
    if any(k in text for k in ["지게차", "크레인", "프레스", "컨베이어", "로봇", "기계", "설비", "LOTO", "끼임", "감전"]):
        return "기계·설비"
    if any(k in text for k in ["사고", "사망", "추락", "붕괴", "화재", "폭발", "질식", "매몰", "속보", "사이렌", "중대재해"]):
        return "사고예방속보"
    return "법령·제도"


def classify_industry(title: str, summary: str) -> str:
    text = f"{title} {summary}"
    if any(k in text for k in ["건설", "현장", "지붕", "비계", "굴착", "콘크리트", "양생", "타워크레인", "건축"]):
        return "건설업"
    if any(k in text for k in ["제조", "공장", "프레스", "컨베이어", "화학", "MSDS", "로봇", "조선", "철강"]):
        return "제조업"
    return "물류/공통"


def build_actions(category: str) -> list:
    mapping = {
        "계절안전": [
            "기상특보(한파·폭염·강풍) 확인 및 옥외·밀폐작업 안전수칙 현장 공유",
            "작업 전 TBM 시 계절성 취약요인 및 작업자 건강상태 점검",
            "비상 대응장비(가스농도측정기·소화기·응급키트) 정상 비치 확인",
        ],
        "기계·설비": [
            "설비 정비·청소·점검 시 운전 정지 및 LOTO(잠금·표지판) 철저 이행",
            "방호장치·비상정지스위치·후방경보장치 등 일일 가동 전 점검 실시",
            "작업반경 내 출입통제 및 보행자·장비 동선 분리 준수",
        ],
        "사고예방속보": [
            "동종·유사 재해 사례를 당일 TBM에 즉시 전파하고 현장 위험요인 재점검",
            "고위험 작업(고소·화기·밀폐·중장비) 작업허가서 및 안전조치 이행 확인",
            "개인보호구(안전모·안전대·방독마스크 등) 착용 및 상태 점검 철저",
        ],
        "법령·제도": [
            "개정 법령·지침 핵심 내용 확인 및 사업장 안전보건관리규정 반영 여부 검토",
            "위험성평가·안전보건교육·점검 기록 등 법정 증빙 서류 최신화",
            "관리감독자 및 현장 근로자 대상 주요 변경사항 교육 실시",
        ],
    }
    return mapping.get(category, mapping["법령·제도"])


def fetch_rss(source: dict) -> list:
    req = urllib.request.Request(
        source["url"],
        headers={
            "User-Agent": "Mozilla/5.0 (compatible; JungbuSafetyBot/1.0; +https://github.com)"
        },
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        xml_bytes = resp.read()

    root = ET.fromstring(xml_bytes)
    results = []

    for item in root.findall(".//item"):
        raw_title = strip_html(item.findtext("title") or "")
        link = (item.findtext("link") or "").strip()
        raw_desc = strip_html(item.findtext("description") or "")
        pub_date = parse_pub_date(item.findtext("pubDate") or "")

        if not raw_title:
            continue

        # 구글 뉴스 제목 끝의 ' - 언론사명' 분리
        source_label = source["name"]
        title = raw_title
        if " - " in raw_title and "news.google.com" in source["url"]:
            parts = raw_title.rsplit(" - ", 1)
            if len(parts[0]) >= 8:
                title = parts[0].strip()
                source_label = f"{source['name']} · {parts[1].strip()}"

        if source.get("filter_safety"):
            if not any(k in f"{title} {raw_desc}" for k in SAFETY_KEYWORDS):
                continue

        summary = raw_desc if len(raw_desc) >= 20 else f"{title} 관련 최신 산업안전 소식입니다. 아래 원문 보기에서 세부 내용을 확인하세요."
        if len(summary) > 220:
            summary = summary[:217].rstrip() + "..."

        category = classify_category(title, summary)
        industry = classify_industry(title, summary)
        urgent = any(k in title for k in URGENT_KEYWORDS)
        item_id = "auto-" + hashlib.md5(f"{title}|{pub_date}".encode("utf-8")).hexdigest()[:10]

        results.append(
            {
                "id": item_id,
                "title": title,
                "category": category,
                "industry": industry,
                "date": pub_date,
                "source": source_label,
                "urgent": urgent,
                "summary": summary,
                "actions": build_actions(category),
                "url": link,
            }
        )

    return results


def load_existing_items() -> list:
    if os.path.exists(OUTPUT_PATH):
        try:
            with open(OUTPUT_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
                return data.get("items", [])
        except Exception:
            pass
    return []


def main():
    collected = []
    success_sources = 0

    for src in SOURCES:
        try:
            items = fetch_rss(src)
            print(f"[OK] {src['name']}: {len(items)} items")
            collected.extend(items)
            if items:
                success_sources += 1
        except Exception as e:
            print(f"[WARN] {src['name']} failed: {e}")

    # 제목 기준 중복 제거
    seen = set()
    unique_items = []
    for it in sorted(collected, key=lambda x: x["date"], reverse=True):
        norm = re.sub(r"\W+", "", it["title"]).lower()
        if norm in seen:
            continue
        seen.add(norm)
        unique_items.append(it)

    # 수집 결과가 너무 적으면 기존 항목으로 보완
    if len(unique_items) < 5:
        for old in load_existing_items():
            norm = re.sub(r"\W+", "", old.get("title", "")).lower()
            if norm and norm not in seen:
                seen.add(norm)
                unique_items.append(old)

    final_items = unique_items[:24]
    now_kst = datetime.datetime.now(KST).strftime("%Y-%m-%d %H:%M KST")

    # 최신 긴급 항목이 있으면 상단 배너 문구 자동 반영
    urgent_item = next((i for i in final_items if i.get("urgent")), None)
    banner_text = (
        urgent_item["title"]
        if urgent_item
        else "동절기 건설현장 갈탄·열풍기 일산화탄소(CO) 질식 및 용접 불티 화재 경보 발령"
    )

    payload = {
        "updatedAt": now_kst,
        "sourceCount": success_sources,
        "banner": {
            "badge": "최신경보",
            "text": banner_text,
            "subBadge": "자동수집",
            "subText": f"고용노동부·안전보건공단 최신정보 ({now_kst})",
        },
        "items": final_items,
    }

    with open(OUTPUT_PATH, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)

    print(f"Saved {len(final_items)} items to {OUTPUT_PATH} at {now_kst}")


if __name__ == "__main__":
    main()
