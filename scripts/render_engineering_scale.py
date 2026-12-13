#!/usr/bin/env python3
"""Render the GitHub-compatible engineering scale panel from project_stats.py."""

import argparse
from html import escape
import json
from pathlib import Path


def render(snapshot):
    data = snapshot["inventory"]
    languages = sorted(snapshot["languages"].items(), key=lambda item: (-item[1]["code"], item[0]))
    major = languages[:5]
    other = sum(item["code"] for _, item in languages[5:])
    categories = [(name, item["code"]) for name, item in major] + [("Other", other)]
    maximum = categories[0][1]
    bars = []
    for i, (name, count) in enumerate(categories):
        y = 238 + 28 * i
        bars.append(f'<text x="32" y="{y}">{escape(name)}</text>'
                    f'<rect x="168" y="{y - 12}" width="478" height="12" rx="6" fill="#203849"/>'
                    f'<rect x="168" y="{y - 12}" width="{478 * count / maximum:.1f}" height="12" rx="6" fill="#5be3cb"/>'
                    f'<text x="720" y="{y}" text-anchor="end">{count:,}</text>')
    tests = data["python_test_declarations"] + data["jvm_test_annotations"]
    cards = (
        (32, f'{snapshot["source_lines"]:,}', "AUTHORED CODE LINES"),
        (278, f'{snapshot["source_files"]:,}', "UNIQUE SOURCE FILES"),
        (524, f'{tests:,}', "TEST DECLARATIONS"),
    )
    metrics = "".join(
        f'<rect x="{x}" y="91" width="215" height="92" rx="12" fill="#112737" stroke="#2a4b5b"/>'
        f'<text x="{x + 14}" y="137" fill="#f1fbfb" font-size="30" font-weight="700">{count}</text>'
        f'<text x="{x + 14}" y="163" fill="#9ce3dc" font-size="12" letter-spacing="0.9">{label}</text>'
        for x, count, label in cards
    )
    return f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 772 429" role="img" aria-labelledby="title desc">
  <title id="title">GHOST Engineering Scale</title>
  <desc id="desc">Authored source at the published Preview 8 commit, with a source-line distribution by language. The text inventory below the graphic gives exact values.</desc>
  <rect width="772" height="429" rx="18" fill="#091620"/>
  <rect x="0.5" y="0.5" width="771" height="428" rx="18" fill="none" stroke="#2a4b5b"/>
  <g font-family="system-ui,Segoe UI,sans-serif">
    <text x="32" y="42" fill="#65e9d1" font-size="24" font-weight="700">GHOST Engineering Scale</text>
    <text x="32" y="67" fill="#b5ccd5" font-size="14">Published Preview 8 source · {snapshot["source_commit"][:7]} · cloc {snapshot["cloc_version"]}</text>
    {metrics}
    <g fill="#d8e9ed" font-size="16">{''.join(bars)}</g>
    <text x="32" y="407" fill="#a8c1cc" font-size="13">Source lines, excluding blanks, comments and identical files</text>
  </g>
</svg>
'''


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("inventory", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    snapshot = json.loads(args.inventory.read_text(encoding="utf-8"))
    args.output.write_text(render(snapshot), encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
