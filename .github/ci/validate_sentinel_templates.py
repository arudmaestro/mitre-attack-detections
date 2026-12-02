#!/usr/bin/env python3
"""Validate packages/sentinel/*.json against Microsoft's ARM schema for Microsoft.SecurityInsights.

Usage:
  validate_sentinel_templates.py <repo_root>

Checks every analytics rule against the published JSON schema (pinned commit of
Azure/azure-resource-manager-schemas, same api-version as the templates), plus rules the schema
does not express: entity identifiers per entity type (learn.microsoft.com/azure/sentinel/entities-reference),
Sentinel limits for analytics rules, unique rule IDs and names, and ARM template limits.
"""
import copy
import glob
import json
import os
import re
import sys
import urllib.request

from jsonschema import Draft4Validator, RefResolver

SCHEMA_COMMIT = "7678a7e6eb17f20c04b7c28ed02407890f444377"
SCHEMA_BASE = "https://raw.githubusercontent.com/Azure/azure-resource-manager-schemas/%s/schemas/" % SCHEMA_COMMIT
API_VERSION = "2025-04-01-preview"

IDENTIFIERS = {
    "Account": {"Name", "FullName", "NTDomain", "DnsDomain", "UPNSuffix", "Sid", "AadTenantId", "AadUserId",
                "PUID", "IsDomainJoined", "DisplayName", "ObjectGuid"},
    "Host": {"DnsDomain", "NTDomain", "HostName", "FullName", "NetBiosName", "AzureID", "OMSAgentID", "OSFamily",
             "OSVersion", "IsDomainJoined"},
    "IP": {"Address", "AddressScope"},
    "Process": {"ProcessId", "CommandLine", "ElevationToken", "CreationTimeUtc"},
    "RegistryKey": {"Hive", "Key"},
    "RegistryValue": {"Name", "Value", "ValueType"},
}
DURATION = re.compile(r"^PT(\d+)([MH])$")


def fetch(path):
    with urllib.request.urlopen(SCHEMA_BASE + path, timeout=60) as resp:
        return json.load(resp)


def minutes(iso):
    m = DURATION.match(iso)
    if not m:
        return None
    return int(m.group(1)) * (60 if m.group(2) == "H" else 1)


def main():
    root = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else ".")
    si = fetch("%s/Microsoft.SecurityInsights.json" % API_VERSION)
    common = fetch("common/definitions.json")
    store = {"https://schema.management.azure.com/schemas/common/definitions.json": common}
    resolver = RefResolver.from_schema(si, store=store)
    props_schema = si["definitions"]["ScheduledAlertRuleProperties"]
    rule_validator = Draft4Validator(si["definitions"]["ScheduledAlertRule"], resolver=resolver)
    props_validator = Draft4Validator(props_schema, resolver=resolver)
    known = set(props_schema["properties"])

    errors, total, names = [], 0, set()
    files = sorted(glob.glob(os.path.join(root, "packages", "sentinel", "*.json")))
    if not files:
        errors.append("no templates in packages/sentinel")
    for path in files:
        base = os.path.basename(path)
        raw = open(path, "rb").read()
        if len(raw) > 4 * 1024 * 1024:
            errors.append("%s: larger than the 4 MB ARM template limit" % base)
        template = json.loads(raw)
        resources = template.get("resources", [])
        if len(resources) > 800:
            errors.append("%s: %d resources (ARM limit 800)" % (base, len(resources)))
        if set(template.get("parameters", {})) != {"workspace", "rulesEnabled"}:
            errors.append("%s: unexpected parameters" % base)
        shown = set()
        for r in resources:
            total += 1
            p = r.get("properties", {})
            where = "%s: %s" % (base, p.get("displayName", r.get("name")))
            if r.get("type") != "Microsoft.SecurityInsights/alertRules" or r.get("apiVersion") != API_VERSION:
                errors.append("%s: wrong type or apiVersion" % where)
            if not re.match(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", r.get("name", "")):
                errors.append("%s: rule name is not a GUID" % where)
            if r.get("name") in names:
                errors.append("%s: duplicate rule id %s" % (where, r.get("name")))
            names.add(r.get("name"))
            if p.get("displayName") in shown:
                errors.append("%s: duplicate display name in the template" % where)
            shown.add(p.get("displayName"))
            if p.get("enabled") != "[parameters('rulesEnabled')]":
                errors.append("%s: enabled must follow the rulesEnabled parameter" % where)
            concrete = copy.deepcopy(p)
            concrete["enabled"] = False
            for e in list(props_validator.iter_errors(concrete)) + list(
                    rule_validator.iter_errors({"kind": r.get("kind"), "properties": concrete})):
                errors.append("%s: schema: %s" % (where, e.message[:160]))
            extra = set(p) - known
            if extra:
                errors.append("%s: properties not in the schema: %s" % (where, ", ".join(sorted(extra))))
            if len(p.get("query", "")) > 10000:
                errors.append("%s: query longer than 10,000 characters" % where)
            freq, period = minutes(p.get("queryFrequency", "")), minutes(p.get("queryPeriod", ""))
            if freq is None or period is None or freq > period or period > 14 * 24 * 60 or freq < 5:
                errors.append("%s: bad queryFrequency/queryPeriod" % where)
            if not 1 <= len(p.get("tactics", [])) <= 5 or not 1 <= len(p.get("techniques", [])) <= 10:
                errors.append("%s: needs 1-5 tactics and 1-10 techniques" % where)
            for t in p.get("techniques", []):
                if not re.match(r"^T\d{4}$", t):
                    errors.append("%s: technique %s must be a parent technique ID" % (where, t))
            for t in p.get("subTechniques", []):
                if not re.match(r"^T\d{4}\.\d{3}$", t) or t.split(".")[0] not in p.get("techniques", []):
                    errors.append("%s: sub-technique %s needs its parent in techniques" % (where, t))
            ents = p.get("entityMappings", [])
            if not 1 <= len(ents) <= 10:
                errors.append("%s: needs 1-10 entity mappings" % where)
            for ent in ents:
                fields = ent.get("fieldMappings", [])
                if not 1 <= len(fields) <= 3:
                    errors.append("%s: %s needs 1-3 field mappings" % (where, ent.get("entityType")))
                for fm in fields:
                    if fm.get("identifier") not in IDENTIFIERS.get(ent.get("entityType"), set()):
                        errors.append("%s: %s has no identifier %s" % (where, ent.get("entityType"), fm.get("identifier")))
                    if not re.search(r"\b%s\b" % re.escape(fm.get("columnName", "")), p.get("query", "")):
                        errors.append("%s: entity column %s not in the query" % (where, fm.get("columnName")))
            if not p.get("description") or not p.get("description").isascii():
                errors.append("%s: description must be non-empty ASCII" % where)
    if errors:
        print("Sentinel templates are not valid (%d problems):" % len(errors))
        for e in errors[:200]:
            print("  " + e)
        return 1
    print("Sentinel templates valid: %d analytics rules in %d templates (schema %s, commit %s)" % (
        total, len(files), API_VERSION, SCHEMA_COMMIT[:7]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
