"""Independent WeChat article covers for the CLI and the web publisher."""
from __future__ import annotations

import filecmp
import hashlib
import io
import re
from pathlib import Path
from urllib.parse import unquote

from bs4 import BeautifulSoup
from PIL import Image, ImageDraw, ImageOps

from font_utils import pillow_font


def title_card(title, directory):
    """Render a local landscape cover without a provider or network request."""
    text = " ".join(title.split())[:64]
    if not text:
        raise ValueError("请提供文章标题或独立封面")
    fonts = [
        Path("/System/Library/Fonts/PingFang.ttc"),
        Path("/System/Library/Fonts/STHeiti Medium.ttc"),
        Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"),
        Path("C:/Windows/Fonts/msyh.ttc"),
        Path(__file__).resolve().parents[2] / "builtin/video-production/vendor/video-pipeline-sdk/assets/fonts/MaShanZheng-Regular.ttf",
    ]
    face = next((path for path in fonts if path.is_file()), None)
    if not face:
        raise ValueError("缺少中文字体，请指定独立封面")
    im = Image.new("RGB", (1200, 510), "#112f39")
    draw = ImageDraw.Draw(im)
    for radius in range(175, 476, 30):
        draw.ellipse((1210-radius, 525-radius, 1210+radius, 525+radius), outline="#24505a", width=2)
    draw.rounded_rectangle((78, 64, 177, 74), radius=5, fill="#ffbc74")
    for size in range(96, 35, -4):
        font = pillow_font(face, size)
        lines = [""]
        for phrase in re.split(r"(?<=[，。！？：、； ])", text):
            if not phrase:
                continue
            if font.getlength(lines[-1] + phrase) > 1000 and font.getlength(phrase) <= 1000:
                lines.append(phrase)
                continue
            for ch in phrase:
                if font.getlength(lines[-1] + ch) > 1000:
                    lines.append("")
                lines[-1] += ch
        if len(lines) * size * 1.26 <= 335:
            break
    # Avoid a one-character final line on long titles.
    if len(lines) > 1 and len(lines[-1]) < 3:
        lines[-1] = lines[-2][-2:] + lines[-1]
        lines[-2] = lines[-2][:-2]
    for i, line in enumerate(lines):
        y = 261 + (i - (len(lines) - 1) / 2) * size * 1.26
        draw.text((76, y), line.strip(), font=font, anchor="lm", fill="#fff8e9", stroke_width=1)
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=94)
    content = buf.getvalue()
    path = Path(directory) / ("cover-" + hashlib.sha256(content).hexdigest()[:16] + ".jpg")
    try:
        with path.open("xb") as stream:
            stream.write(content)
    except FileExistsError:
        if path.is_symlink() or path.read_bytes() != content:
            raise ValueError("自动封面路径冲突，请指定独立封面")
    return path


def html_images(html):
    return [img["src"] for img in BeautifulSoup(html, "html.parser").select("img[src]")]


def prepare(article, title, cover, sources, *, allow_body=False, resolve=None):
    base = Path(article).resolve().parent
    path = Path(cover).resolve() if cover else title_card(title, base)
    if not path.is_file():
        raise ValueError(f"封面文件不存在：{path}")
    if not allow_body:
        for src in sources:
            if resolve:
                item = resolve(src, article)
            elif src.startswith(("http:", "https:", "//", "data:")):
                continue
            else:
                item = base / unquote(src)
            if item and item.is_file() and filecmp.cmp(path, item, shallow=False):
                raise ValueError("封面与正文图片重复。请单独制作横版封面，或省略封面自动制作标题卡")
    with Image.open(path) as im:
        width, height = ImageOps.exif_transpose(im).size
        if not allow_body and (width < 800 or abs(width / height - 2.35) > 0.1):
            raise ValueError(f"封面尺寸 {width}×{height} 不合适，请提供宽度至少 800 的 2.35:1 横图或使用自动标题卡")
    return str(path)
