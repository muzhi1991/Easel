"""Find a small set of Baidu Images candidates for visual review."""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import re
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

import requests
from PIL import Image, ImageOps

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "shared" / "scripts"))
from output_paths import OutputPathError, validate_output_path, validate_project_dir

SEARCH = "https://image.baidu.com/search/acjson"
HEADERS = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
           "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/132.0.0.0 Safari/537.36"}
# Only fetch from known media hosts. Other source links are for manual inspection.
MEDIA = re.compile(r"https://(?:(?:(?:img|t|gimg|pics)\d+|timgsa)\.baidu\.com"
                   r"|(?:pic\.rmb|b\d+|dss\d+)\.bdstatic\.com|q\d+\.itc\.cn"
                   r"|(?:mmbiz|inews|img\d+)\.qpic\.cn|n\.sinaimg\.cn|image\.thepaper\.cn"
                   r"|www\.news\.cn|images\.cnblogs\.com|i\.chinanews\.com\.cn)/[^\s\\]+")
MAX_BYTES = 10 * 1024 * 1024


def fetch(url, **kwargs):
    headers = HEADERS.copy()
    if urlsplit(url).hostname.endswith((".baidu.com", ".bdstatic.com")):
        headers["Referer"] = "https://image.baidu.com/"
    with requests.get(url, headers=headers, timeout=(4, 7), stream=True,
                      allow_redirects=False, **kwargs) as response:
        if response.status_code != 200:
            raise ValueError(f"HTTP {response.status_code}")
        data = bytearray()
        for chunk in response.iter_content(65536):
            data.extend(chunk)
            if len(data) > MAX_BYTES:
                raise ValueError("响应过大")
        return bytes(data)


def search(query):
    params = dict(word=query, queryWord=query, tn="resultjson_com", ipn="rj",
                  pn=0, rn=20, ie="utf-8", cl=2, lm=-1)
    payload = json.loads(fetch(SEARCH, params=params), strict=False)
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
        raise ValueError("百度未返回图片列表")
    seen = set()
    for item in payload["data"]:
        if not isinstance(item, dict) or str(item.get("adType", 0)) != "0":
            continue
        links = item.get("replaceUrl")
        if not isinstance(links, list) or not links or not isinstance(links[0], dict):
            continue
        page = links[0].get("FromURL") or links[0].get("FromUrl")
        original = links[0].get("ObjURL") or links[0].get("ObjUrl")
        if not all(isinstance(u, str) and u.startswith(("http://", "https://"))
                   for u in (page, original)) or original in seen:
            continue
        seen.add(original)
        yield dict(title=item.get("fromPageTitleEnc"), source=page, image=original,
                   date_hint=item.get("bdImgnewsDate") or None,
                   preview=item.get("hoverURL") or item.get("thumbURL"))


def photo(row):
    for key in ("image", "preview"):
        url = row[key]
        if not isinstance(url, str):
            continue
        url = url.replace("http://", "https://", 1) if url.startswith("http://") else url
        if not MEDIA.fullmatch(url):
            continue
        try:
            with Image.open(io.BytesIO(fetch(url)), formats=["JPEG", "PNG", "WEBP"]) as im:
                if min(im.size) < (240 if key == "preview" else 300) or im.width * im.height > 24_000_000:
                    continue
                out = ImageOps.exif_transpose(im).convert("RGB")
                out.thumbnail((2000, 2000))
                return out, key
        except (OSError, ValueError, Image.DecompressionBombError, requests.RequestException):
            continue
    return None


def collect(query, project, limit, recent=False):
    root = validate_project_dir(project)
    found = []
    seen = set()
    rows = list(search(query))[:20]
    if recent:
        # Rank hints only. The article's date and scene still need visual review.
        rows.sort(key=lambda row: str(row["date_hint"] or ""), reverse=True)
        # Shopping listings often swamp searches for real-life retail scenes.
        rows.sort(key=lambda row: bool(re.match(
            r"https?://(?:[a-z0-9-]+\.)*(?:taobao|tmall|jd)\.com/", row["source"], re.I)))
    deadline = time.monotonic() + 30
    for row in rows:
        if time.monotonic() >= deadline:
            break
        result = photo(row)
        if result is None:
            continue
        im, kind = result
        encoded = io.BytesIO()
        im.save(encoded, "JPEG", quality=92)
        digest = hashlib.sha256(encoded.getvalue()).hexdigest()[:20]
        if digest in seen:
            continue
        seen.add(digest)
        target = validate_output_path(root / "assets" / "candidates" / f"{digest}.jpg")
        if target != root / "assets" / "candidates" / f"{digest}.jpg":
            raise OutputPathError("候选路径含链接，拒绝写入")
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            with target.open("xb") as stream:
                stream.write(encoded.getvalue())
        except FileExistsError:
            if target.stat().st_size != encoded.tell() or target.read_bytes() != encoded.getvalue():
                raise OutputPathError("候选文件已变更，拒绝覆盖")
        found.append(dict(row, file=str(target), kind=kind, size=im.size))
        if len(found) == limit:
            break
    if not found:
        print(f"检索到 {len(rows)} 条有来源的结果，无可用图片，请换关键词或渠道", file=sys.stderr)
    return found


def main():
    parser = argparse.ArgumentParser(description="百度图片候选，日期只作线索，须看图核实")
    parser.add_argument("query")
    parser.add_argument("--project", required=True)
    parser.add_argument("--recent", action="store_true", help="按检索日期线索优先查看近期候选")
    parser.add_argument("--limit", type=int, choices=range(1, 7), default=4)
    args = parser.parse_args()
    try:
        results = collect(args.query, args.project, args.limit, args.recent)
    except (OutputPathError, RuntimeError) as exc:
        parser.error(f"请检查 --project 和工作空间：{exc}")
    except (ValueError, requests.RequestException) as exc:
        parser.exit(1, f"百度图片不可用，请换渠道（{type(exc).__name__}）\n")
    except OSError as exc:
        parser.exit(1, f"候选文件写入失败：{exc}\n")
    print(json.dumps(results, ensure_ascii=False, indent=2))
    return 0 if results else 1


if __name__ == "__main__":
    sys.exit(main())
