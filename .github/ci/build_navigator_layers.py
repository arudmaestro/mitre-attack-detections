#!/usr/bin/env python3
"""Build ATT&CK Navigator coverage layers and coverage/README.md from the repository content.

Usage:
  build_navigator_layers.py <enterprise-attack.json> <repo_root> [--check] [--repo OWNER/NAME] [--branch BRANCH]

Without --check the files in coverage/ are written. With --check nothing is written; the script exits
with 1 if any committed file differs from what would be generated (CI uses this so the map never goes stale).

Coverage status of a technique comes from its folder:
  - detection rules: the folder has Sigma rules (sigma/*.yml)
  - guidance only:   the README says "## Status: guidance only"
Per-platform layers count a rule only for the platform in its Sigma logsource (product).
"""
import argparse
import glob
import json
import os
import re
import sys
from urllib.parse import quote

import yaml

NAVIGATOR_URL = "https://mitre-attack.github.io/attack-navigator/"
NAVIGATOR_VERSION = "5.3.2"
LAYER_FORMAT = "4.5"

COLOR_RULES = "#66bb6a"
COLOR_OTHER = "#90caf9"
COLOR_GUIDANCE = "#ffe082"

# Sigma logsource product -> label shown in the layers
PRODUCT_LABEL = {"windows": "Windows", "linux": "Linux", "macos": "macOS", "aws": "AWS",
                 "azure": "Azure", "gcp": "Google Cloud", "m365": "Microsoft 365", "okta": "Okta"}

# file suffix, layer title, ATT&CK platforms shown, Sigma products that count as "this platform"
LAYERS = [
    ("all", "All platforms", None, None),
    ("windows", "Windows", ["Windows"], {"windows"}),
    ("linux", "Linux", ["Linux"], {"linux"}),
    ("macos", "macOS", ["macOS"], {"macos"}),
    ("cloud", "Cloud (IaaS, SaaS, Office Suite, Identity Provider)",
     ["IaaS", "SaaS", "Office Suite", "Identity Provider"], {"aws", "azure", "gcp", "m365", "okta"}),
]


def load_attack(path):
    objs = json.load(open(path, encoding="utf-8"))["objects"]
    tactics = {o["id"]: o for o in objs if o["type"] == "x-mitre-tactic"}
    matrix = next(o for o in objs if o["type"] == "x-mitre-matrix" and not o.get("revoked"))
    tactic_order = [(tactics[r]["x_mitre_shortname"], tactics[r]["name"]) for r in matrix["tactic_refs"]]
    version = next(o for o in objs if o["type"] == "x-mitre-collection")["x_mitre_version"]
    tech = {}
    for o in objs:
        if o["type"] != "attack-pattern" or o.get("revoked") or o.get("x_mitre_deprecated"):
            continue
        tid = next((r["external_id"] for r in o.get("external_references", [])
                    if r.get("source_name") == "mitre-attack"), None)
        if tid:
            tech[tid] = {"name": o["name"], "platforms": set(o.get("x_mitre_platforms", [])),
                         "tactics": {p["phase_name"] for p in o.get("kill_chain_phases", [])}}
    return tech, tactic_order, version


def folder_of(root, tid):
    parent = tid.split(".")[0]
    return os.path.join(root, "detections", parent) if "." not in tid else os.path.join(root, "detections", parent, tid)


def guidance_reason(readme_text):
    m = re.search(r"^## Status: guidance only\s*$(.*?)(?=^## |\Z)", readme_text, re.M | re.S)
    if not m:
        return ""
    text = " ".join(line.strip() for line in m.group(1).splitlines() if line.strip())
    text = text.replace("**", "").replace("`", "")
    return text if len(text) <= 300 else text[:297].rstrip() + "..."


def load_repo(root, tech):
    content = {}
    for tid in tech:
        folder = folder_of(root, tid)
        readme = os.path.join(folder, "README.md")
        text = open(readme, encoding="utf-8").read() if os.path.exists(readme) else ""
        rules = []
        for path in sorted(glob.glob(os.path.join(folder, "sigma", "*.yml"))):
            docs = [d for d in yaml.safe_load_all(open(path, encoding="utf-8")) if d]
            rule = next(d for d in docs if "detection" in d)
            product = (rule.get("logsource") or {}).get("product", "")
            rules.append({"file": os.path.basename(path), "title": rule.get("title", ""),
                          "level": rule.get("level", ""), "status": rule.get("status", ""),
                          "product": product})
        status = "rules" if rules else ("guidance" if "## Status: guidance only" in text else "missing")
        content[tid] = {"rules": rules, "status": status, "reason": guidance_reason(text),
                        "folder": os.path.relpath(folder, root).replace(os.sep, "/"),
                        "pdf": os.path.exists(os.path.join(folder, f"{tid}_detection_guide.pdf"))}
    return content


def plural(n, word):
    return f"{n} {word}" + ("" if n == 1 else "s")


def labels(products):
    return ", ".join(sorted({PRODUCT_LABEL.get(p, p) for p in products}))


def classify(c, scope):
    """Return (status, rules in scope, rules outside scope) for one technique and layer."""
    if c["status"] != "rules":
        return "guidance", [], []
    if scope is None:
        return "rules", c["rules"], []
    inside = [r for r in c["rules"] if r["product"] in scope]
    outside = [r for r in c["rules"] if r["product"] not in scope]
    return ("rules" if inside else "other"), inside, outside


def technique_entry(tid, c, scope, scope_label, base):
    status, inside, outside = classify(c, scope)
    entry = {"techniqueID": tid}
    if status == "rules":
        entry["score"] = len(inside)
        entry["color"] = COLOR_RULES
        if scope is None:
            entry["comment"] = f"{plural(len(inside), 'detection rule')} ({labels(r['product'] for r in inside)})"
        else:
            entry["comment"] = f"{plural(len(inside), 'detection rule')} for {scope_label}"
            if outside:
                entry["comment"] += f"; {len(outside)} more for {labels(r['product'] for r in outside)}"
        coverage = "Detection rules"
    elif status == "other":
        entry["score"] = 0
        entry["color"] = COLOR_OTHER
        entry["comment"] = (f"No rule for {scope_label}; {plural(len(outside), 'detection rule')} "
                            f"for {labels(r['product'] for r in outside)}")
        coverage = "Rules for other platforms only"
    else:
        entry["score"] = 0
        entry["color"] = COLOR_GUIDANCE
        entry["comment"] = "Guidance only" + (f": {c['reason']}" if c["reason"] else "")
        coverage = "Guidance only"

    meta = [{"name": "Coverage", "value": coverage}]
    if c["rules"]:
        meta.append({"divider": True})
        for r in c["rules"]:
            meta.append({"name": r["title"],
                         "value": f"{PRODUCT_LABEL.get(r['product'], r['product'])} | {r['level']} | {r['status']}"})
    elif c["reason"]:
        meta.append({"name": "Why no rule", "value": c["reason"]})
    entry["metadata"] = meta

    links = [{"label": "README", "url": f"{base}/blob/main/{c['folder']}/README.md"}]
    if c["pdf"]:
        links.append({"label": "Detection guide (PDF)", "url": f"{base}/blob/main/{c['folder']}/{tid}_detection_guide.pdf"})
    if c["rules"]:
        links.append({"label": "Sigma rules", "url": f"{base}/tree/main/{c['folder']}/sigma"})
    entry["links"] = links
    return entry, status


def in_scope(t, platforms):
    return platforms is None or bool(t["platforms"] & set(platforms))


def build(tech, content, tactic_order, version, repo, branch):
    base = f"https://github.com/{repo}"
    major = version.split(".")[0]
    outputs, summary = {}, []
    for suffix, title, platforms, scope in LAYERS:
        scope_label = title.split(" (")[0]
        entries, counts = [], {"rules": 0, "other": 0, "guidance": 0}
        for tid in sorted(tech, key=lambda x: [int(p) for p in x[1:].split(".")]):
            if not in_scope(tech[tid], platforms):
                continue
            entry, status = technique_entry(tid, content[tid], scope, scope_label, base)
            entries.append(entry)
            counts[status] += 1
        total = sum(counts.values())
        desc = (f"Detection coverage of {repo} for ATT&CK Enterprise v{version} ({title}). "
                f"{total} techniques and sub-techniques: {counts['rules']} with detection rules")
        if platforms is not None:
            desc += f" for this platform, {counts['other']} with rules for other platforms only"
        desc += f", {counts['guidance']} guidance only. Generated from the repository content; do not edit by hand."
        legend = [{"label": "Detection rules" + ("" if platforms is None else " for this platform"), "color": COLOR_RULES}]
        if platforms is not None:
            legend.append({"label": "Rules for other platforms only", "color": COLOR_OTHER})
        legend.append({"label": "Guidance only (no reliable log-based rule)", "color": COLOR_GUIDANCE})
        layer = {
            "name": f"Detection coverage - {scope_label}",
            "versions": {"attack": major, "navigator": NAVIGATOR_VERSION, "layer": LAYER_FORMAT},
            "domain": "enterprise-attack",
            "description": desc,
            "sorting": 3,
            "layout": {"layout": "side", "showID": True, "showName": True, "showAggregateScores": False,
                       "countUnscored": False, "expandedSubtechniques": "none"},
            "hideDisabled": False,
            "techniques": entries,
            "gradient": {"colors": ["#ffffff", COLOR_RULES], "minValue": 0, "maxValue": 4},
            "legendItems": legend,
            "showTacticRowBackground": False,
            "selectTechniquesAcrossTactics": True,
            "selectSubtechniquesWithParent": False,
            "selectVisibleTechniques": False,
            "metadata": [{"name": "Generated by", "value": ".github/ci/build_navigator_layers.py"},
                         {"name": "ATT&CK version", "value": version}],
            "links": [{"label": "Repository", "url": base}],
        }
        if platforms is not None:
            layer["filters"] = {"platforms": platforms}
        name = f"attack-coverage-{suffix}.json"
        outputs[f"coverage/{name}"] = json.dumps(layer, indent=2, ensure_ascii=False) + "\n"
        raw = f"https://raw.githubusercontent.com/{repo}/{branch}/coverage/{name}"
        summary.append((title, name, total, counts, platforms is not None, NAVIGATOR_URL + "#layerURL=" + quote(raw, safe="")))

    outputs["coverage/README.md"] = render_readme(tech, content, tactic_order, version, summary)
    return outputs


def render_readme(tech, content, tactic_order, version, summary):
    lines = [
        "# Detection coverage",
        "",
        "<!-- Generated by .github/ci/build_navigator_layers.py - do not edit by hand. -->",
        "",
        f"Coverage of this repository against ATT&CK Enterprise v{version}, as [ATT&CK Navigator]({NAVIGATOR_URL}) layers.",
        "The **Open** links load a layer in MITRE's public Navigator; nothing needs to be installed.",
        "",
        "| Layer | Techniques and sub-techniques | Detection rules | Rules for other platforms only | Guidance only | Open | File |",
        "|-------|------:|------:|------:|------:|------|------|",
    ]
    for title, name, total, counts, per_platform, url in summary:
        other = str(counts["other"]) if per_platform else "-"
        lines.append(f"| {title} | {total} | {counts['rules']} | {other} | {counts['guidance']} | [Open in Navigator]({url}) | [{name}]({name}) |")
    lines += [
        "",
        "## Colours",
        "",
        "| Colour | Meaning |",
        "|--------|---------|",
        f"| ![rules](https://img.shields.io/badge/-%20%20%20%20-{COLOR_RULES[1:]}) | Detection rules (Sigma, Splunk ES and Sentinel); in a platform layer, at least one rule for that platform. The score is the number of rules. |",
        f"| ![other](https://img.shields.io/badge/-%20%20%20%20-{COLOR_OTHER[1:]}) | Platform layers only: the technique has rules, but none for this platform. |",
        f"| ![guidance](https://img.shields.io/badge/-%20%20%20%20-{COLOR_GUIDANCE[1:]}) | Guidance only: no reliable log-based rule; the README and detection guide explain why and how to hunt instead. |",
        "",
        "Hover over a technique to see its rules (platform, severity, status); right-click it to open its README, detection guide (PDF) or Sigma rules.",
        "Sub-techniques are collapsed by default; use the Navigator's expand controls to see them.",
        "",
        "All rules are currently `experimental`: CI checks syntax and consistency, not results against real data.",
        "",
        "## Coverage by tactic (all platforms)",
        "",
        "A technique that belongs to several tactics is counted under each of them.",
        "",
        "| Tactic | Techniques and sub-techniques | Detection rules | Guidance only |",
        "|--------|------:|------:|------:|",
    ]
    for short, name in tactic_order:
        ids = [t for t in tech if short in tech[t]["tactics"]]
        rules = sum(1 for t in ids if content[t]["status"] == "rules")
        lines.append(f"| {name} | {len(ids)} | {rules} | {len(ids) - rules} |")
    lines += [
        "",
        "## Updating",
        "",
        "The layers and this page are generated from the repository content and checked by CI. After adding or changing rules, run:",
        "",
        "```bash",
        "python .github/ci/build_navigator_layers.py <enterprise-attack-20.1.json> .",
        "```",
        "",
    ]
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("attack_json")
    ap.add_argument("root")
    ap.add_argument("--check", action="store_true", help="fail if the committed files are out of date")
    ap.add_argument("--repo", default="arudmaestro/mitre-attack-detections")
    ap.add_argument("--branch", default="main")
    a = ap.parse_args()

    tech, tactic_order, version = load_attack(a.attack_json)
    content = load_repo(a.root, tech)
    missing = sorted(t for t, c in content.items() if c["status"] == "missing")
    if missing:
        print(f"Techniques with neither rules nor a guidance-only README: {', '.join(missing)}")
        return 1

    outputs = build(tech, content, tactic_order, version, a.repo, a.branch)
    stale = []
    for rel, text in outputs.items():
        path = os.path.join(a.root, rel)
        current = open(path, encoding="utf-8").read() if os.path.exists(path) else None
        if current != text:
            stale.append(rel)
            if not a.check:
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "w", encoding="utf-8", newline="\n") as f:
                    f.write(text)
    if a.check:
        if stale:
            print("Coverage files are out of date: " + ", ".join(stale))
            print("Run: python .github/ci/build_navigator_layers.py <enterprise-attack.json> . and commit the result.")
            return 1
        print(f"Coverage files are up to date ({len(outputs)} files).")
        return 0
    print(f"Wrote {len(stale)} of {len(outputs)} coverage files" + (": " + ", ".join(stale) if stale else " (no changes)."))
    return 0


if __name__ == "__main__":
    sys.exit(main())
