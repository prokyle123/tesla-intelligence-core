#!/usr/bin/env python3
"""Render the GHOST technical panels from the pinned source inventory."""

import argparse
from html import escape
import json
from pathlib import Path


INK = "#e6f5fa"
MUTED = "#aac6d3"
TEAL = "#65ecd0"
CYAN = "#7ad6fb"
AMBER = "#ecca8c"
WIDTH = 760


def text(x, y, value, size=16, color=INK, weight=500, anchor="start"):
    return (f'<text x="{x}" y="{y}" fill="{color}" font-size="{size}" font-weight="{weight}" '
            f'text-anchor="{anchor}">{escape(str(value))}</text>')


def rect(x, y, w, h, fill="#102836", stroke="#29495b", radius=12):
    return (f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{radius}" '
            f'fill="{fill}" stroke="{stroke}"/>')


def path(d, color="#36647b", width=2, dashed=False):
    dash = ' stroke-dasharray="5 6"' if dashed else ""
    return f'<path d="{d}" fill="none" stroke="{color}" stroke-width="{width}"{dash}/>'


def frame(title, desc, height, content):
    return f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {WIDTH} {height}" role="img" aria-labelledby="title desc">
  <title id="title">{escape(title)}</title>
  <desc id="desc">{escape(desc)}</desc>
  <defs>
    <linearGradient id="surface" x2="1" y2="1"><stop stop-color="#0b1724"/><stop offset="1" stop-color="#0a2330"/></linearGradient>
    <pattern id="grid" width="28" height="28" patternUnits="userSpaceOnUse"><path d="M28 0H0V28" fill="none" stroke="#43617b" opacity=".16"/></pattern>
  </defs>
  {rect(.5, .5, WIDTH - 1, height - 1, "url(#surface)", "#35546a", 18)}
  <rect x="1" y="1" width="{WIDTH - 2}" height="{height - 2}" rx="18" fill="url(#grid)"/>
  <g font-family="system-ui,Segoe UI,sans-serif">
    {content}
  </g>
</svg>
'''


def heading(x, y, identifier, title, color=CYAN):
    return text(x, y, identifier, 13, color, 750) + text(x, y + 30, title, 25, INK, 720)


def chips(x, y, entries, color=TEAL):
    shapes = []
    for i, (number, label) in enumerate(entries):
        rx = x + i * 108
        shapes.extend((rect(rx, y, 102, 61, "#102c3a", "#2c5263", 9),
                       text(rx + 9, y + 27, number, 21, color, 750),
                       text(rx + 9, y + 47, label, 12, MUTED, 600)))
    return "".join(shapes)


def list_text(x, y, items, color=MUTED, gap=26):
    return "".join(text(x, y + i * gap, item, 16, color, 540) for i, item in enumerate(items))


def render(snapshot):
    inv = snapshot["inventory"]
    left = heading(34, 43, "A / SOURCE INVENTORY", "Software implementation")
    left += chips(34, 99, ((f'{snapshot["source_lines"]:,}', "source lines"),
                           (snapshot["source_files"], "unique files"),
                           (inv["static_http_route_declarations"], "HTTP routes")))
    left += list_text(34, 195, (f'{inv["python_modules"]} Python modules / {snapshot["languages"]["Kotlin"]["files"]} Kotlin files',
                               f'{inv["service_templates"]} service / {inv["timer_templates"]} timer templates'))
    right = heading(394, 43, "B / PREDICTION SYSTEMS", "Neural and machine learning", TEAL)
    right += path("M405 132H717", "#467b86", 2)
    for x, title, desc in ((400, "GRU", "Time windows"), (510, "MLP", "Thermal residual"), (620, "Trees", "Tabular signals")):
        right += rect(x, 104, 103, 55, "#133541", "#3e6e77", 8)
        right += text(x + 10, 128, title, 18, TEAL, 730)
        right += text(x + 10, 148, desc, 12, MUTED)
    right += list_text(394, 195, ("PyTorch / scikit-learn / NumPy", "Ridge residuals and weighted ensembles"))
    return frame("GHOST engineering scale — implementation and learning",
                 "Source counts measured on Preview 8, and model families including recurrent networks, "
                 "feed-forward networks, tree regressors, regularized residuals and ensembles.",
                 245, left + right + path("M376 28V222", "#324d5e", 1))


def research():
    left = heading(34, 43, "C / THERMAL SCIENCE", "Numerical research", TEAL)
    left += path("M40 158L98 139L159 131L218 109L312 103", TEAL, 2)
    left += path("M40 174H317M40 174V100", "#485e73", 1)
    left += path("M40 158L98 166L159 171L218 173L312 174", CYAN, 2, True)
    left += text(315, 107, "heat", 12, TEAL, 640, "end")
    left += text(315, 167, "passive", 12, CYAN, 640, "end")
    left += text(40, 95, "Qualitative response", 12, MUTED)
    left += list_text(34, 213, ("Thermal networks and parameter inversion",
                               "Particle filtering and uncertainty calibration"))
    right = heading(394, 43, "D / WORKER TOPOLOGY", "Pi-led distributed compute")
    right += path("M444 127H665M444 127V151M555 127V151M665 127V151", "#538fac")
    right += rect(505, 92, 101, 35, "#163745", "#47728a", 7)
    right += text(555, 115, "Pi verifier", 14, CYAN, 700, "middle")
    for x, name in ((394, "CPU"), (505, "CUDA"), (615, "Mobile EDGE")):
        right += rect(x, 151, 101, 35)
        right += text(x + 50, 174, name, 14, INK, 700, "middle")
    right += list_text(394, 213, ("Lease → compute → numerical receipt", "TITAN X, RTX, Adreno and Hexagon HTP"))
    return frame("GHOST engineering scale — scientific methods and compute",
                 "Qualitative heating and passive retention traces, thermal numerical methods and "
                 "the Raspberry Pi verifier above optional CPU, CUDA and mobile workers.",
                 270, left + right + path("M376 28V241", "#324d5e", 1))


def validation(snapshot):
    inv = snapshot["inventory"]
    watch = snapshot["mobile_manifest"]["wear-app"]
    total_tests = inv["python_test_declarations"] + inv["jvm_test_annotations"]
    left = heading(34, 43, "E / NATIVE CLIENTS", "Android and Wear OS")
    left += path("M160 131H232", CYAN)
    left += rect(34, 103, 123, 56) + rect(232, 103, 115, 56)
    left += text(95, 137, "Android", 18, CYAN, 720, "middle")
    left += text(290, 137, "Wear OS", 18, CYAN, 720, "middle")
    left += list_text(34, 197, (f'{watch["tile_providers"]} tile provider / {watch["complication_providers"]} complications',
                               "Data Layer snapshots / background EDGE"))
    right = heading(394, 43, "F / EVIDENCE GATES", "Testing and validation", TEAL)
    right += chips(394, 99, ((total_tests, "test declarations"), ("16,362", "readiness cases"),
                            ("5", "critical limits")), TEAL)
    right += list_text(394, 197, ("Historical replay → prospective review", "Scoped qualification and rollback"))
    return frame("GHOST engineering scale — clients and validation",
                 "Native Android and Wear OS with one tile provider and three complication providers. "
                 "234 static test declarations, 16,362 grid scenarios and five readiness limit cases.",
                 250, left + right + path("M376 28V229", "#324d5e", 1))


def language_chart(snapshot):
    palette = {"source": TEAL, "web": CYAN, "script": AMBER}
    kinds = {"HTML": "web", "CSS": "web", "Bourne Shell": "script", "PowerShell": "script", "DOS Batch": "script"}
    ranked = sorted(snapshot["languages"].items(), key=lambda item: (-item[1]["code"], item[0]))
    maximum = ranked[0][1]["code"]
    content = text(28, 39, "Authored source by language", 27, INK, 720)
    content += text(28, 64, f'Linear scale · tracked code lines · cloc {snapshot["cloc_version"]}', 15, MUTED)
    for i, (name, info) in enumerate(ranked):
        y = 100 + 27 * i
        val = info["code"]
        content += text(28, y, name, 16, INK, 590)
        content += rect(168, y - 11, 455, 12, "#193646", "#193646", 3)
        content += rect(168, y - 11, 455 * val / maximum, 12,
                        palette[kinds.get(name, "source")], "none", 1)
        content += text(725, y, f"{val:,}", 16, INK, 660, "end")
    for x, color, caption in ((28, TEAL, "Programming"), (228, CYAN, "Markup and styling"), (451, AMBER, "Shell and automation")):
        content += rect(x, 403, 9, 9, color, "none", 1) + text(x + 16, 413, caption, 14, MUTED)
    return frame("Complete source language distribution",
                 "All eleven counted languages have separate bars and exact counts. "
                 "Very small values are represented on the same linear scale.", 435, content)


def forecast_pipeline():
    content = text(29, 40, "From vehicle signals to qualified models", 27, INK, 720)
    content += text(29, 67, "Operational forecasting and experimental research share measured evidence.", 15, MUTED)
    lanes = (
        (96, TEAL, "01  TELEMETRY AND MODEL INPUTS",
         ("Tessie / TeslaMate MQTT", "Timestamp and freshness", "Thermal, electrical and activity")),
        (187, CYAN, "02  PI FORECASTS AND AUDIT",
         ("Physics and learned baselines", "GRU, trees and residual models", "Freeze issue / join actual")),
        (278, AMBER, "03  RESEARCH AND VERIFICATION",
         ("GENESIS candidate studies", "CPU / CUDA / mobile workers", "Pi receipt and holdout checks")),
        (369, TEAL, "04  PROSPECTIVE QUALIFICATION",
         ("Paired incumbent comparison", "Promotion gates by scope", "Rollback on degraded evidence")),
    )
    for y, color, label, steps in lanes:
        content += rect(29, y, 702, 71, "#102937", "#355264", 9)
        content += text(43, y + 23, label, 13, color, 770)
        for index, step in enumerate(steps):
            x = 43 + index * 225
            content += text(x, y + 51, step, 15, INK, 610)
            if index < 2:
                content += path(f"M{x + 201} {y + 46}h12m-4 -4l4 4l-4 4", color, 1.4)
    content += path("M707 442v25h-13V259", TEAL, 1.5, True)
    content += text(31, 480, "Only qualified candidates can affect the served forecast.", 15, MUTED)
    return frame("GHOST telemetry and model evidence pipeline",
                 "Telemetry and model inputs feed the Pi forecasts and audit. GENESIS and optional workers "
                 "investigate candidates. The Pi verifies outcomes before scoped promotion or rollback.",
                 500, content)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("inventory", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--panels", action="store_true", help="Also render the coordinated companion panels")
    args = parser.parse_args()
    snapshot = json.loads(args.inventory.read_text(encoding="utf-8"))
    args.output.write_text(render(snapshot), encoding="utf-8", newline="\n")
    if args.panels:
        outputs = {
            "ghost-engineering-research.svg": research(),
            "ghost-engineering-validation.svg": validation(snapshot),
            "ghost-language-inventory.svg": language_chart(snapshot),
            "ghost-forecast-pipeline.svg": forecast_pipeline(),
        }
        for name, svg in outputs.items():
            args.output.with_name(name).write_text(svg, encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
