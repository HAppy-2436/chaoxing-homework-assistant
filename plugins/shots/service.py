# -*- coding: utf-8 -*-
"""把服务器实验的终端输出渲染成「终端风格截图」（黑底等宽字）。

SSH 实验没有图形界面可截屏——把真实输出渲染成图片，实验报告贴图就有据可依。
PIL 渲染（python-docx 依赖链已带 Pillow）。
"""
from __future__ import annotations
import os
from pathlib import Path

_FONT_CANDIDATES = [
    r"C:\Windows\Fonts\consola.ttf", r"C:\Windows\Fonts\cour.ttf",
    r"C:\Windows\Fonts\lucon.ttf", r"C:\Windows\Fonts\simsun.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
]
_TITLE_FONT_CANDIDATES = [
    r"C:\Windows\Fonts\msyh.ttc", r"C:\Windows\Fonts\msyhbd.ttc",
    r"C:\Windows\Fonts\simhei.ttf", r"C:\Windows\Fonts\simsun.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
]


def _pick_font(paths: list, size: int):
    from PIL import ImageFont
    for fp in paths:
        try:
            if os.path.exists(fp):
                return ImageFont.truetype(fp, size)
        except Exception:
            continue
    try:
        return ImageFont.load_default(size=size)
    except Exception:
        return ImageFont.load_default()


def render_terminal_shot(text: str, out_path: str, title: str = "服务器实验输出",
                         max_lines: int = 70, max_cols: int = 120):
    """终端输出文本 → PNG 截图（黑底、标题栏、等宽字）。失败返回 None。"""
    try:
        from PIL import Image, ImageDraw
    except Exception:
        return None
    try:
        lines = [ln[:max_cols] for ln in str(text or "").splitlines()[:max_lines]]
        if not lines:
            return None
        font = _pick_font(_FONT_CANDIDATES, 15)
        tfont = _pick_font(_TITLE_FONT_CANDIDATES, 15)
        pad, line_h, bar_h = 14, 21, 32
        probe = Image.new("RGB", (10, 10))
        d0 = ImageDraw.Draw(probe)
        widths = []
        for ln in lines:
            try:
                widths.append(d0.textlength(ln, font=font))
            except Exception:
                widths.append(len(ln) * 9)
        try:
            t_w = d0.textlength(str(title), font=tfont)
        except Exception:
            t_w = len(str(title)) * 12
        w = int(max(max(widths + [t_w]) + pad * 2, 420))
        h = int(pad * 2 + bar_h + line_h * len(lines) + 8)
        img = Image.new("RGB", (w, h), (18, 18, 24))
        d = ImageDraw.Draw(img)
        d.rectangle([0, 0, w, bar_h], fill=(52, 52, 64))
        d.text((pad, 7), str(title)[:max_cols], font=tfont, fill=(225, 225, 235))
        y = bar_h + pad // 2
        for ln in lines:
            d.text((pad, y), ln, font=font, fill=(190, 220, 190))
            y += line_h
        Path(out_path).parent.mkdir(parents=True, exist_ok=True)
        img.save(out_path)
        return out_path
    except Exception:
        return None