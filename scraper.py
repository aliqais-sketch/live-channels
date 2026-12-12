import asyncio
import aiohttp
import json
import re
import os
from urllib.parse import quote

# 1. جميع الباقات المطلوبة بتغطية شاملة لأسمائها
TARGET_CATEGORIES = {
    "beIN Sports": [
        r"bein\s*sport", r"bein\s*hd", r"bein\s*fhd", r"bein\s*4k",
        r"bein\s*max", r"bein\s*xtra", r"bein\s*extra", r"bein\s*afc",
        r"bein\s*nba", r"bein\s*english", r"bein\s*\d+", r"بين\s*سبورت"
    ],
    "OSN": [
        r"\bosn\b", r"osn\s*movies", r"osn\s*yahala", r"osn\s*series",
        r"osn\s*action", r"osn\s*kids", r"osn\s*comedy", r"osn\s*showcase"
    ],
    "Alwan Sports": [
        r"alwan\s*sport", r"alwan", r"الوان\s*سبورت", r"ألوان\s*سبورت"
    ],
    "StarzPlay": [
        r"starz\s*play", r"starzplay", r"ستارز\s*بلاي"
    ],
    "ART": [
        r"\bart\b", r"art\s*aflam", r"art\s*hekayat", r"art\s*cinema",
        r"art\s*حكايات", r"art\s*افلام", r"art\s*أفلام"
    ],
    "SSC Sports": [
        r"\bssc\b", r"ssc\s*sport", r"ssc\s*extra", r"ssc\s*\d+"
    ],
    "MBC & Entertainment": [
        r"\bmbc\b", r"shahid", r"rotana", r"روتانا"
    ],
}

# استبعاد القنوات المقيدة جغرافياً أو ذات الدقة المنخفضة أو غير العربية
EXCLUDE_KEYWORDS = [
    "geo-blocked", "france", "turkey", "tr:", "fr:", "es:", "usa:",
    "low", "360p", "480p", "240p", " sd", "(sd)", "[sd]"
]

# كلمات بحث موسّعة في GitHub
REPO_QUERIES = [
    "arabic+iptv+m3u",
    "bein+sports+m3u",
    "osn+iptv+m3u",
    "iptv+ar+m3u",
    "starzplay+m3u",
    "art+aflam+m3u",
    "alwan+sports+m3u",
]

BASE_M3U_URLS = [
    "https://iptv-org.github.io/iptv/languages/ara.m3u",
    "https://iptv-org.github.io/iptv/categories/sports.m3u",
]

GITHUB_TOKEN = os.getenv("GITHUB_TOKEN", "")
HEADERS = {"User-Agent": "Mozilla/5.0"}
if GITHUB_TOKEN:
    HEADERS["Authorization"] = f"token {GITHUB_TOKEN}"


def quality_rank(name):
    """ترتيب القنوات بحيث تظهر الدقة الأعلى أولاً"""
    n = name.lower()
    if any(k in n for k in ["4k", "uhd", "2160"]):
        return 0
    if any(k in n for k in ["fhd", "1080", "hevc", "h265"]):
        return 1
    if any(k in n for k in ["hd", "720"]):
        return 2
    return 3


async def search_github_repos(session):
    """البحث العميق في أحدث المستودعات وجلب كل ملفات M3U حتى داخل المجلدات الفرعية"""
    raw_urls = set(BASE_M3U_URLS)
    seen_repos = set()

    for q in REPO_QUERIES:
        url = f"https://api.github.com/search/repositories?q={q}&sort=updated&order=desc&per_page=10"
        try:
            async with session.get(url, headers=HEADERS, timeout=10) as resp:
                if resp.status != 200:
                    continue
                data = await resp.json()
                for repo in data.get("items", []):
                    full_name = repo.get("full_name")
                    if not full_name or full_name in seen_repos:
                        continue
                    seen_repos.add(full_name)
                    branch = repo.get("default_branch", "main")

                    # جلب شجرة الملفات بالكامل (شاملة المجلدات الفرعية)
                    tree_url = f"https://api.github.com/repos/{full_name}/git/trees/{branch}?recursive=1"
                    try:
                        async with session.get(tree_url, headers=HEADERS, timeout=10) as t_resp:
                            if t_resp.status == 200:
                                tree_data = await t_resp.json()
                                for item in tree_data.get("tree", []):
                                    path = item.get("path", "")
                                    if item.get("type") == "blob" and path.lower().endswith((".m3u", ".m3u8")):
                                        encoded_path = quote(path)
                                        raw_urls.add(f"https://raw.githubusercontent.com/{full_name}/{branch}/{encoded_path}")
                    except Exception:
                        continue
        except Exception:
            continue
    return list(raw_urls)


def match_category(channel_name):
    name_lower = channel_name.lower()
    if any(bad in name_lower for bad in EXCLUDE_KEYWORDS):
        return None
    for category, patterns in TARGET_CATEGORIES.items():
        if any(re.search(p, name_lower) for p in patterns):
            return category
    return None


def parse_m3u(content):
    channels = []
    lines = content.splitlines()
    for i, line in enumerate(lines):
        if line.startswith("#EXTINF"):
            name = line.split(",")[-1].strip()
            category = match_category(name)
            if not category:
                continue

            logo_match = re.search(r'tvg-logo="([^"]+)"', line)
            logo = logo_match.group(1) if logo_match else ""

            for j in range(i + 1, min(i + 4, len(lines))):
                next_line = lines[j].strip()
                if next_line.startswith("http"):
                    channels.append({
                        "name": name,
                        "category": category,
                        "logo": logo,
                        "url": next_line,
                        "quality": quality_rank(name)
                    })
                    break
    return channels


async def check_stream(session, sem, ch):
    async with sem:
        try:
            async with session.get(ch["url"], timeout=5, allow_redirects=True) as resp:
                if resp.status == 200:
                    return ch
        except Exception:
            pass
    return None


async def main():
    connector = aiohttp.TCPConnector(ssl=False, limit=120)
    async with aiohttp.ClientSession(connector=connector, headers={"User-Agent": "Mozilla/5.0"}) as session:
        m3u_urls = await search_github_repos(session)
        print(f"Found {len(m3u_urls)} M3U sources.")
        candidates = {}

        # جلب القوائم بالتوازي لتسريع العملية
        fetch_sem = asyncio.Semaphore(20)
        async def fetch_m3u(u):
            async with fetch_sem:
                try:
                    async with session.get(u, timeout=10) as resp:
                        if resp.status == 200:
                            text = await resp.text(errors="ignore")
                            return parse_m3u(text)
                except Exception:
                    return []
            return []

        all_parsed = await asyncio.gather(*[fetch_m3u(u) for u in m3u_urls])
        for ch_list in all_parsed:
            for ch in ch_list:
                candidates[ch["url"]] = ch

        print(f"Testing {len(candidates)} matched channels...")
        check_sem = asyncio.Semaphore(60)
        results = await asyncio.gather(*[check_stream(session, check_sem, ch) for ch in candidates.values()])
        working_channels = [ch for ch in results if ch is not None]

        # ترتيب حسب القسم -> الدقة الأعلى أولاً -> الاسم
        working_channels.sort(key=lambda x: (x["category"], x["quality"], x["name"]))

        # إزالة حقل quality الداخلي قبل الحفظ
        for ch in working_channels:
            ch.pop("quality", None)

        with open("channels.json", "w", encoding="utf-8") as f:
            json.dump(working_channels, f, ensure_ascii=False, indent=2)

        print(f"Done! Saved {len(working_channels)} working channels.")


if __name__ == "__main__":
    asyncio.run(main())
