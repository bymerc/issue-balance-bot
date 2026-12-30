"""Collect balanced Korean & Global news across outlets/categories,
cross-outlet buzz clustering, and Stage-2 full-pool + snippet enrichment.
"""
from __future__ import annotations

import html
import json
import re
import urllib.parse
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any

try:
    import feedparser
except ImportError:  # Allow local execution without pip-installing feedparser
    feedparser = None  # type: ignore[assignment]
import requests

from issue_selector import evaluate_and_rank_clusters

KST = timezone(timedelta(hours=9))
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; IssueBalanceBot/1.0)"}

CATEGORIES = ("정치", "경제·부동산", "사회·교육·노동", "IT·생활·국제")

# Verified live Korean RSS feeds balanced across 4 categories & editorial leanings (52 feeds):
# (source_name, outlet_group, category, url)
RSS_FEEDS: list[tuple[str, str, str, str]] = [
    # 1) 정치 (종합 1 / 통신·방송 4 / 보수·중도보수 3 / 진보·중도진보 3 = 11)
    ("구글뉴스-정치", "종합", "정치", "https://news.google.com/rss/headlines/section/topic/POLITICS?hl=ko&gl=KR&ceid=KR:ko"),
    ("연합뉴스-정치", "통신/방송", "정치", "https://www.yna.co.kr/rss/politics.xml"),
    ("뉴시스-정치", "통신/방송", "정치", "https://www.newsis.com/RSS/politics.xml"),
    ("SBS-정치", "통신/방송", "정치", "https://news.sbs.co.kr/news/SectionRssFeed.do?sectionId=01&plink=RSSREADER"),
    ("JTBC-정치", "통신/방송", "정치", "https://news-ex.jtbc.co.kr/v1/get/rss/section/10"),
    ("동아일보-정치", "보수", "정치", "https://rss.donga.com/politics.xml"),
    ("조선일보-정치", "보수", "정치", "https://www.chosun.com/arc/outboundfeeds/rss/category/politics/?outputType=xml"),
    ("국민일보-정치", "보수", "정치", "https://www.kmib.co.kr/rss/data/kmibPolRss.xml"),
    ("한겨레-정치", "진보", "정치", "https://www.hani.co.kr/rss/politics/"),
    ("경향신문-정치", "진보", "정치", "https://www.khan.co.kr/rss/rssdata/politic_news.xml"),
    ("오마이뉴스-정치", "진보", "정치", "https://rss.ohmynews.com/rss/politics.xml"),
    # 2) 경제·부동산 (종합 1 / 통신·방송 3 / 경제·부동산 전문 6 / 보수 2 / 진보 2 = 14)
    ("구글뉴스-경제", "종합", "경제·부동산", "https://news.google.com/rss/headlines/section/topic/BUSINESS?hl=ko&gl=KR&ceid=KR:ko"),
    ("연합뉴스-경제", "통신/방송", "경제·부동산", "https://www.yna.co.kr/rss/economy.xml"),
    ("뉴시스-경제", "통신/방송", "경제·부동산", "https://www.newsis.com/RSS/economy.xml"),
    ("JTBC-경제", "통신/방송", "경제·부동산", "https://news-ex.jtbc.co.kr/v1/get/rss/section/20"),
    ("매일경제-경제", "경제/IT", "경제·부동산", "https://www.mk.co.kr/rss/30100041/"),
    ("한국경제-경제", "경제/IT", "경제·부동산", "https://www.hankyung.com/feed/economy"),
    ("한국경제-부동산", "경제/IT", "경제·부동산", "https://www.hankyung.com/feed/realestate"),
    ("이데일리-경제", "경제/IT", "경제·부동산", "https://rss.edaily.co.kr/economy_news.xml"),
    ("이데일리-부동산", "경제/IT", "경제·부동산", "https://rss.edaily.co.kr/realestate_news.xml"),
    ("머니투데이-경제", "경제/IT", "경제·부동산", "https://rss.mt.co.kr/mt_news.xml"),
    ("동아일보-경제", "보수", "경제·부동산", "https://rss.donga.com/economy.xml"),
    ("조선일보-경제", "보수", "경제·부동산", "https://www.chosun.com/arc/outboundfeeds/rss/category/economy/?outputType=xml"),
    ("경향신문-경제", "진보", "경제·부동산", "https://www.khan.co.kr/rss/rssdata/economy_news.xml"),
    ("한겨레-경제", "진보", "경제·부동산", "https://www.hani.co.kr/rss/economy/"),
    # 3) 사회·교육·노동 (특화검색 1 / 통신·방송 4 / 보수 3 / 진보 4 = 12)
    (
        "구글검색-사회정책",
        "종합",
        "사회·교육·노동",
        "https://news.google.com/rss/search?q="
        + urllib.parse.quote("(교육 OR 노동 OR 의료 OR 연금 OR 복지 OR 최저임금 OR 노조) (논란 OR 추진 OR 반발 OR 합의) when:2d")
        + "&hl=ko&gl=KR&ceid=KR:ko",
    ),
    ("연합뉴스-사회", "통신/방송", "사회·교육·노동", "https://www.yna.co.kr/rss/society.xml"),
    ("뉴시스-사회", "통신/방송", "사회·교육·노동", "https://www.newsis.com/RSS/society.xml"),
    ("SBS-사회", "통신/방송", "사회·교육·노동", "https://news.sbs.co.kr/news/SectionRssFeed.do?sectionId=03&plink=RSSREADER"),
    ("JTBC-사회", "통신/방송", "사회·교육·노동", "https://news-ex.jtbc.co.kr/v1/get/rss/section/30"),
    ("동아일보-사회", "보수", "사회·교육·노동", "https://rss.donga.com/national.xml"),
    ("조선일보-사회", "보수", "사회·교육·노동", "https://www.chosun.com/arc/outboundfeeds/rss/category/national/?outputType=xml"),
    ("세계일보-사회", "보수", "사회·교육·노동", "https://www.segye.com/Articles/RSSList/segye_society.xml"),
    ("한겨레-사회", "진보", "사회·교육·노동", "https://www.hani.co.kr/rss/society/"),
    ("경향신문-사회", "진보", "사회·교육·노동", "https://www.khan.co.kr/rss/rssdata/society_news.xml"),
    ("오마이뉴스-사회", "진보", "사회·교육·노동", "https://rss.ohmynews.com/rss/society.xml"),
    ("미디어오늘", "진보", "사회·교육·노동", "https://www.mediatoday.co.kr/rss/allArticle.xml"),
    # 4) IT·생활·국제 (종합 2 / 통신·방송 3 / IT·AI전문 5 / 보수 2 / 진보 3 = 15)
    ("구글뉴스-기술", "종합", "IT·생활·국제", "https://news.google.com/rss/headlines/section/topic/TECHNOLOGY?hl=ko&gl=KR&ceid=KR:ko"),
    ("구글뉴스-국제", "종합", "IT·생활·국제", "https://news.google.com/rss/headlines/section/topic/WORLD?hl=ko&gl=KR&ceid=KR:ko"),
    ("연합뉴스-국제", "통신/방송", "IT·생활·국제", "https://www.yna.co.kr/rss/international.xml"),
    ("뉴시스-국제", "통신/방송", "IT·생활·국제", "https://www.newsis.com/RSS/international.xml"),
    ("SBS-국제", "통신/방송", "IT·생활·국제", "https://news.sbs.co.kr/news/SectionRssFeed.do?sectionId=07&plink=RSSREADER"),
    ("블로터-IT", "경제/IT", "IT·생활·국제", "https://www.bloter.net/rss/allArticle.xml"),
    ("전자신문-IT", "경제/IT", "IT·생활·국제", "https://rss.etnews.com/Section902.xml"),
    ("한국경제-IT", "경제/IT", "IT·생활·국제", "https://www.hankyung.com/feed/it"),
    ("AI타임스", "경제/IT", "IT·생활·국제", "https://www.aitimes.com/rss/allArticle.xml"),
    ("아이뉴스24-IT", "경제/IT", "IT·생활·국제", "https://www.inews24.com/rss/news_it.xml"),
    ("한겨레-국제", "진보", "IT·생활·국제", "https://www.hani.co.kr/rss/international/"),
    ("한겨레-과학IT", "진보", "IT·생활·국제", "https://www.hani.co.kr/rss/science/"),
    ("경향신문-국제", "진보", "IT·생활·국제", "https://www.khan.co.kr/rss/rssdata/kh_world.xml"),
    ("조선일보-국제", "보수", "IT·생활·국제", "https://www.chosun.com/arc/outboundfeeds/rss/category/international/?outputType=xml"),
    ("국민일보-국제", "보수", "IT·생활·국제", "https://www.kmib.co.kr/rss/data/kmibIntRss.xml"),
    # 5) 화제·생활·문화·소비 논란 트랙 (20% buzz용, 10개 검증 피드 → 총 62개)
    ("구글뉴스-연예문화", "화제/생활", "IT·생활·국제", "https://news.google.com/rss/headlines/section/topic/ENTERTAINMENT?hl=ko&gl=KR&ceid=KR:ko"),
    (
        "구글검색-생활소비논란",
        "화제/생활",
        "사회·교육·노동",
        "https://news.google.com/rss/search?q="
        + urllib.parse.quote("(소비자 OR 직장인 OR 자영업 OR 배달 OR 플랫폼 OR 팁 OR 키오스크 OR 갑질 OR SNS) (논란 OR 갑론을박 OR 반발 OR 화제) when:2d")
        + "&hl=ko&gl=KR&ceid=KR:ko",
    ),
    (
        "구글검색-화제트렌드",
        "화제/생활",
        "IT·생활·국제",
        "https://news.google.com/rss/search?q="
        + urllib.parse.quote("(유튜브 OR 인플루언서 OR 연예인 OR 커뮤니티 OR 세대갈등 OR 논란) (갑론을박 OR 뭇매 OR 옹호 OR 화제) when:2d")
        + "&hl=ko&gl=KR&ceid=KR:ko",
    ),
    ("연합뉴스-생활문화", "화제/생활", "IT·생활·국제", "https://www.yna.co.kr/rss/culture.xml"),
    ("뉴시스-연예", "화제/생활", "IT·생활·국제", "https://www.newsis.com/RSS/entertain.xml"),
    ("SBS-생활문화", "화제/생활", "사회·교육·노동", "https://news.sbs.co.kr/news/SectionRssFeed.do?sectionId=08&plink=RSSREADER"),
    ("동아일보-문화", "화제/생활", "IT·생활·국제", "https://rss.donga.com/culture.xml"),
    ("조선일보-문화", "화제/생활", "IT·생활·국제", "https://www.chosun.com/arc/outboundfeeds/rss/category/culture-life/?outputType=xml"),
    ("한겨레-문화", "화제/생활", "사회·교육·노동", "https://www.hani.co.kr/rss/culture/"),
    ("한국경제-생활", "화제/생활", "사회·교육·노동", "https://www.hankyung.com/feed/life"),
    # 6) 커뮤니티 발화 · 지갑물가 · 문화심의 논란 전용 피드 (3개 추가 → 총 65개)
    (
        "구글검색-커뮤니티발화",
        "화제/생활",
        "사회·교육·노동",
        "https://news.google.com/rss/search?q="
        + urllib.parse.quote("(블라인드 OR 더쿠 OR 에펨코리아 OR 네이트판 OR 맘카페 OR 스레드) (논란 OR 갑론을박 OR 화제 OR 공분) when:2d")
        + "&hl=ko&gl=KR&ceid=KR:ko",
    ),
    (
        "구글검색-지갑물가생활",
        "화제/생활",
        "경제·부동산",
        "https://news.google.com/rss/search?q="
        + urllib.parse.quote("(배달비 OR 구독료 OR 가격인상 OR 전세 OR 월세 OR 청약 OR 연말정산 OR 최저임금 OR 주4일제) (논란 OR 반발 OR 부담 OR 개편) when:2d")
        + "&hl=ko&gl=KR&ceid=KR:ko",
    ),
    (
        "구글검색-문화심의팬덤",
        "화제/생활",
        "IT·생활·국제",
        "https://news.google.com/rss/search?q="
        + urllib.parse.quote("(방송심의 OR 부적격 OR 표절 OR 불매 OR 팬덤 OR 넷플릭스 OR 웹툰 OR 게임) (논란 OR 갑론을박 OR 반발) when:2d")
        + "&hl=ko&gl=KR&ceid=KR:ko",
    ),
]

# Dedicated global / US-Europe / Big-Tech / international economy feeds for overnight slots (32 feeds)
# Mixes Korean international/AI outlets with English primary sources across US, UK, Europe & Global South
GLOBAL_RSS_FEEDS: list[tuple[str, str, str, str]] = [
    # Korean global / AI / tech coverage (16)
    ("구글뉴스-국제", "종합", "IT·생활·국제", "https://news.google.com/rss/headlines/section/topic/WORLD?hl=ko&gl=KR&ceid=KR:ko"),
    ("구글뉴스-기술", "종합", "IT·생활·국제", "https://news.google.com/rss/headlines/section/topic/TECHNOLOGY?hl=ko&gl=KR&ceid=KR:ko"),
    ("연합뉴스-국제", "통신/방송", "IT·생활·국제", "https://www.yna.co.kr/rss/international.xml"),
    ("뉴시스-국제", "통신/방송", "IT·생활·국제", "https://www.newsis.com/RSS/international.xml"),
    ("SBS-국제", "통신/방송", "IT·생활·국제", "https://news.sbs.co.kr/news/SectionRssFeed.do?sectionId=07&plink=RSSREADER"),
    ("JTBC-국제", "통신/방송", "IT·생활·국제", "https://news-ex.jtbc.co.kr/v1/get/rss/section/40"),
    ("블로터-IT", "경제/IT", "IT·생활·국제", "https://www.bloter.net/rss/allArticle.xml"),
    ("한국경제-IT", "경제/IT", "IT·생활·국제", "https://www.hankyung.com/feed/it"),
    ("AI타임스", "경제/IT", "IT·생활·국제", "https://www.aitimes.com/rss/allArticle.xml"),
    ("이데일리-국제", "경제/IT", "IT·생활·국제", "https://rss.edaily.co.kr/world_news.xml"),
    ("한겨레-국제", "진보", "IT·생활·국제", "https://www.hani.co.kr/rss/international/"),
    ("경향신문-국제", "진보", "IT·생활·국제", "https://www.khan.co.kr/rss/rssdata/kh_world.xml"),
    ("동아일보-국제", "보수", "IT·생활·국제", "https://rss.donga.com/international.xml"),
    ("조선일보-국제", "보수", "IT·생활·국제", "https://www.chosun.com/arc/outboundfeeds/rss/category/international/?outputType=xml"),
    (
        "구글검색-글로벌빅테크",
        "글로벌검색",
        "IT·생활·국제",
        "https://news.google.com/rss/search?q="
        + urllib.parse.quote("(AI OR 빅테크 OR 오픈AI OR 구글 OR 애플 OR 엔비디아 OR 테슬라) (논란 OR 규제 OR 소송 OR 해킹 OR 경쟁) when:2d")
        + "&hl=ko&gl=KR&ceid=KR:ko",
    ),
    (
        "구글검색-글로벌경제통상",
        "글로벌검색",
        "IT·생활·국제",
        "https://news.google.com/rss/search?q="
        + urllib.parse.quote("(연준 OR 관세 OR 무역전쟁 OR 유럽연합 OR 중국경제 OR 환율) (우려 OR 반발 OR 전망 OR 갈등) when:2d")
        + "&hl=ko&gl=KR&ceid=KR:ko",
    ),
    # English primary global sources: US/UK/Europe/Global South/Deep Tech (16)
    ("BBC-World", "해외원문", "IT·생활·국제", "https://feeds.bbci.co.uk/news/world/rss.xml"),
    ("BBC-Business", "해외원문", "IT·생활·국제", "https://feeds.bbci.co.uk/news/business/rss.xml"),
    ("BBC-Tech", "해외원문", "IT·생활·국제", "https://feeds.bbci.co.uk/news/technology/rss.xml"),
    ("Guardian-World", "해외원문", "IT·생활·국제", "https://www.theguardian.com/world/rss"),
    ("Guardian-Business", "해외원문", "IT·생활·국제", "https://www.theguardian.com/uk/business/rss"),
    ("Guardian-Tech", "해외원문", "IT·생활·국제", "https://www.theguardian.com/uk/technology/rss"),
    ("NPR-World", "해외원문", "IT·생활·국제", "https://feeds.npr.org/1004/rss.xml"),
    ("NPR-Tech", "해외원문", "IT·생활·국제", "https://feeds.npr.org/1019/rss.xml"),
    ("CNBC-World", "해외원문", "IT·생활·국제", "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=100727362"),
    ("CNBC-Tech", "해외원문", "IT·생활·국제", "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=19854910"),
    ("TechCrunch", "해외원문", "IT·생활·국제", "https://techcrunch.com/feed/"),
    ("TheVerge", "해외원문", "IT·생활·국제", "https://www.theverge.com/rss/index.xml"),
    ("ArsTechnica", "해외원문", "IT·생활·국제", "https://feeds.arstechnica.com/arstechnica/index"),
    ("France24-World", "해외원문", "IT·생활·국제", "https://www.france24.com/en/rss"),
    ("AlJazeera", "해외원문", "IT·생활·국제", "https://www.aljazeera.com/xml/rss/all.xml"),
    ("Reuters-Global", "해외원문", "IT·생활·국제", "https://news.google.com/rss/search?q=when:2d+source:Reuters&hl=en-US&gl=US&ceid=US:en"),
]

NOISE_TITLE_RE = re.compile(
    r"(\[(사진|포토|부고|인사|만평|그림마당|알림|동정|게시판|영상|카드뉴스|구청\s*브리프|신간|브리핑|공고|모집|이벤트|홍보|PR|스폰서|자막뉴스|포토뉴스)\]|"
    r"오늘의\s*운세|다시보기|클로징|\[날씨\]|날씨\s*예보|강추위|해돋이|일출\s*시각|한파\s*특보|대설\s*특보|"
    r"참가자\s*모집|사진\s*공모전|공모전\s*개최|장관\s*표창|우수기관\s*선정|"
    r"업무협약\s*\(?MOU\)?|MOU\s*체결|신년\s*다큐|출렁다리|휴장\s*안내|성금\s*기탁|기부금\s*전달|"
    r"마라톤\s*대회|겨울\s*명소|가볼\s*만한\s*곳|운세\s*보기)",
    re.IGNORECASE,
)

# Domain -> canonical Korean/Global outlet name (used as URL fallback for outlet extraction)
DOMAIN_TO_OUTLET: dict[str, str] = {
    "yna.co.kr": "연합뉴스",
    "yonhapnewstv.co.kr": "연합뉴스TV",
    "news1.kr": "뉴스1",
    "newsis.com": "뉴시스",
    "chosun.com": "조선일보",
    "biz.chosun.com": "조선비즈",
    "donga.com": "동아일보",
    "joongang.co.kr": "중앙일보",
    "hani.co.kr": "한겨레",
    "khan.co.kr": "경향신문",
    "hankookilbo.com": "한국일보",
    "seoul.co.kr": "서울신문",
    "kmib.co.kr": "국민일보",
    "segye.com": "세계일보",
    "munhwa.com": "문화일보",
    "mk.co.kr": "매일경제",
    "hankyung.com": "한국경제",
    "sedaily.com": "서울경제",
    "fnnews.com": "파이낸셜뉴스",
    "mt.co.kr": "머니투데이",
    "edaily.co.kr": "이데일리",
    "heraldcorp.com": "헤럴드경제",
    "asiae.co.kr": "아시아경제",
    "ajunews.com": "아주경제",
    "etoday.co.kr": "이투데이",
    "newspim.com": "뉴스핌",
    "sbs.co.kr": "SBS",
    "kbs.co.kr": "KBS",
    "imbc.com": "MBC",
    "jtbc.co.kr": "JTBC",
    "ytn.co.kr": "YTN",
    "mbn.co.kr": "MBN",
    "ichannela.com": "채널A",
    "tvchosun.com": "TV조선",
    "nocutnews.co.kr": "노컷뉴스",
    "ohmynews.com": "오마이뉴스",
    "pressian.com": "프레시안",
    "sisain.co.kr": "시사IN",
    "mediatoday.co.kr": "미디어오늘",
    "bloter.net": "블로터",
    "etnews.com": "전자신문",
    "zdnet.co.kr": "지디넷코리아",
    "ddaily.co.kr": "디지털데일리",
    "dt.co.kr": "디지털타임스",
    "inews24.com": "아이뉴스24",
    "aitimes.com": "AI타임스",
    "bbc.co.uk": "BBC",
    "bbc.com": "BBC",
    "theguardian.com": "Guardian",
    "npr.org": "NPR",
    "arstechnica.com": "ArsTechnica",
    "france24.com": "France24",
    "aljazeera.com": "AlJazeera",
    "reuters.com": "Reuters",
    "apnews.com": "AP",
    "cnbc.com": "CNBC",
    "techcrunch.com": "TechCrunch",
    "theverge.com": "TheVerge",
    "bloomberg.com": "Bloomberg",
    "ft.com": "FT",
    "wsj.com": "WSJ",
    "nytimes.com": "NYT",
}

TRUSTED_OUTLETS: set[str] = set(DOMAIN_TO_OUTLET.values()) | {
    "MBC 뉴스",
    "KBS 뉴스",
    "SBS 뉴스",
    "JTBC 뉴스",
    "연합인포맥스",
    "Chosunbiz",
    "비즈워치",
    "머니S",
    "더팩트",
    "데일리안",
    "쿠키뉴스",
    "메디게이트뉴스",
    "데일리팜",
    "약사공론",
    "청년의사",
}

LOW_TRUST_OUTLET_RE = re.compile(
    r"(traders\s*union|애드뉴스|톱스타뉴스|엑스포츠|마이데일리|osen|스포츠조선|"
    r"스포츠서울|스포츠경향|텐아시아|스타뉴스|헤럴드pop|bnt뉴스|일간스포츠|"
    r"위키트리|인사이트|코인리더스|토큰포스트|블록미디어|핀포인트뉴스|글로벌이코노믹|"
    r"국제뉴스|CBC뉴스|내외경제|경상일보|중부매일|전남일보|충청타임즈)",
    re.IGNORECASE,
)

SNIPPET_BOILERPLATE_RE = re.compile(
    r"(무단\s*전재|재배포\s*금지|저작권자|copyright|ⓒ|all\s*rights\s*reserved|"
    r"기사\s*제보|구독\s*신청|로그인|회원가입|쿠키|cookie|privacy\s*policy|"
    r"뉴스레터|광고\s*문의|이메일\s*주소|기자\s*=|특파원\s*=)",
    re.IGNORECASE,
)


def _clean_html(text: str) -> str:
    if not text:
        return ""
    # Strip embedded script/style blocks first
    cleaned = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", text, flags=re.IGNORECASE | re.DOTALL)
    cleaned = re.sub(r"<[^>]+>", " ", cleaned)
    cleaned = html.unescape(cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def _normalize_title(title: str) -> str:
    # Strip trailing " - 언론사명" from Google News titles for deduplication
    base = re.sub(r"\s+-\s+[^-]+$", "", title).strip()
    return re.sub(r"[^0-9A-Za-z가-힣]", "", base).lower()


def _outlet_from_url(url: str) -> str:
    if not url:
        return ""
    try:
        host = urllib.parse.urlparse(url).netloc.lower()
    except Exception:
        return ""
    if host.startswith("www."):
        host = host[4:]
    if host in DOMAIN_TO_OUTLET:
        return DOMAIN_TO_OUTLET[host]
    for dom, name in DOMAIN_TO_OUTLET.items():
        if host == dom or host.endswith("." + dom):
            return name
    return host.split(".")[0] if host else ""


def _extract_outlet(source_name: str, title: str, rss_source: str = "", url: str = "") -> str:
    if source_name.startswith("구글뉴스") or source_name.startswith("구글검색") or source_name.endswith("-Global"):
        cleaned_src = _clean_html(rss_source)
        if cleaned_src and cleaned_src.upper() != "NAVER" and not cleaned_src.startswith("http"):
            return cleaned_src[:30]
        m = re.search(r"\s+-\s+([^-]{2,30})$", title)
        if m:
            cand = m.group(1).strip()
            if not cand.startswith("http"):
                return cand
        by_url = _outlet_from_url(url)
        if by_url and "google" not in by_url:
            return by_url

    return source_name.split("-", 1)[0].strip()


def _parse_pub_datetime(pub_str: str) -> datetime | None:
    s = (pub_str or "").strip()
    if not s:
        return None
    # 1) RFC-2822 (standard RSS pubDate)
    try:
        dt = parsedate_to_datetime(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=KST)
        return dt.astimezone(KST)
    except Exception:
        pass
    # 2) ISO-8601 (경향신문 dc:date, Atom published/updated, e.g. 2026-12-30T10:00:00+09:00 or ...Z)
    try:
        iso = s[:-1] + "+00:00" if s.endswith("Z") else s
        dt = datetime.fromisoformat(iso)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=KST)
        return dt.astimezone(KST)
    except Exception:
        pass
    # 3) Korean local timestamp (블로터 등: 2026-12-30 12:00:03)
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y.%m.%d %H:%M:%S", "%Y.%m.%d %H:%M"):
        try:
            return datetime.strptime(s, fmt).replace(tzinfo=KST)
        except ValueError:
            continue
    return None


def _parse_rss_entries(xml_bytes: bytes) -> list[dict[str, str]]:
    if feedparser is not None:
        feed = feedparser.parse(xml_bytes)
        out: list[dict[str, str]] = []
        for e in feed.entries:
            summary = e.get("summary") or ""
            # Fallback to content:encoded / atom:content when description is empty or image-only (e.g. 조선일보)
            if len(_clean_html(summary)) < 20 and e.get("content"):
                content_list = e.get("content") or []
                if isinstance(content_list, list) and content_list:
                    first_val = content_list[0].get("value", "")
                    if len(_clean_html(first_val)) > len(_clean_html(summary)):
                        summary = first_val
            src_obj = e.get("source")
            rss_source = src_obj.get("title", "") if isinstance(src_obj, dict) else str(src_obj or "")
            out.append({
                "title": e.get("title", ""),
                "summary": summary,
                "link": e.get("link", ""),
                "published": e.get("published") or e.get("updated") or "",
                "rss_source": rss_source,
            })
        return out

    # Pure-stdlib XML fallback (RSS 2.0 + dc:date + content:encoded + Atom)
    entries: list[dict[str, str]] = []
    try:
        root = ET.fromstring(xml_bytes)
    except Exception:
        return entries

    dc_ns = "{http://purl.org/dc/elements/1.1/}"
    content_ns = "{http://purl.org/rss/1.0/modules/content/}"

    for item in root.findall(".//item"):
        desc = item.findtext("description") or ""
        encoded = item.findtext(f"{content_ns}encoded") or ""
        summary = desc if len(_clean_html(desc)) >= 20 else (encoded if len(_clean_html(encoded)) > len(_clean_html(desc)) else desc)
        published = (
            item.findtext("pubDate")
            or item.findtext(f"{dc_ns}date")
            or item.findtext("published")
            or item.findtext("updated")
            or ""
        )
        entries.append({
            "title": item.findtext("title") or "",
            "summary": summary,
            "link": item.findtext("link") or "",
            "published": published,
            "rss_source": item.findtext("source") or "",
        })

    if not entries:
        ns = {"atom": "http://www.w3.org/2005/Atom"}
        for entry in root.findall(".//atom:entry", ns):
            link_el = entry.find("atom:link[@rel='alternate']", ns) or entry.find("atom:link", ns)
            summary = entry.findtext("atom:summary", default="", namespaces=ns)
            content = entry.findtext("atom:content", default="", namespaces=ns)
            if len(_clean_html(summary)) < 20 and len(_clean_html(content)) > len(_clean_html(summary)):
                summary = content
            entries.append({
                "title": entry.findtext("atom:title", default="", namespaces=ns),
                "summary": summary,
                "link": link_el.attrib.get("href", "") if link_el is not None else "",
                "published": (
                    entry.findtext("atom:published", default="", namespaces=ns)
                    or entry.findtext("atom:updated", default="", namespaces=ns)
                ),
                "rss_source": "",
            })
    return entries


def _fetch_single_feed(
    source_name: str,
    outlet_group: str,
    category: str,
    url: str,
    max_per_feed: int,
    cutoff: datetime,
    pool_limit: int = 40,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Fetch 1 RSS feed. Returns (top_rows_up_to_max_per_feed, full_valid_pool)."""
    try:
        resp = requests.get(url, headers=HEADERS, timeout=8)
        if not resp.ok:
            return [], []
        raw_entries = _parse_rss_entries(resp.content)
    except Exception:
        return [], []

    full_rows: list[dict[str, Any]] = []
    is_google_rss = source_name.startswith("구글뉴스") or source_name.startswith("구글검색") or source_name.endswith("-Global")

    for entry in raw_entries[: max(pool_limit, max_per_feed * 2)]:
        title = _clean_html(entry.get("title", ""))
        if not title or NOISE_TITLE_RE.search(title):
            continue

        pub_dt = _parse_pub_datetime(entry.get("published") or "")
        if pub_dt and pub_dt < cutoff:
            continue

        summary = _clean_html(entry.get("summary", ""))
        # Google News RSS summary just repeats titles/links; avoid redundant noise
        if is_google_rss:
            summary = ""

        link = (entry.get("link") or "").strip()
        outlet = _extract_outlet(source_name, title, rss_source=entry.get("rss_source", ""), url=link)

        row = {
            "source": source_name,
            "outlet": outlet,
            "group": outlet_group,
            "category": category,
            "title": title,
            "summary": summary[:360],
            "link": link,
            "published_kst": pub_dt.strftime("%Y-%m-%d %H:%M") if pub_dt else "",
        }
        full_rows.append(row)

    return full_rows[:max_per_feed], full_rows


def _round_robin(buckets: list[list[dict[str, Any]]]) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    max_len = max((len(b) for b in buckets), default=0)
    for idx in range(max_len):
        for b in buckets:
            if idx < len(b):
                result.append(b[idx])
    return result


def build_trending_clusters(
    articles: list[dict[str, Any]],
    min_outlets: int = 3,
    top_n: int = 8,
    posted_history: list[dict[str, Any]] | None = None,
    recent_drafts: list[dict[str, Any]] | None = None,
    queued_items: list[dict[str, Any]] | None = None,
    topic_mode: str = "general",
) -> list[dict[str, Any]]:
    """Backward-compatible wrapper around unified 5-axis issue_selector clustering."""
    ranked = evaluate_and_rank_clusters(
        articles=articles,
        posted_history=posted_history,
        recent_drafts=recent_drafts,
        queued_items=queued_items,
        topic_mode=topic_mode,
        trusted_outlets=TRUSTED_OUTLETS,
        min_outlets=min_outlets,
        top_n=top_n,
    )
    return ranked["recommended_issues"]


SPORTS_SCORE_RE = re.compile(r"\s대\s|\bvs\.?\b", re.IGNORECASE)


def _parse_approx_traffic(raw: str) -> int:
    digits = re.sub(r"[^0-9]", "", raw or "")
    try:
        return int(digits) if digits else 0
    except ValueError:
        return 0


def fetch_google_trends_rss(geo: str = "KR", max_items: int = 15) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Fetch real-time Google Trends RSS (`KR` or `US`) into (trend_signals, trend_articles)."""
    url = f"https://trends.google.com/trending/rss?geo={geo}"
    try:
        resp = requests.get(url, headers=HEADERS, timeout=8)
        if not resp.ok:
            return [], []
        root = ET.fromstring(resp.content)
    except Exception:
        return [], []

    signals: list[dict[str, Any]] = []
    articles: list[dict[str, Any]] = []
    cat_default = "IT·생활·국제" if geo.upper() == "US" else "사회·교육·노동"
    now_str = datetime.now(KST).strftime("%Y-%m-%d %H:%M")

    for item in root.findall(".//item")[:max_items]:
        query = (item.findtext("title") or "").strip()
        if not query or SPORTS_SCORE_RE.search(query):
            continue
        traffic = 0
        pub_raw = (item.findtext("pubDate") or "").strip()
        pub_kst = now_str
        if pub_raw:
            try:
                pub_kst = parsedate_to_datetime(pub_raw).astimezone(KST).strftime("%Y-%m-%d %H:%M")
            except Exception:
                pub_kst = now_str
        news_titles: list[str] = []
        for ch in item:
            if ch.tag.endswith("approx_traffic"):
                traffic = _parse_approx_traffic(ch.text or "")
            elif ch.tag.endswith("news_item"):
                nt = ""
                nu = ""
                ns = ""
                for sub in ch:
                    if sub.tag.endswith("news_item_title"):
                        nt = _clean_html(sub.text or "")
                    elif sub.tag.endswith("news_item_url"):
                        nu = (sub.text or "").strip()
                    elif sub.tag.endswith("news_item_source"):
                        ns = (sub.text or "").strip()
                if not nt or NOISE_TITLE_RE.search(nt) or SPORTS_SCORE_RE.search(nt):
                    continue
                news_titles.append(nt)
                outlet = ns or _extract_outlet(f"GoogleTrends-{geo}", nt, url=nu)
                articles.append({
                    "source": f"GoogleTrends-{geo}",
                    "outlet": outlet,
                    "group": "실시간트렌드",
                    "category": cat_default,
                    "title": nt,
                    "summary": "",
                    "link": nu,
                    "published_kst": pub_kst,
                    "trend_traffic": traffic,
                })
        if query:
            signals.append({
                "source": f"GoogleTrends-{geo}",
                "query": query,
                "traffic": traffic,
                "news_titles": news_titles[:3],
            })
    return signals, articles


def fetch_hackernews_signals(max_items: int = 20) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Fetch top Hacker News discussions (global tech engagement proxy)."""
    try:
        top_resp = requests.get(
            "https://hacker-news.firebaseio.com/v0/topstories.json",
            headers=HEADERS,
            timeout=5,
        )
        if not top_resp.ok:
            return [], []
        ids = (top_resp.json() or [])[:max_items]
    except Exception:
        return [], []

    def _fetch_item(item_id: int) -> dict[str, Any] | None:
        try:
            r = requests.get(
                f"https://hacker-news.firebaseio.com/v0/item/{item_id}.json",
                headers=HEADERS,
                timeout=5,
            )
            if not r.ok:
                return None
            return r.json()
        except Exception:
            return None

    signals: list[dict[str, Any]] = []
    articles: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=8) as pool:
        for obj in pool.map(_fetch_item, ids):
            if not isinstance(obj, dict):
                continue
            title = (obj.get("title") or "").strip()
            url = (obj.get("url") or "").strip()
            score = int(obj.get("score") or 0)
            comments = int(obj.get("descendants") or 0)
            if not title or not url or not url.startswith("http"):
                continue
            if score < 120 and comments < 70:
                continue
            ts = obj.get("time")
            pub_kst = (
                datetime.fromtimestamp(int(ts), tz=timezone.utc).astimezone(KST).strftime("%Y-%m-%d %H:%M")
                if ts
                else datetime.now(KST).strftime("%Y-%m-%d %H:%M")
            )
            signals.append({
                "source": "HackerNews",
                "query": title,
                "hn_score": score,
                "hn_comments": comments,
                "news_titles": [title],
            })
            articles.append({
                "source": "HackerNews",
                "outlet": _extract_outlet("HackerNews", title, url=url) or "HackerNews",
                "group": "해외원문",
                "category": "IT·생활·국제",
                "title": title,
                "summary": "",
                "link": url,
                "published_kst": pub_kst,
                "hn_score": score,
                "hn_comments": comments,
            })
    return signals, articles


def collect_articles_with_pool(
    max_per_feed: int = 8,
    lookback_hours: int = 30,
    max_total: int = 80,
    topic_mode: str = "general",
    posted_history: list[dict[str, Any]] | None = None,
    recent_drafts: list[dict[str, Any]] | None = None,
    queued_items: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Collect balanced articles + real-time Google Trends / HN + full multi-outlet pool + v4 ranked issues."""
    feeds = GLOBAL_RSS_FEEDS if topic_mode == "global" else RSS_FEEDS
    cutoff = datetime.now(KST) - timedelta(hours=lookback_hours)
    per_feed_top: dict[tuple[str, str], list[dict[str, Any]]] = {}
    per_feed_full: dict[tuple[str, str], list[dict[str, Any]]] = {}
    feeds_ok = 0

    trend_signals: list[dict[str, Any]] = []
    trend_articles: list[dict[str, Any]] = []
    hn_signals: list[dict[str, Any]] = []
    hn_articles: list[dict[str, Any]] = []

    with ThreadPoolExecutor(max_workers=18) as pool:
        gt_geo = "US" if topic_mode == "global" else "KR"
        gt_fut = pool.submit(fetch_google_trends_rss, gt_geo, 15)
        hn_fut = pool.submit(fetch_hackernews_signals, 20) if topic_mode == "global" else None
        futures = {
            pool.submit(_fetch_single_feed, name, group, cat, url, max_per_feed, cutoff): (cat, name)
            for name, group, cat, url in feeds
        }
        for fut in as_completed(futures):
            key = futures[fut]
            try:
                top_rows, full_rows = fut.result()
                per_feed_top[key] = top_rows
                per_feed_full[key] = full_rows
                if full_rows:
                    feeds_ok += 1
            except Exception:
                per_feed_top[key] = []
                per_feed_full[key] = []
        try:
            trend_signals, trend_articles = gt_fut.result()
        except Exception:
            trend_signals, trend_articles = [], []
        if hn_fut is not None:
            try:
                hn_signals, hn_articles = hn_fut.result()
            except Exception:
                hn_signals, hn_articles = [], []

    # Build deduplicated full_pool across all fetched feeds + real-time trend articles
    full_pool: list[dict[str, Any]] = []
    full_by_norm: dict[str, dict[str, Any]] = {}
    all_raw_lists = [per_feed_full.get((cat, name), []) for name, _g, cat, _u in feeds]
    for item in _round_robin(all_raw_lists):
        norm = _normalize_title(item["title"])
        if not norm or norm in full_by_norm:
            continue
        full_by_norm[norm] = item
        full_pool.append(item)

    for extra_art in trend_articles + hn_articles:
        norm = _normalize_title(extra_art.get("title", ""))
        if not norm:
            continue
        if norm in full_by_norm:
            existing = full_by_norm[norm]
            if int(extra_art.get("trend_traffic") or 0) > int(existing.get("trend_traffic") or 0):
                existing["trend_traffic"] = extra_art["trend_traffic"]
            if int(extra_art.get("hn_score") or 0) > int(existing.get("hn_score") or 0):
                existing["hn_score"] = extra_art["hn_score"]
            if int(extra_art.get("hn_comments") or 0) > int(existing.get("hn_comments") or 0):
                existing["hn_comments"] = extra_art["hn_comments"]
        else:
            full_by_norm[norm] = extra_art
            full_pool.append(extra_art)

    all_signals = trend_signals + hn_signals
    ranking = evaluate_and_rank_clusters(
        articles=full_pool,
        posted_history=posted_history,
        recent_drafts=recent_drafts,
        queued_items=queued_items,
        topic_mode=topic_mode,
        trusted_outlets=TRUSTED_OUTLETS,
        min_outlets=2,
        top_n=18,
        buzz_top_n=6,
        trend_signals=all_signals,
    )
    recommended_issues = ranking["recommended_issues"]
    recommended_buzz_issues = ranking.get("recommended_buzz_issues", [])
    filtered_blocked = ranking["filtered_blocked"]

    if topic_mode == "global":
        # Balance Korean global/tech feeds (~65%) and English primary feeds (~35%) cleanly
        ko_lists = [
            per_feed_top.get((cat, name), [])
            for name, grp, cat, _u in feeds
            if grp != "해외원문"
        ]
        en_lists = [
            per_feed_top.get((cat, name), [])
            for name, grp, cat, _u in feeds
            if grp == "해외원문"
        ]
        ko_interleaved = _round_robin(ko_lists)
        en_interleaved = _round_robin(en_lists)
        # 2 Korean : 1 English primary rhythm
        blended: list[dict[str, Any]] = []
        ki = ei = 0
        while ki < len(ko_interleaved) or ei < len(en_interleaved):
            for _ in range(2):
                if ki < len(ko_interleaved):
                    blended.append(ko_interleaved[ki])
                    ki += 1
            if ei < len(en_interleaved):
                blended.append(en_interleaved[ei])
                ei += 1

        seen_norm: set[str] = set()
        selected: list[dict[str, Any]] = []
        for item in blended:
            norm = _normalize_title(item["title"])
            if not norm or norm in seen_norm:
                continue
            seen_norm.add(norm)
            selected.append(item)
            if len(selected) >= max_total:
                break
    else:
        # Level 1: within each category, interleave feeds in original balanced order
        category_buckets: list[list[dict[str, Any]]] = []
        seen_norm = set()
        for cat in CATEGORIES:
            feed_lists = [
                per_feed_top.get((cat, name), [])
                for name, _group, c, _url in feeds
                if c == cat
            ]
            interleaved = _round_robin(feed_lists)
            deduped_cat: list[dict[str, Any]] = []
            for item in interleaved:
                norm = _normalize_title(item["title"])
                if not norm or norm in seen_norm:
                    continue
                seen_norm.add(norm)
                deduped_cat.append(item)
            category_buckets.append(deduped_cat)

        # Level 2: interleave across all 4 categories so each category gets ~25% of the pool
        selected = _round_robin(category_buckets)[:max_total]

    with_sum = sum(1 for a in selected if len(a.get("summary", "")) >= 20)
    with_date = sum(1 for a in selected if a.get("published_kst"))
    stats = {
        "feeds_ok": feeds_ok,
        "feeds_total": len(feeds),
        "selected_count": len(selected),
        "full_pool_count": len(full_pool),
        "with_summary_pct": round(100.0 * with_sum / len(selected), 1) if selected else 0.0,
        "with_date_pct": round(100.0 * with_date / len(selected), 1) if selected else 0.0,
        "recommended_issue_count": len(recommended_issues),
        "recommended_buzz_count": len(recommended_buzz_issues),
        "filtered_blocked_count": len(filtered_blocked),
        "google_trends_items": len(trend_signals),
        "hn_signals_items": len(hn_signals),
        "naver_trend_enabled": bool(ranking.get("trend_api_enabled", False)),
        "naver_trend_scored": int(ranking.get("trend_scored_count", 0)),
        "perf_weights_sample_size": int(ranking.get("perf_weights_sample_size", 0)),
    }
    return {
        "articles": selected,
        "full_pool": full_pool,
        "recommended_issues": recommended_issues,
        "recommended_buzz_issues": recommended_buzz_issues,
        "trending_clusters": recommended_issues,
        "filtered_blocked": filtered_blocked,
        "tier_counts_recent": ranking.get("tier_counts_recent", {"major": 0, "mid": 0, "buzz": 0}),
        "perf_weights_sample_size": int(ranking.get("perf_weights_sample_size", 0)),
        "stats": stats,
    }


def collect_articles(
    max_per_feed: int = 8,
    lookback_hours: int = 30,
    max_total: int = 80,
    topic_mode: str = "general",
) -> list[dict[str, Any]]:
    """Backward-compatible wrapper returning the balanced article list."""
    return collect_articles_with_pool(
        max_per_feed=max_per_feed,
        lookback_hours=lookback_hours,
        max_total=max_total,
        topic_mode=topic_mode,
    )["articles"]


def _fetch_article_snippet(url: str, max_chars: int = 700, timeout: float = 4.0) -> str:
    """Politely fetch a direct publisher article and extract clean lead paragraphs (zero extra deps)."""
    if not url or "news.google.com/rss/articles" in url:
        return ""
    try:
        resp = requests.get(url, headers=HEADERS, timeout=timeout, stream=True)
        if not resp.ok:
            return ""
        ctype = (resp.headers.get("Content-Type") or "").lower()
        if "html" not in ctype and "xml" not in ctype and ctype:
            return ""
        chunks: list[bytes] = []
        total = 0
        for chunk in resp.iter_content(chunk_size=16384):
            chunks.append(chunk)
            total += len(chunk)
            if total >= 180_000:
                break
        raw_bytes = b"".join(chunks)
        enc = "utf-8"
        m_ct = re.search(r"charset=([A-Za-z0-9_-]+)", ctype)
        if m_ct:
            enc = m_ct.group(1)
        else:
            head_ascii = raw_bytes[:4096].decode("ascii", errors="ignore")
            m_meta = re.search(r'charset=["\']?\s*([A-Za-z0-9_-]+)', head_ascii, flags=re.IGNORECASE)
            if m_meta:
                enc = m_meta.group(1)
        if enc.lower() in ("euc-kr", "ks_c_5601-1987"):
            enc = "cp949"
        try:
            page_html = raw_bytes.decode(enc, errors="replace")
        except LookupError:
            page_html = raw_bytes.decode("utf-8", errors="replace")
    except Exception:
        return ""

    # 1) Grab og:description / meta description as reliable fallback
    og_desc = ""
    for pat in (
        r'<meta[^>]+property=["\']og:description["\'][^>]+content=["\']([^"\']+)["\']',
        r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:description["\']',
        r'<meta[^>]+name=["\']description["\'][^>]+content=["\']([^"\']+)["\']',
    ):
        m = re.search(pat, page_html, flags=re.IGNORECASE)
        if m:
            og_desc = _clean_html(m.group(1))
            if len(og_desc) >= 35:
                break

    # 2) Narrow down to <article> block if present, strip scripts/styles/nav/footer/aside
    body_html = page_html
    art_m = re.search(r"<article\b[^>]*>(.*?)</article>", page_html, flags=re.IGNORECASE | re.DOTALL)
    if art_m and len(art_m.group(1)) > 300:
        body_html = art_m.group(1)
    body_html = re.sub(
        r"<(script|style|nav|footer|aside|header|noscript|figure|figcaption)[^>]*>.*?</\1>",
        " ",
        body_html,
        flags=re.IGNORECASE | re.DOTALL,
    )

    paras: list[str] = []
    seen_p: set[str] = set()
    for p_raw in re.findall(r"<p\b[^>]*>(.*?)</p>", body_html, flags=re.IGNORECASE | re.DOTALL):
        text = _clean_html(p_raw)
        if len(text) < 35 or len(text) > 600:
            continue
        if SNIPPET_BOILERPLATE_RE.search(text):
            continue
        key = text[:40]
        if key in seen_p:
            continue
        seen_p.add(key)
        paras.append(text)
        if sum(len(x) for x in paras) >= max_chars:
            break

    if paras:
        joined = " ".join(paras)
        return joined[:max_chars].strip()
    return og_desc[:max_chars].strip()


def _is_trusted_outlet(outlet: str) -> bool:
    if not outlet:
        return False
    if outlet in TRUSTED_OUTLETS:
        return True
    return any(t in outlet for t in ("연합", "조선", "동아", "중앙", "한겨레", "경향", "한국일보", "매일경제", "한국경제", "SBS", "KBS", "MBC", "JTBC", "YTN", "BBC", "Reuters"))


def _is_low_trust_outlet(outlet: str) -> bool:
    return bool(outlet and LOW_TRUST_OUTLET_RE.search(outlet))


def collect_issue_context(
    search_queries: list[str],
    match_keywords: list[str],
    base_articles: list[dict[str, Any]],
    max_articles: int = 20,
    max_per_outlet: int = 2,
    fetch_snippets: bool = True,
    max_snippet_fetches: int = 8,
) -> list[dict[str, Any]]:
    """Stage-2 deep cross-outlet collection:
    1) Full 1st-stage RSS pool matching (direct URLs & summaries, zero extra network cost)
    2) Google News RSS cross-search (Korean + English if query is ASCII)
    3) Trusted-outlet prioritization, low-trust filtering, per-outlet cap
    4) Direct article lead-paragraph snippet enrichment
    """
    cutoff = datetime.now(KST) - timedelta(days=4)
    scored_candidates: list[tuple[tuple[int, int, int, int], dict[str, Any]]] = []

    # 1) Match relevant articles already fetched across the full RSS pool
    clean_kws = [kw.strip().lower() for kw in match_keywords if kw and len(kw.strip()) >= 2]
    if clean_kws:
        for art in base_articles:
            title_l = art.get("title", "").lower()
            haystack = f"{title_l} {art.get('summary', '').lower()}"
            hits = sum(1 for kw in clean_kws if kw in haystack)
            title_hits = sum(1 for kw in clean_kws if kw in title_l)
            if hits >= 2 or (len(clean_kws) == 1 and hits == 1) or (title_hits >= 1 and len(clean_kws) <= 2):
                outlet = art.get("outlet", "")
                if _is_low_trust_outlet(outlet):
                    continue
                is_direct = 0 if "news.google.com/rss/articles" in art.get("link", "") else 1
                has_sum = 1 if len(art.get("summary", "")) >= 30 else 0
                trusted = 1 if _is_trusted_outlet(outlet) else 0
                scored_candidates.append(((hits + title_hits, trusted, is_direct, has_sum), art))

    # 2) Parallel Stage-2 search: Google News RSS (Korean + English if query is ASCII)
    clean_queries = [q.strip() for q in search_queries[:3] if q and q.strip()]
    search_buckets: list[list[dict[str, Any]]] = []

    if clean_queries:
        with ThreadPoolExecutor(max_workers=3) as pool:
            futs = []
            for q_clean in clean_queries:
                is_ascii_q = q_clean.isascii()
                encoded = urllib.parse.quote(f"{q_clean} when:3d")
                if is_ascii_q:
                    url = f"https://news.google.com/rss/search?q={encoded}&hl=en-US&gl=US&ceid=US:en"
                    src_label = "구글검색-Global"
                else:
                    url = f"https://news.google.com/rss/search?q={encoded}&hl=ko&gl=KR&ceid=KR:ko"
                    src_label = "구글검색"
                futs.append(pool.submit(_fetch_single_feed, src_label, "교차검색", "이슈", url, 10, cutoff, 15))

            for fut in as_completed(futs):
                try:
                    top_rows, _full = fut.result()
                    if top_rows:
                        search_buckets.append(top_rows)
                except Exception:
                    pass

    for art in _round_robin(search_buckets):
        outlet = art.get("outlet") or _extract_outlet(art.get("source", ""), art.get("title", ""), url=art.get("link", ""))
        if _is_low_trust_outlet(outlet):
            continue
        is_direct = 0 if "news.google.com/rss/articles" in art.get("link", "") else 1
        has_sum = 1 if len(art.get("summary", "")) >= 30 else 0
        trusted = 1 if _is_trusted_outlet(outlet) else 0
        title_l = art.get("title", "").lower()
        kw_hits = sum(1 for kw in clean_kws if kw in title_l) if clean_kws else 1
        scored_candidates.append(((kw_hits, trusted, is_direct, has_sum), art))

    # 3) Sort by quality & relevance, deduplicate by title, cap per-outlet count
    scored_candidates.sort(key=lambda pair: pair[0], reverse=True)
    selected: list[dict[str, Any]] = []
    seen_norm: set[str] = set()
    outlet_counts: dict[str, int] = {}

    for _score, item in scored_candidates:
        norm = _normalize_title(item.get("title", ""))
        if not norm or norm in seen_norm:
            continue
        outlet = item.get("outlet") or _extract_outlet(item.get("source", ""), item.get("title", ""), url=item.get("link", ""))
        if outlet_counts.get(outlet, 0) >= max_per_outlet:
            continue
        seen_norm.add(norm)
        outlet_counts[outlet] = outlet_counts.get(outlet, 0) + 1
        selected.append(dict(item))
        if len(selected) >= max_articles:
            break

    # 4) Direct article lead-paragraph snippet enrichment for richer facts & numbers
    if fetch_snippets and selected:
        to_enrich: list[tuple[int, str]] = []
        for idx, art in enumerate(selected):
            link = art.get("link", "")
            if not link or "news.google.com/rss/articles" in link:
                continue
            if len(art.get("summary", "")) < 260:
                to_enrich.append((idx, link))
            if len(to_enrich) >= max_snippet_fetches:
                break

        if to_enrich:
            with ThreadPoolExecutor(max_workers=6) as pool:
                sfuts = {
                    pool.submit(_fetch_article_snippet, link, 700, 4.0): idx
                    for idx, link in to_enrich
                }
                for fut in as_completed(sfuts):
                    idx = sfuts[fut]
                    try:
                        snippet = fut.result()
                    except Exception:
                        snippet = ""
                    if snippet and len(snippet) > len(selected[idx].get("summary", "")):
                        selected[idx]["summary"] = snippet

    return selected


def load_posted_history(history_path: Path, limit: int = 60) -> list[dict[str, Any]]:
    if not history_path.exists():
        return []
    data = json.loads(history_path.read_text(encoding="utf-8"))
    return list(data.get("posted", [])[-limit:])


def load_recent_archive_drafts(archive_dir: Path, days: int = 5) -> list[dict[str, Any]]:
    """Load archived draft metadata created within the last N days (including pending/rejected previews)."""
    if not archive_dir.exists():
        return []
    cutoff = datetime.now(KST) - timedelta(days=days)
    recent: list[tuple[datetime, dict[str, Any]]] = []
    for path in sorted(archive_dir.glob("*.json")):
        try:
            meta = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        created_str = (meta.get("created_kst") or "").strip()
        created_dt = None
        for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d"):
            try:
                created_dt = datetime.strptime(created_str, fmt).replace(tzinfo=KST)
                break
            except ValueError:
                continue
        if created_dt is None:
            created_dt = datetime.fromtimestamp(path.stat().st_mtime, tz=KST)
        if created_dt < cutoff:
            continue
        vs = meta.get("vs_json") or {}
        recent.append(
            (
                created_dt,
                {
                    "draft_id": meta.get("draft_id", path.stem),
                    "date": created_dt.strftime("%Y-%m-%d %H:%M"),
                    "title": vs.get("s1Title", ""),
                    "category": meta.get("category") or vs.get("category", ""),
                    "issue_cluster": meta.get("issue_cluster") or vs.get("issueCluster", ""),
                },
            )
        )
    recent.sort(key=lambda pair: pair[0])
    return [row for _dt, row in recent]


def load_posted_titles(history_path: Path) -> list[str]:
    return [row.get("title", "") for row in load_posted_history(history_path)]
