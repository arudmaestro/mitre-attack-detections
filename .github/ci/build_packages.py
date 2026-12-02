#!/usr/bin/env python3
"""Build the ready-to-import packages in packages/ from the repository's query files.

Usage:
  build_packages.py <repo_root> [--check] [--tarball DIR] [--repo OWNER/NAME] [--branch BRANCH]

Outputs (generated, never edit by hand):
  packages/splunk/mitre_attack_detections/   Splunk app: ES correlation searches, macros, metadata
  packages/sentinel/*.json                   ARM templates with Microsoft Sentinel scheduled analytics rules

Without --check the files are written. With --check nothing is written; the script exits with 1 if any
committed file differs from what would be generated, or if a query file cannot be packaged.
--tarball DIR also writes DIR/mitre_attack_detections-<version>.tgz (the installable Splunk app).

The app version comes from packages/VERSION. Every rule is disabled when installed or deployed.
"""
import argparse
import gzip
import io
import json
import os
import re
import sys
import tarfile
import uuid

import yaml

APP_ID = "mitre_attack_detections"
APP_LABEL = "MITRE ATT&CK Detections"
AUTHOR = "Detection Engineering Team"
STANZA_PREFIX = "MITRE ATT&CK"

# Sentinel: API version with subTechniques support (GA versions up to 2025-09-01 do not have it).
SENTINEL_API = "2025-04-01-preview"
# Fixed namespace so rule IDs stay the same across releases (redeploying updates rules, no duplicates).
RULE_NAMESPACE = uuid.UUID("6f1c2b8e-4a0d-5e7b-9c3f-2d8a1e6b4c70")

# Splunk: literal base searches in the .spl files -> macro the user can redefine in local/macros.conf
SPLUNK_MACROS = [
    ("attack_sysmon",
     'index=sysmon source="XmlWinEventLog:Microsoft-Windows-Sysmon/Operational"',
     'source="XmlWinEventLog:Microsoft-Windows-Sysmon/Operational"',
     "Sysmon operational events (Splunk Add-on for Sysmon). Add your index, e.g. index=sysmon source=..."),
    ("attack_wineventlog_security",
     'index=wineventlog source IN ("XmlWinEventLog:Security", "WinEventLog:Security")',
     'source IN ("XmlWinEventLog:Security", "WinEventLog:Security")',
     "Windows Security event log (Splunk Add-on for Microsoft Windows). Add your index, e.g. index=wineventlog source IN (...)"),
    ("attack_aws_cloudtrail",
     'index=aws sourcetype="aws:cloudtrail"',
     'sourcetype="aws:cloudtrail"',
     "AWS CloudTrail events (Splunk Add-on for AWS). Add your index, e.g. index=aws sourcetype=..."),
    ("attack_summariesonly",
     'summariesonly=false allow_old_summaries=true fillnull_value="null"',
     'summariesonly=false allow_old_summaries=true fillnull_value="null"',
     "tstats options for the CIM searches. Set summariesonly=true once the Endpoint data model is accelerated."),
]

SPLUNK_SEVERITIES = {"informational", "low", "medium", "high", "critical"}

# Sentinel: groups of tables -> one ARM template each (a rule fails to deploy if its table is missing)
SENTINEL_TEMPLATES = [
    ("defender_for_endpoint", "Microsoft Defender for Endpoint (Defender XDR connector)",
     {"DeviceProcessEvents", "DeviceRegistryEvents", "DeviceNetworkEvents"}),
    ("windows_security_events", "Windows Security Events (SecurityEvent table)", {"SecurityEvent"}),
    ("aws_cloudtrail", "Amazon Web Services (AWSCloudTrail table)", {"AWSCloudTrail"}),
]

# AttackTactic enum of Microsoft.SecurityInsights/alertRules (2023-02-01-preview ... 2025-10-01-preview).
SENTINEL_TACTICS = {"Reconnaissance", "ResourceDevelopment", "InitialAccess", "Execution", "Persistence",
                    "PrivilegeEscalation", "DefenseEvasion", "CredentialAccess", "Discovery", "LateralMovement",
                    "Collection", "Exfiltration", "CommandAndControl", "Impact", "PreAttack",
                    "ImpairProcessControl", "InhibitResponseFunction"}
# ATT&CK v19+ split Defense Evasion into Stealth and Defense Impairment; Sentinel only knows DefenseEvasion.
TACTIC_MAP = {"Stealth": "DefenseEvasion", "DefenseImpairment": "DefenseEvasion"}

# entity type -> {query column: Sentinel identifier} (learn.microsoft.com/azure/sentinel/entities-reference)
ENTITY_IDENTIFIERS = {
    "Host": {"DeviceName": "FullName", "Computer": "FullName"},
    "Account": {"AccountName": "Name", "InitiatingProcessAccountName": "Name", "SubjectUserName": "Name",
                "TargetUserName": "Name", "UserIdentityArn": "FullName"},
    "Process": {"ProcessCommandLine": "CommandLine"},
    "IP": {"RemoteIP": "Address", "SourceIpAddress": "Address", "IpAddress": "Address"},
    "RegistryKey": {"RegistryKey": "Key"},
    "RegistryValue": {"RegistryValueName": "Name"},
}
GROUPBY_ENTITY = {"TargetUserName": "Account", "SubjectUserName": "Account", "IpAddress": "IP"}

TID_RE = re.compile(r"^T\d{4}(\.\d{3})?$")


class BuildError(Exception):
    pass


def rel(root, path):
    return os.path.relpath(path, root).replace(os.sep, "/")


def query_files(root, ext):
    out = []
    for dirpath, _dirs, files in os.walk(os.path.join(root, "detections")):
        for f in files:
            if f.endswith(ext):
                out.append(os.path.join(dirpath, f))
    return sorted(out, key=lambda p: rel(root, p))


def load_sigma(root):
    """Sigma rule id -> (title, description) for every rule document in the repository."""
    rules = {}
    for path in query_files(root, ".yml"):
        if os.sep + "sigma" + os.sep not in path:
            continue
        with open(path, encoding="utf-8") as fh:
            for doc in yaml.safe_load_all(fh):
                if isinstance(doc, dict) and doc.get("id"):
                    rules[str(doc["id"])] = (doc.get("title", ""), " ".join(str(doc.get("description", "")).split()))
    return rules


def one_line(text):
    return " ".join(text.split())


# --------------------------------------------------------------------------------------------- Splunk

def parse_spl(path):
    text = open(path, encoding="utf-8").read()
    head = dict(re.findall(r"^```([A-Za-z &]+): (.*)```$", text, re.M))
    body = [line.rstrip() for line in text.splitlines() if not line.startswith("```")]
    while body and not body[-1]:
        body.pop()
    m = re.match(r"^(T\d{4}(?:\.\d{3})?) \| Severity: (\w+) \| Sigma id: ([0-9a-f-]{36})$", head.get("ATT&CK", ""))
    sched = re.match(r"^cron (\S+ \S+ \S+ \S+ \S+), earliest=(\S+) latest=(\S+),", head.get("Suggested ES correlation search", ""))
    if not (m and sched and head.get("Title") and body):
        raise BuildError("header or search missing/unparsable")
    return {"title": head["Title"], "tid": m.group(1), "severity": m.group(2), "sigma": m.group(3),
            "data_source": head.get("Data source", ""), "fps": head.get("False positives", ""),
            "cron": sched.group(1), "earliest": sched.group(2), "latest": sched.group(3), "search": "\n".join(body)}


def throttle_fields(search):
    """Fields the notable is throttled on: the output fields that identify an event (not time/counters)."""
    m = re.search(r"\n\s*by ([^\n|]+)", search)  # tstats ... by <fields>
    if search.lstrip().startswith("| tstats") and m:
        return [f.split(".", 1)[-1] for f in m.group(1).split()]
    m = re.search(r"\| stats .* by ([^\n|]+)", search)
    if m:
        return [f for f in m.group(1).split() if f != "_time"]
    m = re.search(r"\| table ([^\n|]+)\s*$", search)
    if m:
        return [f for f in m.group(1).split() if f != "_time"]
    return []


def conf_value(text):
    """Multi-line conf value: each newline is escaped with a trailing backslash (as Splunk's own tooling does)."""
    return text.strip().replace("\n", " \\\n")


def build_splunk(root, version, repo, branch, sigma, errors):
    stanzas, macros_used, filters = [], set(), []
    seen = set()
    for path in query_files(root, ".spl"):
        r = rel(root, path)
        try:
            q = parse_spl(path)
        except BuildError as e:
            errors.append("%s: %s" % (r, e))
            continue
        search = q["search"]
        for name, literal, _default, _desc in SPLUNK_MACROS:
            if literal in search:
                search = search.replace(literal, "`%s`" % name)
                macros_used.add(name)
        if re.search(r"\bindex\s*=", search):
            errors.append("%s: base search not covered by a macro (still contains index=)" % r)
            continue
        if any(line.endswith("\\") for line in search.splitlines()):
            errors.append("%s: a search line ends with a backslash (breaks the conf line continuation)" % r)
            continue
        if q["severity"] not in SPLUNK_SEVERITIES:
            errors.append("%s: invalid notable severity %r" % (r, q["severity"]))
            continue
        base = os.path.splitext(os.path.basename(path))[0]
        filt = "%s_filter" % base
        search = "%s\n| `%s`" % (search, filt)
        filters.append(filt)
        name = "%s - %s - %s" % (STANZA_PREFIX, q["tid"], q["title"])
        if name in seen:
            errors.append("%s: duplicate saved search name %r" % (r, name))
            continue
        seen.add(name)
        desc = sigma.get(q["sigma"], ("", ""))[1] or q["title"]
        folder = rel(root, os.path.dirname(os.path.dirname(path)))
        # first sentence only: the rest of the note is about editing the index, which the macros replace
        source = q["data_source"].split(". ", 1)[0].rstrip(".")
        full_desc = one_line("%s False positives: %s. Data source: %s. Source: https://github.com/%s/tree/%s/%s" % (
            desc, q["fps"].rstrip("."), source, repo, branch, folder))
        domain = "threat" if "aws_cloudtrail" in search else "endpoint"
        fields = throttle_fields(q["search"])
        lines = [
            "[%s]" % name,
            "description = %s" % full_desc,
            "action.correlationsearch.enabled = 1",
            "action.correlationsearch.detection_type = ebd",
            "action.correlationsearch.label = %s" % name,
            "action.correlationsearch.annotations = %s" % json.dumps({"mitre_attack": [q["tid"]]}),
            "action.notable = 1",
            "action.notable.param.rule_title = %s" % q["title"],
            "action.notable.param.rule_description = %s" % full_desc,
            "action.notable.param.security_domain = %s" % domain,
            "action.notable.param.severity = %s" % q["severity"],
            "alert.digest_mode = 1",
        ]
        if fields:
            lines += ["alert.suppress = 1", "alert.suppress.fields = %s" % ",".join(fields),
                      "alert.suppress.period = 3600s"]
        cron, earliest, latest = q["cron"], q["earliest"], q["latest"]
        if "| bin _time span=1h" in q["search"]:
            # hourly buckets: run once per hour over the last complete hour
            cron, earliest, latest = "5 * * * *", "-1h@h", "@h"
        lines += [
            "cron_schedule = %s" % cron,
            "dispatch.earliest_time = %s" % earliest,
            "dispatch.latest_time = %s" % latest,
            "schedule_window = auto",
            "enableSched = 1",
            "realtime_schedule = 0",
            "counttype = number of events",
            "relation = greater than",
            "quantity = 0",
            "disabled = 1",
            "search = %s" % conf_value(search),
        ]
        stanzas.append("\n".join(lines))
    missing = [m[0] for m in SPLUNK_MACROS if m[0] not in macros_used]
    if missing:
        errors.append("Splunk macros defined but never used: %s" % ", ".join(missing))

    header = ("# Generated by .github/ci/build_packages.py from detections/**/splunk/*.spl - do not edit.\n"
              "# Override settings in local/savedsearches.conf (or the ES Content Management page), never here.\n")
    saved = header + "\n" + "\n\n".join(stanzas) + "\n"

    mac = [header.replace("savedsearches.conf (or the ES Content Management page)", "macros.conf (or Settings > Advanced search > Search macros)")]
    for name, _literal, default, desc in SPLUNK_MACROS:
        mac.append("[%s]\ndefinition = %s\ndescription = %s\niseval = 0\n" % (name, default, desc))
    for filt in filters:
        mac.append("[%s]\ndefinition = search *\ndescription = Tuning filter for this detection. "
                   "Redefine as e.g. search NOT user=svc_deploy to exclude known false positives.\niseval = 0\n" % filt)
    macros = "\n".join(mac)

    major, minor, patch = (int(x) for x in version.split("."))
    app_conf = """# Generated by .github/ci/build_packages.py - do not edit.
[install]
is_configured = false
state = enabled
state_change_requires_restart = false
build = {build}

[launcher]
author = {author}
version = {version}
description = Splunk Enterprise Security correlation searches for MITRE ATT&CK Enterprise techniques. All searches are installed disabled.

[ui]
is_visible = false
label = {label}

[package]
id = {app}
check_for_updates = false

[id]
name = {app}
version = {version}
""".format(build=major * 10000 + minor * 100 + patch, author=AUTHOR, version=version, label=APP_LABEL, app=APP_ID)

    meta = """# Generated by .github/ci/build_packages.py - do not edit.
# Export everything so Enterprise Security and other apps can see the searches and macros.
[]
access = read : [ * ], write : [ admin, sc_admin ]
export = system
"""
    readme = open(os.path.join(root, ".github", "ci", "splunk_app_readme.txt"), encoding="utf-8").read()
    readme = readme.replace("{version}", version).replace("{repo}", repo).replace("{count}", str(len(stanzas)))
    license_text = open(os.path.join(root, "LICENSE"), encoding="utf-8").read()

    manifest = {
        "schemaVersion": "1.0.0",
        "targetWorkloads": ["_search_heads"],
        "info": {
            "title": APP_LABEL,
            "id": {"group": None, "name": APP_ID, "version": version},
            "author": [{"name": AUTHOR, "email": None, "company": None}],
            "releaseDate": None,
            "description": "Splunk Enterprise Security correlation searches for MITRE ATT&CK Enterprise techniques.",
            "classification": {"intendedAudience": "Security", "categories": ["Security, Fraud & Compliance"],
                               "developmentStatus": "Production/Stable"},
            "commonInformationModels": {"Endpoint": ">=4.0"},
            "license": {"name": "Detection Rule License (DRL) 1.1", "text": "LICENSE.txt",
                        "uri": "https://github.com/%s/blob/main/LICENSE" % repo},
            "privacyPolicy": {"name": None, "text": None, "uri": None},
            "releaseNotes": {"name": None, "text": "README.txt", "uri": None},
        },
        "dependencies": None,
        "tasks": None,
        "inputGroups": None,
        "incompatibleApps": None,
        "platformRequirements": None,
    }

    d = "packages/splunk/%s/" % APP_ID
    return {
        d + "app.manifest": json.dumps(manifest, indent=2) + "\n",
        d + "default/app.conf": app_conf,
        d + "default/savedsearches.conf": saved,
        d + "default/macros.conf": macros,
        d + "metadata/default.meta": meta,
        d + "README.txt": readme,
        d + "LICENSE.txt": license_text,
    }, len(stanzas)


# ------------------------------------------------------------------------------------------- Sentinel

def parse_kql(path):
    text = open(path, encoding="utf-8").read()
    head = dict(re.findall(r"^// ([A-Za-z &]+): (.*)$", text, re.M))
    body = [line.rstrip() for line in text.splitlines() if not line.startswith("//")]
    while body and not body[0]:
        body.pop(0)
    while body and not body[-1]:
        body.pop()
    m = re.match(r"^(T\d{4}(?:\.\d{3})?) \| Tactic: ([A-Za-z, ]+) \| Sigma id: ([0-9a-f-]{36})$", head.get("ATT&CK", ""))
    if not (m and head.get("Title") and head.get("Severity") and len(body) > 1):
        raise BuildError("header or query missing/unparsable")
    if body[1] != "| where TimeGenerated > ago(1d)":
        raise BuildError("expected the ad-hoc time filter '| where TimeGenerated > ago(1d)' on the second query line")
    return {"title": head["Title"], "tid": m.group(1), "tactics": [t.strip() for t in m.group(2).split(",")],
            "sigma": m.group(3), "severity": head["Severity"], "data_source": head.get("Data source", ""),
            "fps": head.get("False positives", ""), "entities": head.get("Entity mapping", ""),
            "table": body[0].strip(), "query": "\n".join([body[0]] + body[2:])}


def entity_mappings(q, r, errors):
    spec = q["entities"]
    pairs = []
    m = re.match(r"^map the group-by fields: (\w+)$", spec)
    if m:
        col = m.group(1)
        pairs.append((GROUPBY_ENTITY.get(col, ""), col))
    else:
        for part in spec.split(","):
            if "=" not in part:
                errors.append("%s: unparsable entity mapping %r" % (r, part))
                return None
            etype, col = (x.strip() for x in part.split("=", 1))
            pairs.append((etype, col))
    output_lines = [line for line in q["query"].splitlines() if line.startswith(("| project", "| summarize"))]
    out = []
    for etype, col in pairs:
        ident = ENTITY_IDENTIFIERS.get(etype, {}).get(col)
        if not ident:
            errors.append("%s: no Sentinel identifier known for entity %s = %s" % (r, etype or "?", col))
            return None
        if not any(re.search(r"\b%s\b" % re.escape(col), line) for line in output_lines):
            errors.append("%s: entity column %s is not in the query output" % (r, col))
            return None
        out.append({"entityType": etype, "fieldMappings": [{"identifier": ident, "columnName": col}]})
    return out


def sentinel_rule(q, r, repo, branch, sigma, display, errors):
    tactics = []
    for t in q["tactics"]:
        t = TACTIC_MAP.get(t, t)
        if t not in SENTINEL_TACTICS:
            errors.append("%s: tactic %s is not accepted by Sentinel" % (r, t))
            return None
        if t not in tactics:
            tactics.append(t)
    if not TID_RE.match(q["tid"]):
        errors.append("%s: bad technique id %s" % (r, q["tid"]))
        return None
    if q["severity"] not in ("High", "Medium", "Low", "Informational"):
        errors.append("%s: bad severity %s" % (r, q["severity"]))
        return None
    entities = entity_mappings(q, r, errors)
    if entities is None:
        return None
    desc = sigma.get(q["sigma"], ("", ""))[1] or q["title"]
    folder = r.rsplit("/sentinel/", 1)[0]
    description = one_line("%s False positives: %s. Data source: %s. Source: https://github.com/%s/tree/%s/%s" % (
        desc, q["fps"].rstrip("."), q["data_source"].rstrip("."), repo, branch, folder))
    freq, period = "PT15M", "PT30M"
    if "bin(TimeGenerated, 1h)" in q["query"]:
        # hourly buckets: look back two hours every hour
        freq, period = "PT1H", "PT2H"
    props = {
        "displayName": display,
        "description": description,
        "severity": q["severity"],
        "enabled": "[parameters('rulesEnabled')]",
        "query": q["query"],
        "queryFrequency": freq,
        "queryPeriod": period,
        "triggerOperator": "GreaterThan",
        "triggerThreshold": 0,
        "suppressionDuration": "PT1H",
        "suppressionEnabled": False,
        "tactics": tactics,
        "techniques": [q["tid"].split(".")[0]],
    }
    if "." in q["tid"]:
        props["subTechniques"] = [q["tid"]]
    props["entityMappings"] = entities
    props["eventGroupingSettings"] = {"aggregationKind": "SingleAlert"}
    props["incidentConfiguration"] = {
        "createIncident": True,
        "groupingConfiguration": {
            # lookback windows overlap (so late events are not missed); alerts for the same
            # entities are grouped into one incident instead of opening duplicates
            "enabled": True,
            "reopenClosedIncident": False,
            "lookbackDuration": "PT5H",
            "matchingMethod": "AllEntities",
        },
    }
    return {
        "type": "Microsoft.SecurityInsights/alertRules",
        "apiVersion": SENTINEL_API,
        "name": str(uuid.uuid5(RULE_NAMESPACE, os.path.basename(r))),
        "scope": "[concat('Microsoft.OperationalInsights/workspaces/', parameters('workspace'))]",
        "kind": "Scheduled",
        "properties": props,
    }


def build_sentinel(root, version, repo, branch, sigma, errors):
    parsed = []
    for path in query_files(root, ".kql"):
        r = rel(root, path)
        try:
            parsed.append((r, parse_kql(path)))
        except BuildError as e:
            errors.append("%s: %s" % (r, e))
    titles = {}
    for r, q in parsed:
        titles.setdefault(q["title"], []).append(r)
    groups = {name: [] for name, _label, _tables in SENTINEL_TEMPLATES}
    names = set()
    for r, q in parsed:
        display = q["title"]
        if len(titles[q["title"]]) > 1 and q["table"] == "SecurityEvent":
            display += " (SecurityEvent)"
        group = next((name for name, _l, tables in SENTINEL_TEMPLATES if q["table"] in tables), None)
        if not group:
            errors.append("%s: table %s has no Sentinel template group" % (r, q["table"]))
            continue
        rule = sentinel_rule(q, r, repo, branch, sigma, display, errors)
        if not rule:
            continue
        if rule["name"] in names:
            errors.append("%s: duplicate rule id" % r)
            continue
        names.add(rule["name"])
        groups[group].append(rule)

    files, counts = {}, {}
    for name, label, _tables in SENTINEL_TEMPLATES:
        rules = groups[name]
        if not rules:
            continue
        if len(rules) > 800:
            errors.append("Sentinel template %s has %d rules (ARM limit 800 resources)" % (name, len(rules)))
        template = {
            "$schema": "https://schema.management.azure.com/schemas/2019-04-01/deploymentTemplate.json#",
            "contentVersion": version + ".0",
            "metadata": {
                "description": "MITRE ATT&CK detections for Microsoft Sentinel: %s. %d scheduled analytics rules, "
                               "deployed disabled unless rulesEnabled is true. Generated from https://github.com/%s"
                               % (label, len(rules), repo),
            },
            "parameters": {
                "workspace": {"type": "string", "metadata": {
                    "description": "Name of the Log Analytics workspace where Microsoft Sentinel is enabled"}},
                "rulesEnabled": {"type": "bool", "defaultValue": False, "metadata": {
                    "description": "Enable the rules on deployment. Keep false, then tune and enable rules one by one."}},
            },
            "resources": rules,
        }
        text = json.dumps(template, indent=2, ensure_ascii=False) + "\n"
        if len(text.encode("utf-8")) > 4 * 1024 * 1024:
            errors.append("Sentinel template %s is larger than the 4 MB ARM limit" % name)
        files["packages/sentinel/%s.json" % name] = text
        counts[name] = len(rules)
    return files, counts


# ----------------------------------------------------------------------------------------------- main

def write_tarball(files, out_dir, version):
    """Installable Splunk app: <app>/... with fixed timestamps and 644/755 permissions."""
    os.makedirs(out_dir, exist_ok=True)
    prefix = "packages/splunk/"
    entries = sorted(p for p in files if p.startswith(prefix))
    target = os.path.join(out_dir, "%s-%s.tgz" % (APP_ID, version))
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.PAX_FORMAT) as tar:
        dirs = set()
        for p in entries:
            parts = p[len(prefix):].split("/")
            for i in range(1, len(parts)):
                dirs.add("/".join(parts[:i]))
        for d in sorted(dirs):
            info = tarfile.TarInfo(d)
            info.type, info.mode, info.mtime = tarfile.DIRTYPE, 0o755, 0
            tar.addfile(info)
        for p in entries:
            data = files[p].encode("utf-8")
            info = tarfile.TarInfo(p[len(prefix):])
            info.size, info.mode, info.mtime = len(data), 0o644, 0
            tar.addfile(info, io.BytesIO(data))
    with open(target, "wb") as fh:
        with gzip.GzipFile(filename="", mode="wb", fileobj=fh, mtime=0) as gz:
            gz.write(buf.getvalue())
    return target


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("root")
    ap.add_argument("--check", action="store_true", help="fail if the committed files are out of date")
    ap.add_argument("--tarball", metavar="DIR", help="also write the installable Splunk app .tgz to DIR")
    ap.add_argument("--repo", default="arudmaestro/mitre-attack-detections")
    ap.add_argument("--branch", default="main")
    args = ap.parse_args()
    root = os.path.abspath(args.root)

    version = open(os.path.join(root, "packages", "VERSION"), encoding="utf-8").read().strip()
    if not re.match(r"^\d+\.\d+\.\d+$", version):
        sys.exit("packages/VERSION must be MAJOR.MINOR.PATCH, got %r" % version)

    errors = []
    sigma = load_sigma(root)
    files, n_splunk = build_splunk(root, version, args.repo, args.branch, sigma, errors)
    sentinel_files, n_sentinel = build_sentinel(root, version, args.repo, args.branch, sigma, errors)
    files.update(sentinel_files)
    if errors:
        print("Cannot build packages (%d problems):" % len(errors))
        for e in errors:
            print("  " + e)
        return 1

    generated_dirs = ["packages/splunk", "packages/sentinel"]
    existing = set()
    for d in generated_dirs:
        for dirpath, _dirs, fs in os.walk(os.path.join(root, d)):
            for f in fs:
                existing.add(rel(root, os.path.join(dirpath, f)))
    stale = sorted(existing - set(files))
    changed = [p for p, text in sorted(files.items())
               if not os.path.exists(os.path.join(root, p))
               or open(os.path.join(root, p), encoding="utf-8").read() != text]

    summary = "Splunk: %d correlation searches; Sentinel: %s" % (
        n_splunk, ", ".join("%s %d" % (k, v) for k, v in n_sentinel.items()))
    if args.check:
        if changed or stale:
            print("Packages are out of date. Run: python .github/ci/build_packages.py . and commit packages/")
            for p in changed:
                print("  changed: " + p)
            for p in stale:
                print("  not generated any more: " + p)
            return 1
        print("Packages are up to date (%d files). %s" % (len(files), summary))
    else:
        for p in stale:
            os.remove(os.path.join(root, p))
        for p, text in files.items():
            full = os.path.join(root, p)
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(text)
        print("Wrote %d files (%d changed, %d removed). %s" % (len(files), len(changed), len(stale), summary))
    if args.tarball:
        print("Splunk app: " + write_tarball(files, args.tarball, version))
    return 0


if __name__ == "__main__":
    sys.exit(main())
