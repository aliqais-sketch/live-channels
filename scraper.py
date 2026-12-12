import asyncio
import aiohttp
import json
import re
import os

# الباقات والقنوات المطلوبة (يمكنك التعديل عليها لاحقاً)
TARGET_CATEGORIES = {
    "beIN Sports": [r"bein\s*sport", r"bein\s*hd", r"bein\s*4k", r"bein\s*max", r"بين\s*سبورت"],
    "OSN": [r"\bosn\b", r"osn\s*movies", r"osn\s*yahala", r"osn\s*series"],
    "SSC Sports": [r"\bssc\b", r"ssc\s*sport", r"ssc\s*extra"],
    "MBC & Entertainment": [r"\bmbc\b", r"shahid", r"rotana", r"روتانا"],
}

EXCLUDE_KEYWORDS = ["france", "turkey", "tr:", "fr:", "es:", "usa:", "low"]

SEARCH_QUERIES = [
    "bein m3u in:path,file",
    "osn m3u in:path,file",
    "arabic iptv m3u in:path,file",
]

GITHUB_TOKEN = os.getenv("GITHUB_TOKEN", "")
HEADERS = {"Authorization": f"token {GITHUB_TOKEN}"} if GITHUB_TOKEN else {}


async def search_github_m3u(session):
    raw_urls = set()
    for q in SEARCH_QUERIES:
        url = f"https://api.github.com/search/code?q={q}&sort=indexed&order=desc&per_page=10"
        try:
            async with session.get(url, headers=HEADERS, timeout=10) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    for item in data.get("items", []):
                        html_url = item.get("html_url", "")
                        raw_url = html_url.replace("github.com", "raw.githubusercontent.com").replace("/blob/", "/")
                        if raw_url.endswith((".m3u", ".m3u8")):
                            raw_urls.add(raw_url)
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

            if i + 1 < len(lines) and lines[i + 1].startswith("http"):
                stream_url = lines[i + 1].strip()
                channels.append({
                    "name": name,
                    "category": category,
                    "logo": logo,
                    "url": stream_url
                })
    return channels


async def check_stream(session, sem, ch):
    async with sem:
        try:
            async with session.get(ch["url"], timeout=4, allow_redirects=True) as resp:
                if resp.status == 200:
                    return ch
        except Exception:
            pass
    return None


async def main():
    connector = aiohttp.TCPConnector(ssl=False, limit=100)
    async with aiohttp.ClientSession(connector=connector, headers={"User-Agent": "Mozilla/5.0"}) as session:
        m3u_urls = await search_github_m3u(session)
        candidates = {}

        for url in m3u_urls:
            try:
                async with session.get(url, timeout=8) as resp:
                    if resp.status == 200:
                        text = await resp.text(errors="ignore")
                        for ch in parse_m3u(text):
                            candidates[ch["url"]] = ch
            except Exception:
                continue

        sem = asyncio.Semaphore(50)
        tasks = [check_stream(session, sem, ch) for ch in candidates.values()]
        results = await asyncio.gather(*tasks)
        working_channels = [ch for ch in results if ch is not None]

        working_channels.sort(key=lambda x: (x["category"], x["name"]))
        with open("channels.json", "w", encoding="utf-8") as f:
            json.dump(working_channels, f, ensure_ascii=False, indent=2)

        print(f"Done! Found {len(working_channels)} working channels.")


if __name__ == "__main__":
    asyncio.run(main())
