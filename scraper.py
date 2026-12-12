import asyncio
import aiohttp
import json
import re
import os
from urllib.parse import quote

# 1. تغطية شاملة لكل صيغ أسماء الباقات (مع أو بدون مسافات ورموز)
TARGET_CATEGORIES = {
    "beIN Sports": [
        r"bein", r"بين\s*سبورت", r"بي\s*ان\s*سبورت"
    ],
    "OSN": [
        r"\bosn\b", r"osn[\s_\-]", r"[\s_\-]osn", r"yahala", r"يا\s*هلا"
    ],
    "Alwan Sports": [
        r"alwan", r"الوان", r"ألوان"
    ],
    "StarzPlay": [
        r"starz", r"ستارز"
    ],
    "ART": [
        r"\bart\b", r"art[\s_\-](aflam|hekayat|cinema|1|2)", r"ايه\s*ار\s*تي", r"حكايات"
    ],
    "SSC Sports": [
        r"\bssc\b", r"ssc[\s_\-]*\d+", r"ssc[\s_\-]*sport", r"ssc[\s_\-]*extra"
    ],
    "MBC & Entertainment": [
        r"\bmbc\b", r"mbc[\s_\-]*\d+", r"shahid", r"rotana", r"روتانا"
    ],
}

# استبعاد القنوات غير العربية أو المقيدة أو ضعيفة الدقة
EXCLUDE_KEYWORDS = [
    "geo-blocked", "france", "turkey", "tr:", "fr:", "es:", "usa:", "us:",
    "uk:", "de:", "it:", "nl:", "pt:", "br:", "low", "360p", "480p", "240p",
    " sd", "(sd)", "[sd]", "beinsports fr", "bein fr", "bein tr", "bein es", "bein us"
]

# كلمات لفلترة أسماء ملفات M3U قبل تحميلها لتجنب تحميل آلاف الملفات الأجنبية
ALLOWED_FILE_HINTS = [
    "ar", "arab", "bein", "sport", "osn", "ssc", "mbc", "alwan", "starz",
    "art", "iptv", "live", "all", "playlist", "index", "tv", "mix", "world", "channels"
]

REPO_QUERIES = [
    "arabic+iptv+m3u",
    "bein+sports+m3u",
    "osn+iptv+m3u",
    "iptv+ar+m3u",
    "starzplay+m3u",
    "alwan+sports+m3u",
]

BASE_M3U_URLS = [
    "https://iptv-org.github.io/iptv/languages/ara.m3u",
    "https://iptv-org.github.io/iptv/categories/sports.m3u",
]

GITHUB_TOKEN = os.getenv("GITHUB_TOKEN", "")
HEADERS = {"User-Agent": "VLC/3.0.18 LibVLC/3.0.18"}
if GITHUB_TOKEN:
    HEADERS["Authorization"] = f"token {GITHUB_TOKEN}"


def quality_rank(name):
    n = name.lower()
    if any(k in n for k in ["4k", "uhd", "2160"]):
        return 0
    if any(k in n for k in ["fhd", "1080", "hevc", "h265"]):
        return 1
    if any(k in n for k in ["hd", "720"]):
        return 2
    return 3


def is_relevant_m3u(path):
    p = path.lower()
    if not p.endswith((".m3u", ".m3u8")):
        return False
    # تجاهل ملفات الدول الأجنبية في المستودعات الضخمة
    if "/streams/" in p and not any(x in p for x in ["/ar", "/sa", "/qa", "/ae", "/eg", "/iq", "/kw", "/jo", "/lb"]):
        return False
    return any(hint in p for hint in ALLOWED_FILE_HINTS)


async def search_github_repos(session):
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

                    tree_url = f"https://api.github.com/repos/{full_name}/git/trees/{branch}?recursive=1"
                    try:
                        async with session.get(tree_url, headers=HEADERS, timeout=10) as t_resp:
                            if t_resp.status == 200:
                                tree_data = await t_resp.json()
                                count_for_repo = 0
                                for item in tree_data.get("tree", []):
                                    path = item.get("path", "")
                                    if item.get("type") == "blob" and is_relevant_m3u(path):
                                        encoded_path = quote(path)
                                        raw_urls.add(f"https://raw.githubusercontent.com/{full_name}/{branch}/{encoded_path}")
                                        count_for_repo += 1
                                        if count_for_repo >= 15:  # حد أقصى لكل مستودع لمنع التضخم
                                            break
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
            async with session.get(ch["url"], timeout=6, allow_redirects=True) as resp:
                if resp.status in (200, 206):
                    return ch
        except Exception:
            pass
    return None


async def main():
    connector = aiohttp.TCPConnector(ssl=False, limit=120)
    async with aiohttp.ClientSession(connector=connector, headers={"User-Agent": "VLC/3.0.18 LibVLC/3.0.18"}) as session:
        m3u_urls = await search_github_repos(session)
        print(f"Found {len(m3u_urls)} relevant M3U sources.")
        candidates = {}

        fetch_sem = asyncio.Semaphore(15)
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

        working_channels.sort(key=lambda x: (x["category"], x["quality"], x["name"]))
        for ch in working_channels:
            ch.pop("quality", None)

        with open("channels.json", "w", encoding="utf-8") as f:
            json.dump(working_channels, f, ensure_ascii=False, indent=2)

        print(f"Done! Saved {len(working_channels)} working channels.")


if __name__ == "__main__":
    asyncio.run(main())
