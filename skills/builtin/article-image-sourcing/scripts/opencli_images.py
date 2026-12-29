"""Use only the locally selected OpenCLI profile for image research."""
import argparse
import json
import time
import uuid
from pathlib import Path
import re
import subprocess
import sys
from urllib.parse import quote, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "shared/scripts"))
from output_paths import validate_output_path, validate_project_dir


def command(action, query, project=None):
    config = Path.home() / ".config/easel/image-search-profile"
    profile = config.read_text(encoding="utf-8").strip() if config.is_file() else ""
    if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,79}", profile):
        raise ValueError(f"请在 {config} 填入 opencli profile list 对应的搜图配置 ID")
    cmd = ["opencli", "--profile", profile]
    if not query.strip() or query.strip().startswith("-"):
        raise ValueError("请提供公开搜索词或笔记链接")
    if action == "download":
        url = urlsplit(query)
        if not project or url.scheme not in {"http", "https"} or url.hostname not in {
            "www.xiaohongshu.com", "xiaohongshu.com", "xhslink.com", "www.xhslink.com"
        }:
            raise ValueError("下载需提供小红书链接和 --project")
        root = validate_project_dir(project)
        directory = validate_output_path(root / "assets/candidates")
        if not directory.is_relative_to(root):
            raise ValueError("下载目录超出当前项目")
        directory.mkdir(parents=True, exist_ok=True)
        return cmd + ["xiaohongshu", "download", query, "--output", str(directory)]
    flags = ["--note-type", "image", "--sort", "latest"] if action == "xiaohongshu" else []
    return cmd + [action, "search", query, *flags, "--limit", "5", "-f", "json"]


def visible_notes(client, query):
    """The new XHS search UI can show results even when the sort chip is unavailable."""
    browser = [*client, "browser", "easel-images-" + uuid.uuid4().hex[:10]]
    url = "https://www.xiaohongshu.com/search_result?keyword=" + quote(query, safe="") + "&source=web_explore_feed"
    extract = """
    Array.from(document.querySelectorAll('section.note-item'))
      .filter(el => el.offsetWidth && !el.querySelector('.play-icon'))
      .map(el => ({
        title: el.innerText.slice(0, 180),
        url: (el.querySelector('a.cover.mask') || el.querySelector('a[href*="/search_result/"]') ||
              el.querySelector('a[href*="/explore/"]'))?.href
      }))
      .filter(row => row.url && new URL(row.url).origin === "https://www.xiaohongshu.com")
      .slice(0, 5)
    """
    try:
        subprocess.run([*browser, "open", url], check=True, timeout=25, stdout=subprocess.DEVNULL)
        for _ in range(3):
            time.sleep(2)
            result = subprocess.run([*browser, "eval", extract], capture_output=True, text=True,
                                    check=True, timeout=12)
            rows = json.loads(result.stdout)
            if isinstance(rows, list) and rows:
                print(json.dumps(rows, ensure_ascii=False))
                return 0
        return 1
    finally:
        subprocess.run([*browser, "close"], timeout=10, stdout=subprocess.DEVNULL)


def main():
    parser = argparse.ArgumentParser(description="只读搜图，绑定独立浏览器配置")
    parser.add_argument("action", choices=["xiaohongshu", "weixin", "download"])
    parser.add_argument("query")
    parser.add_argument("--project")
    args = parser.parse_args()
    try:
        cmd = command(args.action, args.query, args.project)
        if args.action == "xiaohongshu":
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=90)
            if result.returncode and ("filter chip" in result.stderr or "masonry" in result.stderr):
                print("筛选器不可用，改读同一配置的页面结果，请逐条核实时间。", file=sys.stderr)
                return visible_notes(cmd[:3], args.query)
            print(result.stdout, end="")
            print(result.stderr, end="", file=sys.stderr)
            return result.returncode
        return subprocess.run(cmd, timeout=90).returncode
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"OpenCLI 搜图未完成，请改用公开来源：{exc}\n")


if __name__ == "__main__":
    sys.exit(main())
