"""Export the 18-row resource table for sharing as a standalone PNG."""
from functools import lru_cache
from subprocess import check_output

from PIL import Image, ImageDraw, ImageFont

from overview import ROOT, SHARING, sections

INK = "#153249"
SUB = "#435e70"
COLORS = {
    "竞争共享": ("#e5f5ef", "#086155"),
    "水位限制": ("#e8f1fc", "#275380"),
    "静态分区": ("#fff0da", "#884113"),
    "每路限宽": ("#fff0da", "#884113"),
    "动态借用": ("#f1eafa", "#67449b"),
    "无对应": ("#f3f6f7", SUB),
    "无直接映射": ("#f3f6f7", SUB),
}


@lru_cache(None)
def font(size, bold):
    family = "Source Han Sans CN" + (":style=Bold" if bold else "")
    path = check_output(["fc-match", "-f", "%{file}", family], text=True)
    face = ImageFont.truetype(path, size * 2)
    if face.getname()[0] != "Source Han Sans CN":
        raise RuntimeError("Install Source Han Sans CN to render the table")
    return face


def render():
    canvas = Image.new("RGB", (2544, 1880), "white")
    draw = ImageDraw.Draw(canvas)

    def label(x, y, value, size=17, color=INK, bold=False, center=False, width=None):
        face = font(size, bold)
        if width and draw.textlength(value, font=face) > width * 2:
            raise ValueError(f"Text too wide: {value}")
        draw.text((2*x, 2*y), value, font=face, anchor="mm" if center else "lm", fill=color)

    label(32, 39, "SMT 资源共享对照", 31, bold=True)
    label(32, 83, "Zen 4 与 Zen 5 的 18 项分类逐项相同。XS-GEM5 按普通 SMT2 双活配置归类，未开启 SpMT。", 18, SUB)
    label(941, 40, "Zen 4   /   Zen 5   /   XS-GEM5", 20, "#086155", True)
    cols = [32, 359, 500, 641, 823, 1240]
    heads = ("资源", "Zen 4", "Zen 5", "XS-GEM5 SMT2", "XS 的对应结构与限制")
    rows = sections()[SHARING]
    for i, row in enumerate([heads, *rows]):
        y = 111 + i * 37
        for j, (value, left, right) in enumerate(zip(row, cols, cols[1:])):
            centered = 1 <= j <= 3
            bg, fg = ("white", INK)
            if not i:
                bg, fg = INK, "white"
            elif centered:
                bg, fg = COLORS[value.lstrip("≈ ")]
            elif i % 2 == 0:
                bg = "#f7f9fb"
            draw.rectangle((2*left, 2*y, 2*right-2, 2*y+72), fill=bg)
            x = (left+right)/2 if centered else left+12
            label(x, y+17, value, 17, fg, centered or not i, centered, right-left-22)
        draw.line((64, 2*y+73, 2480, 2*y+73), fill="#d4dee6")
    label(32, 841, "竞争共享按需分配，水位限制设单线程上限，静态分区只用本线程份额。Dispatch 一行描述带宽，无法据此判断同拍服务几个线程。", 16, SUB)
    label(32, 873, "动态借用按对侧占用和预留量设限。→ 表示双活且对侧占用很低时，降低对侧预留前后的上限。≈ 表示只作功能对照。", 16, SUB)
    label(32, 910, "AMD 优化手册   #57647 表 4 · 第 45 页     /     #58455 表 10 · 第 60 页      ｜      XS-GEM5 75a7284 · Classic 缓存      ｜      香山 RTL 尚未实现 SMT", 15, INK, True)
    return canvas


if __name__ == "__main__":
    render().save(ROOT / "data/figures/sharing.png", optimize=True)
