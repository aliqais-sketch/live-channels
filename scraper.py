import asyncio
import aiohttp
import json
import re
import os

# الباقات والقنوات المطلوبة
TARGET_CATEGORIES = {
    "beIN Sports": [r"bein\s*sport", r"bein\s*hd", r"bein\s*4k", r"bein\s*max", r"بين\s*سبورت"],
    "OSN": [r"\bosn\b", r"osn\s*movies", r"osn\s*yahala", r"osn\s*series"],
    "SSC Sports": [r"\bssc\b", r"ssc\s*sport", r"ssc\s*extra"],
    "MBC & Entertainment": [r"\bmbc\b", r"shahid", r"rotana", r"روتانا"],
}

EXCLUDE_KEYWORDS = ["france", "turkey", "tr:", "fr:", "es:", "usa:", "low"]

# مصادر أساسية متجددة + البحث التلقائي في أحدث مستودعات GitHub
BASE_M3U_URLS = [
    "https://iptv-org.github.io/iptv/languages/ara.m3u",
    "https://iptv-org.github.io/iptv/categories/sports.m3u",
]

REPO_QUERIES = [
    "arabic+iptv+m3u",
    "bein+sports+m3u",
    "iptv+ar+m3u",
]

GITHUB_TOKEN = os.getenv("GITHUB_TOKEN", "")
HEADERS = {"User-Agent": "Mozilla/5.0"}
if GITHUB_TOKEN:
    HEADERS["Authorization"] = f"token {GITHUB_TOKEN}"


async def search_github_repos(session):
    """البحث في أحدث المستودعات المحدّثة وجلب روابط ملفات M3U بداخلها"""
    raw_urls = set(BASE_M3U_URLS)
    for q in REPO_QUERIES:
        url = f"https://api.github.com/search/repositories?q={q}&sort=updated&order=desc&per_page=8"
        try:
            async with session.get(url, headers=HEADERS, timeout=10) as resp:
                if resp.status != 200:
                    continue
                data = await resp.json()
                for repo in data.get("items", []):
                    full_name = repo.get("full_name")
                    branch = repo.get("default_branch", "main")
                    # جلب قائمة الملفات في المستودع
                    contents_url = f"https://api.github.com/repos/{full_name}/contents"
                    try:
                        async with session.get(contents_url, headers=HEADERS, timeout=8) as c_resp:
                            if c_resp.status == 200:
                                files = await c_resp.json()
                                if isinstance(files, list):
                                    for f in files:
                                        name = f.get("name", "").lower()
                                        dl_url = f.get("download_url")
                                        if dl_url and name.endswith((".m3u", ".m3u8")):
                                            raw_urls.add(dl_url)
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

            # البحث عن رابط البث في السطر التالي (مع تخطي أسطر #EXTVLCOPT إن وجدت)
            for j in range(i + 1, min(i + 4, len(lines))):
                next_line = lines[j].strip()
                if next_line.startswith("http"):
                    channels.append({
                        "name": name,
                        "category": category,
                        "logo": logo,
                        "url": next_line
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
    connector = aiohttp.TCPConnector(ssl=False, limit=100)
    async with aiohttp.ClientSession(connector=connector, headers={"User-Agent": "Mozilla/5.0"}) as session:
        m3u_urls = await search_github_repos(session)
        print(f"Found {len(m3u_urls)} M3U sources.")
        candidates = {}

        for url in m3u_urls:
            try:
                async with session.get(url, timeout=10) as resp:
                    if resp.status == 200:
                        text = await resp.text(errors="ignore")
                        for ch in parse_m3u(text):
                            candidates[ch["url"]] = ch
            except Exception:
                continue

        print(f"Testing {len(candidates)} matched channels...")
        sem = asyncio.Semaphore(50)
        tasks = [check_stream(session, sem, ch) for ch in candidates.values()]
        results = await asyncio.gather(*tasks)
        working_channels = [ch for ch in results if ch is not None]

        working_channels.sort(key=lambda x: (x["category"], x["name"]))
        with open("channels.json", "w", encoding="utf-8") as f:
            json.dump(working_channels, f, ensure_ascii=False, indent=2)

        print(f"Done! Saved {len(working_channels)} working channels.")


if __name__ == "__main__":
    asyncio.run(main())
