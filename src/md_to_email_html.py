#!/usr/bin/env python3
"""Convert stock-report markdown to email-safe HTML.

Supported markdown:
- # / ## / ### headings
- paragraphs and "- " bullets
- **bold** and [label](https://example.com) links
- GitHub-style tables:
    | 板块 | 龙头 | 涨幅 |
    | --- | --- | ---: |
    | **大消费** | **西安饮食** | +9.99% |

Tables are responsive: width 100%, no fixed minimum width, cells wrap, and a
media query shrinks type/padding on narrow screens. Inline styles remain the
fallback for mail clients that strip <style>.
Usage: md_to_email_html.py <input.md> <output.html>
"""
import html
import re
import sys

BODY_STYLE = (
    "font-family:-apple-system,BlinkMacSystemFont,'Segoe UI','PingFang SC',"
    "'Microsoft YaHei',Arial,sans-serif;font-size:15px;line-height:1.65;"
    "color:#1f2328;width:100%;max-width:860px;margin:0 auto;padding:8px 4px;"
    "box-sizing:border-box;"
)
P_STYLE = "margin:8px 0;overflow-wrap:anywhere;"
UL_STYLE = "margin:6px 0 12px;padding-left:22px;"
LI_STYLE = "margin:4px 0;overflow-wrap:anywhere;"
TABLE_WRAP_STYLE = "width:100%;max-width:100%;margin:10px 0 16px;box-sizing:border-box;"
TABLE_STYLE = (
    "border-collapse:collapse;width:100%;max-width:100%;table-layout:fixed;"
    "font-size:14px;line-height:1.5;"
)
TH_STYLE = (
    "border:1px solid #d0d7de;background:#f3f5f7;padding:7px 8px;"
    "text-align:center;vertical-align:middle;white-space:normal;"
    "overflow-wrap:anywhere;word-break:break-word;"
)
TD_STYLE = (
    "border:1px solid #d0d7de;padding:7px 8px;"
    "text-align:left;vertical-align:top;white-space:normal;"
    "overflow-wrap:anywhere;word-break:break-word;"
)
RESPONSIVE_STYLE = """<style>
@media only screen and (max-width:600px){
  .stock-email{font-size:14px !important;padding:6px 2px !important;}
  .stock-email table{font-size:11px !important;line-height:1.45 !important;}
  .stock-email th,.stock-email td{padding:5px 4px !important;}
  .stock-email h2{font-size:18px !important;}
  .stock-email h3{font-size:16px !important;}
}
</style>"""


def inline(text: str) -> str:
    esc = html.escape(text)
    esc = re.sub(
        r"\[([^\]]+)\]\((https?://[^)\s]+)\)",
        r'<a href="\2" style="color:#0969da;text-decoration:none;">\1</a>',
        esc,
    )
    esc = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", esc)
    # Bare URLs remain clickable in most mail clients; linkify conservatively.
    esc = re.sub(
        r"(?<!href=\")(?<!>)(https?://[^\s<]+)",
        r'<a href="\1" style="color:#0969da;text-decoration:none;">\1</a>',
        esc,
    )
    return esc


def split_row(line: str):
    line = line.strip()
    if line.startswith("|"):
        line = line[1:]
    if line.endswith("|"):
        line = line[:-1]
    return [cell.strip().replace("\\|", "|") for cell in line.split("|")]


def is_separator(line: str) -> bool:
    cells = split_row(line)
    return bool(cells) and all(re.fullmatch(r":?-{3,}:?", c) for c in cells)


def column_widths(header):
    """Percent widths so the first descriptive column cannot starve the rest."""
    h = [c.replace("*", "").strip() for c in header]
    joined = "|".join(h)
    if len(h) == 7 and "个股" in joined and "竞价价" in joined:
        return [18, 13, 10, 10, 15, 11, 23]  # 板块/梯队 个股 竞价价 涨幅 状态 评价 说明
    if len(h) == 6 and "个股" in joined and "评价" in joined:
        return [20, 13, 11, 16, 11, 29]
    if len(h) == 6 and ("概念" in joined or "龙头/涨幅" in joined):
        return [14, 16, 24, 16, 12, 18]
    if len(h) == 7 and "排名" in joined:
        return [6, 14, 12, 18, 16, 14, 20]  # 排名 板块 家数 龙头 涨幅 梯队 依据
    if len(h) == 7 and "概念" in joined:
        return [13, 13, 22, 10, 15, 10, 17]  # 概念 状态 龙头 5日 助攻 梯队 口径
    if len(h) == 5 and "三条" in joined:
        return [18, 12, 26, 22, 22]  # 板块 梯队 龙头 三条进度 状态
    if len(h) == 5 and "个股" in joined and "评价" in joined:
        return [20, 14, 12, 12, 42]  # 板块 个股 上午涨幅 评价 说明
    if len(h) == 4 and "助攻" in joined:
        return [18, 34, 20, 28]  # 板块 低位首板助攻 一字助攻 仓位助攻数
    if len(h) == 4 and "来源" in joined:
        return [14, 30, 34, 22]  # 类型 事项 关键数据/影响 来源
    if len(h) == 5 and "仓位助攻数" in joined:
        return [18, 30, 14, 14, 24]
    if len(h) == 5 and "排名" in joined:
        return [8, 16, 20, 28, 28]
    if len(h) == 4 and "档位" in joined:
        return [16, 30, 14, 40]
    if len(h) == 4:
        return [16, 24, 14, 46]
    if len(h) == 3 and "条目" in joined:
        return [16, 12, 72]
    if len(h) == 3 and "形态" in joined:
        return [18, 38, 44]
    if len(h) == 3 and "指标" in joined:
        return [22, 28, 50]
    if len(h) == 3:
        return [20, 25, 55]
    if len(h) == 2:
        return [30, 70]
    if len(h) == 1:
        return [100]
    base = 100 // len(h)
    widths = [base] * len(h)
    widths[-1] += 100 - sum(widths)
    return widths


def render_table(rows):
    header, body = rows[0], rows[1:]
    width = len(header)
    out = [f'<div style="{TABLE_WRAP_STYLE}">', f'<table style="{TABLE_STYLE}">']
    out.append("<colgroup>" + "".join(
        f'<col style="width:{w}%;">' for w in column_widths(header)
    ) + "</colgroup>")
    out.append("<thead><tr>")
    for cell in header:
        out.append(f'<th style="{TH_STYLE}">{inline(cell)}</th>')
    out.append("</tr></thead><tbody>")
    normalized = [(row + [""] * width)[:width] for row in body]
    for idx, cells in enumerate(normalized):
        out.append("<tr>")
        for col, cell in enumerate(cells):
            # Merge consecutive identical first-column cells (e.g. 板块/梯队).
            if col == 0 and width > 1:
                if idx > 0 and normalized[idx - 1][0] == cell:
                    continue
                span = 1
                while idx + span < len(normalized) and normalized[idx + span][0] == cell:
                    span += 1
                rowspan = f' rowspan="{span}"' if span > 1 else ""
                out.append(f'<td{rowspan} style="{TD_STYLE}">{inline(cell)}</td>')
            else:
                out.append(f'<td style="{TD_STYLE}">{inline(cell)}</td>')
        out.append("</tr>")
    out.append("</tbody></table></div>")
    return out


def convert(lines):
    out = [RESPONSIVE_STYLE, f'<div class="stock-email" style="{BODY_STYLE}">']
    in_ul = False
    i = 0
    while i < len(lines):
        line = lines[i].rstrip("\n")
        stripped = line.strip()
        if not stripped:
            i += 1
            continue

        # Markdown table: header row followed by separator row.
        if stripped.startswith("|") and i + 1 < len(lines) and is_separator(lines[i + 1]):
            if in_ul:
                out.append("</ul>")
                in_ul = False
            rows = [split_row(stripped)]
            i += 2
            while i < len(lines) and lines[i].strip().startswith("|"):
                rows.append(split_row(lines[i]))
                i += 1
            out.extend(render_table(rows))
            continue

        # Chapter titles like 一、情绪与空间板: keep numbering, bold whole line
        # (user 2026-12-18: every chapter numbered, title bold).
        chapter = re.match(r"^[一二三四五六七八九十]+、\S.*$", stripped)
        if chapter and not stripped.startswith("- "):
            if in_ul:
                out.append("</ul>")
                in_ul = False
            title = stripped.strip("*")
            out.append(
                f'<p style="margin:16px 0 6px;font-size:16px;">'
                f"<b>{inline(title)}</b></p>")
            i += 1
            continue

        heading = re.match(r"^(#{1,3})\s+(.+)$", stripped)
        if heading:
            if in_ul:
                out.append("</ul>")
                in_ul = False
            level = len(heading.group(1)) + 1  # # -> h2, ## -> h3, ### -> h4
            size = {2: 20, 3: 17, 4: 15}[level]
            out.append(
                f'<h{level} style="font-size:{size}px;line-height:1.35;'
                f'margin:18px 0 8px;">{inline(heading.group(2))}</h{level}>'
            )
            i += 1
            continue

        bullet = re.match(r"^\s*-\s+(.+)$", line)
        if bullet:
            if not in_ul:
                out.append(f'<ul style="{UL_STYLE}">')
                in_ul = True
            out.append(f'<li style="{LI_STYLE}">{inline(bullet.group(1))}</li>')
            i += 1
            continue

        if in_ul:
            out.append("</ul>")
            in_ul = False
        out.append(f'<p style="{P_STYLE}">{inline(stripped)}</p>')
        i += 1

    if in_ul:
        out.append("</ul>")
    out.append("</div>")
    return "\n".join(out) + "\n"


def main():
    if len(sys.argv) != 3:
        raise SystemExit("Usage: md_to_email_html.py <input.md> <output.html>")
    src, dst = sys.argv[1], sys.argv[2]
    with open(src, encoding="utf-8") as f:
        lines = f.readlines()
    with open(dst, "w", encoding="utf-8") as f:
        f.write(convert(lines))


if __name__ == "__main__":
    main()
